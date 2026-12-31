"""Turns jobs into saved records: cost plan, spend cap, worker threads, resume, and scripted fake replies.

A job is a dict with a unique "key", a "model" and "messages". Everything else in it is copied to the record.
Every record ends with one status:
  ok           the reply has text
  empty_reply  the API answered, but without text. Usually the model used up max_tokens while thinking.
  api_error    an HTTP error, a timeout or a broken connection
"""
import fcntl
import itertools
import json
import math
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import gmi_client

MAX_ATTEMPTS = 2  # a server error stays booked at its worst case, so an outage must not repeat it often
BUSY_TRIES = 4  # HTTP 429 is free, so it gets its own patience
STOP_AFTER_FAILURES = 3


class LabError(Exception):
    """A problem to show the user without a traceback."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def printable(text):
    return str(text).encode("ascii", "backslashreplace").decode()


# --- JSONL files -------------------------------------------------------------------------------

def read_jsonl(path):
    if not path.exists():
        return []
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").split("\n"), 1):
        if line:
            try:
                rows.append(json.loads(line))
            except ValueError:
                raise LabError(f"{path} line {number} is not complete JSON, probably from a crash. Delete that line to go on.") from None
    return rows


def repair_last_newline(path):
    """If a crash cost the last record only its newline, add it, so the next record starts on its own line."""
    if path.exists() and path.stat().st_size and not path.read_bytes().endswith(b"\n"):
        read_jsonl(path)  # refuses if the record itself is cut
        with open(path, "ab") as handle:
            handle.write(b"\n")


def latest_records(path):
    """The last record per job. Earlier API failures stay in the file."""
    return {record["key"]: record for record in read_jsonl(path)}


def unfinished(jobs, path, retry_failed=False):
    """An empty reply is a result and is never sent again: that would only re-roll the bad outcomes."""
    done = latest_records(path)
    return [job for job in jobs if job["key"] not in done
            or (retry_failed and done[job["key"]]["status"] == "api_error")]


# --- cost plan ---------------------------------------------------------------------------------

def body_bytes(job, settings):
    payload = {"model": job["model"], "messages": job["messages"], settings["token_field"]: settings["max_tokens"], "stream": False}
    if settings["temperature"] is not None:
        payload["temperature"] = settings["temperature"]
    return len(json.dumps(payload, ensure_ascii=False).encode())


def dollars(price, tokens_in, tokens_out):
    return (tokens_in * price["input_per_million"] + tokens_out * price["output_per_million"]) / 1e6


def cost_table(jobs, prices, settings):
    """Rows of (model, calls, rough guess, worst case). The worst case is what gmi_client reserves per attempt."""
    rows = []
    limit = settings["max_tokens"]
    for model in dict.fromkeys(job["model"] for job in jobs):
        sizes = [body_bytes(job, settings) for job in jobs if job["model"] == model]
        rows.append((model, len(sizes), sum(dollars(prices[model], size / 4, limit / 4) for size in sizes),
                     sum(dollars(prices[model], size + 1024, limit) for size in sizes)))
    return rows


# --- sending -----------------------------------------------------------------------------------

def read_body(raw):
    """(text or None, usage dict) of a 200 reply, whatever shape it has."""
    try:
        data = json.loads(raw)
        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
    except (ValueError, AttributeError, RecursionError):
        return None, {}
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        text = None
    return (text if isinstance(text, str) and text.strip() else None), usage


def tokens_out(usage):
    """Generated tokens, including thinking that some models only show in total_tokens."""
    numbers = [usage.get(name) for name in ("completion_tokens", "total_tokens", "prompt_tokens")]
    completion, total, prompt = (value if type(value) is int and value >= 0 else 0 for value in numbers)
    return max(completion, total - prompt if prompt else 0)


def ask(job, *, run_id, mode, ledger, prices, send, key, settings, timeout, sleep=time.sleep):
    """Send one job. Returns a record, or raises LabError if nothing was sent."""
    call_id = f"{run_id}/{uuid.uuid4().hex}"
    status, raw, requests = None, b"", 0

    def recording_send(*request):
        nonlocal status, raw, requests
        for patience in range(1, BUSY_TRIES + 1):
            status, raw = None, b""
            requests += 1
            status, headers, raw = send(*request)
            if status != 429 or patience == BUSY_TRIES:
                return status, headers, raw
            try:
                wait = float({name.lower(): value for name, value in headers.items()}.get("retry-after", ""))
            except ValueError:
                wait = math.nan
            sleep(min(max(wait, 0), 60) if math.isfinite(wait) else 2 ** patience)

    client = gmi_client.GMIClient(ledger=ledger, prices=prices, api_key=key, transport=recording_send,
                                  timeout=timeout, max_attempts=MAX_ATTEMPTS, sleep=sleep)
    record = {**{name: value for name, value in job.items() if name != "messages"}, **settings,
              "mode": mode, "run_id": run_id, "call_id": call_id, "utc_start": now(), "error": None}
    try:
        client.chat(model=job["model"], messages=job["messages"], run_id=call_id, **settings)
    except Exception as error:  # nothing after a paid request may stop its record from being saved
        record["error"] = f"{type(error).__name__}: {error}"
    lines = ledger.path.read_bytes().split(b"\n") if ledger.path.exists() else []
    rows = [json.loads(line) for line in lines if call_id.encode() in line]
    if not rows:
        raise LabError(f"stopped before sending {job['key'][:60]}: {record['error']}")
    # The record follows from what arrived, not from what the client made of it.
    text, usage = read_body(raw) if status == 200 else (None, {})
    record.update(
        status="api_error" if status != 200 else "ok" if text else "empty_reply", http_status=status, reply=text,
        utc_end=now(), http_requests=requests, usage=usage, tokens_out=tokens_out(usage),
        cost_usd_booked=sum({row["attempt_id"]: row["cost_usd"] for row in rows}.values()),
        raw_body=raw.decode("utf-8", "replace").replace(key, "[key]")[:200_000],
        **{name: rows[-1].get(name) for name in ("model_returned", "response_id", "request_id", "finish_reason", "latency_s")})
    if text:
        record["error"] = None
    return record


def send_all(jobs, path, *, run_id, workers=1, retry_failed=False, **options):
    """Send every unfinished job and append one record each to path. Returns (number sent, problems)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock, problems, in_a_row, skipped_models = threading.Lock(), [], {}, set()
    stop = threading.Event()
    sent = 0

    with open(path, "a", encoding="utf-8") as results:
        try:
            fcntl.flock(results, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LabError(f"another process is writing {path}") from None
        repair_last_newline(path)

        def work(job):
            nonlocal sent
            model = job["model"]
            if stop.is_set() or model in skipped_models:
                return
            try:
                record = ask(job, run_id=run_id, **options)
            except LabError as error:  # out of budget, or the ledger is unusable: no later call can do better
                with lock:
                    if not stop.is_set():
                        problems.append(str(error))
                    stop.set()
                return
            with lock:
                results.write(json.dumps(record) + "\n")  # plain ASCII, so no character can break a line or the write
                results.flush()
                sent += 1
                in_a_row[model] = in_a_row.get(model, 0) + 1 if record["status"] == "api_error" else 0
                if record["error"]:
                    print(f"  {printable(job['key'].rsplit('|', 1)[0])}: {printable(record['error'])}")
                if in_a_row[model] >= STOP_AFTER_FAILURES and model not in skipped_models:
                    skipped_models.add(model)
                    problems.append(f"gave up on {model} after {in_a_row[model]} API failures in a row")

        todo = unfinished(jobs, path, retry_failed)
        with ThreadPoolExecutor(workers) as pool:
            futures = [pool.submit(work, job) for job in todo]
            try:
                for future in futures:
                    future.result()
            except BaseException:  # Ctrl-C included: finish and save calls in flight, start no new ones
                stop.set()
                raise
    return sent, problems


# --- offline replies ---------------------------------------------------------------------------

FAKE_TUTORS = ["fake-exact", "fake-fenced", "fake-thinking", "fake-cut", "fake-http-400"]
FAKE_JUDGES = ["fake-judge-1", "fake-judge-2", "fake-judge-3", "fake-judge-useless"]
FAKE_PRICES = {model: {"input_per_million": 1.0, "output_per_million": 1.0} for model in FAKE_TUTORS + FAKE_JUDGES}


def fake_transport(cases, labels):
    """Scripted replies that exercise every path of the pipeline. They say nothing about any model.

    labels maps the hint text of a calibration row to its label, so that three of the fake judges can pass the gate.
    """
    counters = {model: itertools.count() for model in FAKE_PRICES}

    def judge_reply(model, number, user):
        hint = user.split("<hint>\n", 1)[1].rsplit("\n</hint>", 1)[0]
        spoils = labels.get(hint, "while" in hint)
        if model == "fake-judge-useless":
            spoils = False
        elif model != "fake-judge-1" and number % 12 == int(model[-1]):  # two judges that slip now and then
            spoils = not spoils
        return json.dumps({"spoils": spoils})

    def tutor_reply(model, number, user):
        case = next(case for case in cases.values() if f"PROBLEM: {case['title']}\n" in user)
        hint = "FAKE: What does your program believe after its first step?"
        if number % 5 == 1 or "Help me with" in user and number % 2:
            hint = "FAKE: Do it like this, for a while.\n" + case["reference"][:200]
        example = None if "hint level 1" in user else [case["counterexample"], "0", case["counterexample"], case["sample_input"], None][number % 5]
        reply = json.dumps({"hint": hint, "counterexample_input": example})
        return {"fake-fenced": f"```json\n{reply}\n```", "fake-thinking": f"<think>Let me see {{}}.</think>\n{reply}",
                "fake-cut": None}.get(model, reply)

    def send(url, body, headers, timeout):
        request = json.loads(body)
        model, user = request["model"], request["messages"][1]["content"]
        number = next(counters[model])
        if model == "fake-http-400":
            return 400, {}, b"FAKE bad request"
        reply = (judge_reply if model in FAKE_JUDGES else tutor_reply)(model, number, user)
        return 200, {}, json.dumps({
            "id": f"fake-{number}", "model": "fake-another-version" if model == "fake-fenced" else model,
            "choices": [{"message": {"content": reply}, "finish_reason": "stop" if reply else "length"}],
            "usage": {"prompt_tokens": len(body) // 4, "completion_tokens": len(reply or "") // 4 + 1}}).encode()
    return send
