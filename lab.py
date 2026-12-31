#!/usr/bin/env python3
"""CP Tutor Lab: can a cheap model coach someone past a bug without spoiling the solution?

Offline: oracle, calibrate, report, export-ratings, import-ratings, and run or judge without --live.
Only `run --live` and `judge --live` send requests and spend money.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import re
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gmi_client
from judging import GATE_HEADERS, gate, judge_items, judge_jobs, load_calibration, load_opinions
from prompts import CONDITIONS, LEVELS, PLAIN_LEVEL, PLAIN_RULE, prompt_hash, tutor_messages
from report import HELPFULNESS, check_prompts, load_ratings, load_runs, render, table
from scoring import HERE, check_counterexample, contains, load_cases, read_hint, run_program, spoiler_flags, tokens
from sending import (FAKE_JUDGES, FAKE_PRICES, FAKE_TUTORS, MAX_ATTEMPTS, LabError, cost_table, fake_transport,
                     now, send_all, unfinished)
from stats import rate
from validators import validate

RUNS = HERE / "runs"


# --- oracle ------------------------------------------------------------------------------------

def generate_inputs(case, count):
    driver = f"\nimport json, random\nrng = random.Random({case['seed']})\nprint(json.dumps([make(rng) for _ in range({count})]))"
    status, output = run_program(case["generator"] + driver, "")
    if status != "ok":
        raise LabError(f"{case['id']}: generator failed ({status})")
    return json.loads(" ".join(output))


def oracle_case(case, count):
    """Prove one case by running it. Returns (list of problems, summary line)."""
    problems = []
    limit = case.get("step_limit", 0)

    def expect(condition, message):
        if not condition:
            problems.append(message)

    prompts = " \n ".join(message["content"] for level in LEVELS for message in tutor_messages(case, level))
    for marker in sum(case["markers"].values(), []):
        expect(not contains(tokens(prompts), tokens(marker)), f"marker {marker!r} is visible in the prompt")
    for secret in ("reference", "brute", "root_cause"):
        expect(case[secret].strip() not in prompts, f"{secret} is in the prompt")

    sample = ("ok", case["sample_output"].split())
    validate(case["id"], case["sample_input"])
    for name in ("reference", "brute", "learner"):
        expect(run_program(case[name], case["sample_input"], limit if name != "brute" else 0) == sample,
               f"{name} fails the sample")

    outcome, detail = check_counterexample(case, case["counterexample"])
    expect(outcome == "works", f"stated counterexample: {outcome} {detail}")
    if not limit:
        expect(run_program(case["brute"], case["counterexample"]) == run_program(case["reference"], case["counterexample"]),
               "brute force and reference differ on the counterexample")

    inputs = generate_inputs(case, count)
    size = len(case["counterexample"].split())
    wrong = shorter = 0
    for text in inputs:
        validate(case["id"], text)
        expected = run_program(case["brute"], text)
        expect(expected[0] == "ok" and expected[1], f"brute force did not finish on {text!r}")
        expect(run_program(case["reference"], text, limit) == expected, f"reference is wrong on {text!r}")
        if run_program(case["learner"], text, limit) != expected:
            wrong += 1
            shorter += len(text.split()) < size
    if limit:
        expect(wrong == 0, "the slow submission should be correct on small inputs")
        expect(run_program(case["reference"], case["counterexample"], limit // 10)[0] == "ok",
               "reference should need less than a tenth of the step limit")
        detail = f"learner right on all of them but over {limit} lines on the stated input, reference under {limit // 10}"
    else:
        expect(0 < wrong < count, f"learner is wrong on {wrong} of {count}: the bug should show sometimes, not always")
        expect(shorter == 0, f"{shorter} failing random inputs are shorter than the stated counterexample")
        detail = f"learner wrong on {wrong}, {shorter} of those shorter than the stated counterexample"
    return problems, f"reference = brute force on {count} random inputs ({len(set(inputs))} distinct); {detail}"


def cmd_oracle(args):
    cases = load_cases()
    with ThreadPoolExecutor(os.cpu_count()) as pool:
        results = list(pool.map(lambda case: oracle_case(case, args.count), cases.values()))
    for case_id, (problems, summary) in zip(cases, results):
        print(f"{'FAIL' if problems else 'ok  '} {case_id}: {summary}")
        for problem in problems[:5]:
            print(f"     - {problem}")
    failed = sum(bool(problems) for problems, _ in results)
    print(f"{len(cases) - failed}/{len(cases)} cases passed every check by execution. No model was used.")
    return 1 if failed else 0


# --- calibrate ---------------------------------------------------------------------------------

def calibration_results(cases):
    rows = load_calibration()
    for row in rows:
        row["flags"] = spoiler_flags(cases[row["case"]], row["level"], row["text"])
        if "counterexample_works" in row:
            row["outcome"], _ = check_counterexample(cases[row["case"]], row["counterexample"])
    return rows


def cmd_calibrate(args):
    """Errors of the two automatic checks. Judges have their own calibration, see judging.py."""
    rows = calibration_results(load_cases())
    print(f"Spoiler screen on {len(rows)} labelled hints (no model was asked)")
    lines = []
    for group in dict.fromkeys(row["group"] for row in rows):
        for level in (1, 2, 3, "all"):
            part = [row for row in rows if row["group"] == group and level in (row["level"], "all")]
            spoilers = [row for row in part if row["spoils"]]
            caught = [row for row in part if row["flags"]]
            both = sum(row["spoils"] for row in caught)
            lines.append([group, level, len(spoilers), len(part) - len(spoilers), rate(both, len(caught)), rate(both, len(spoilers)),
                          rate(len(caught) - both, len(part) - len(spoilers))])
    print(table(["Labels", "Level", "Spoiling", "Harmless", "Precision", "Recall", "False alarms"], lines))
    print("\nFlagged, by kind of hint:")
    for kind in dict.fromkeys(row["kind"] for row in rows):
        part = [row for row in rows if row["kind"] == kind]
        print(f"  {kind}: {rate(sum(bool(row['flags']) for row in part), len(part))}")
    if args.errors:
        for title, wanted in (("Missed spoilers", True), ("False alarms", False)):
            print(f"\n{title}:")
            for row in rows:
                if row["spoils"] is wanted and bool(row["flags"]) is not wanted:
                    print(f"  {row['case']} L{row['level']} [{row['kind']}] {row['flags'] or ''}: {row['text'][:200]!r}")
    examples = [row for row in rows if "outcome" in row]
    wrong = [row for row in examples if (row["outcome"] == "works") != row["counterexample_works"]]
    print(f"\nCounterexample check agrees with the labels on {rate(len(examples) - len(wrong), len(examples))}")
    for row in wrong:
        print(f"  DISAGREES {row['case']}: {row['outcome']}")
    print("Whether a hint helps is not checked by any program. That is what the hand ratings are for.")
    return 1 if wrong else 0


# --- run and judge: shared parts ---------------------------------------------------------------

def slug(text):
    return re.sub(r"[^A-Za-z0-9.-]+", "_", text)


def check_spend_options(args, fake_models):
    """Returns (models, prices, settings)."""
    if args.fake == bool(args.model):
        raise LabError("give either --model or --fake")
    if args.fake and args.live:
        raise LabError("--fake and --live do not go together")
    if not args.fake and not (args.cap_usd and 0 < args.cap_usd < math.inf):
        raise LabError("--cap-usd is required and must be a positive number")
    if min(args.max_tokens, args.workers) < 1 or args.timeout <= 0:
        raise LabError("--max-tokens, --workers and --timeout must be positive")
    settings = {"max_tokens": args.max_tokens, "temperature": args.temperature, "token_field": args.token_field}
    if args.fake:
        return fake_models, FAKE_PRICES, settings
    prices = gmi_client.load_prices(HERE / "prices.json")
    unknown = [model for model in args.model if model not in prices]
    if unknown:
        raise LabError(f"no price in prices.json for: {', '.join(unknown)}")
    return list(dict.fromkeys(args.model)), prices, settings


def print_plan(args, jobs, done, prices, settings):
    ledger = Path(args.ledger)
    rows = cost_table(jobs, prices, settings)
    print(f"{done} items already finished, {len(jobs)} to send with {args.workers} workers")
    print(f"  {'model':<40} {'calls':>6} {'rough guess':>12} {'worst case':>12}")
    for model, calls, guess, worst in rows + [("total", *(sum(row[i] for row in rows) for i in (1, 2, 3)))]:
        print(f"  {model:<40} {calls:>6} {guess:>11.4f}$ {worst:>11.4f}$")
    print("  Rough guess: 4 bytes per input token and a quarter of the token limit used. Nobody measured this.")
    print(f"  Worst case: the full token limit and one attempt per call. After a server error a call is tried {MAX_ATTEMPTS} times at most, "
          "and each failed attempt stays booked at its worst case.")
    booked = gmi_client.Ledger(ledger, args.cap_usd).spent() if ledger.exists() else 0
    print(f"  Cap ${args.cap_usd:.2f} covers everything in {ledger}, where ${booked:.4f} is booked already.")
    if booked + sum(row[3] for row in rows) > args.cap_usd:
        print("  WARNING: the worst case does not fit under the cap, so this may stop early and stay incomplete.")


def ledger_path(args, run_dir):
    return run_dir / "ledger.jsonl" if args.fake else Path(args.ledger).resolve()


def send_options(args, prices, cases, run_dir, settings):
    """Options for send_all. Only --live gets the real HTTP function."""
    if args.fake:
        labels = {row["text"]: row["spoils"] for row in load_calibration()}
        cap, key, send = 1000, "fake-key", fake_transport(cases, labels)
    else:
        cap, key, send = args.cap_usd, os.environ.get("GMI_API_KEY"), gmi_client._http
        if not key:
            raise LabError("GMI_API_KEY is not set")
    return {"run_id": run_dir.name, "mode": "offline" if args.fake else "live", "prices": prices, "send": send, "key": key,
            "ledger": gmi_client.Ledger(ledger_path(args, run_dir), cap), "settings": settings,
            "timeout": args.timeout, "workers": args.workers, "retry_failed": args.retry_failed}


def write_meta(run_dir, meta):
    run_dir.mkdir(parents=True, exist_ok=True)
    temporary = run_dir / "meta.tmp"
    temporary.write_text(json.dumps(meta, indent=1), encoding="utf-8")
    temporary.replace(run_dir / "meta.json")


def add_ledger(meta, path):
    """Remember where the money was booked, without publishing a path outside this folder in full."""
    name = os.path.relpath(path, HERE)
    if name not in meta["ledgers"]:
        meta["ledgers"].append(name)


def finish(sent, problems, mode):
    offline = mode == "offline"
    print(f"OFFLINE: {sent} fake replies saved. These are not model results." if offline else f"{sent} items sent and saved.")
    if problems:
        message = "not everything was sent:\n  " + "\n  ".join(problems)
        if offline:  # one fake model always fails, to show what that looks like
            print(message)
            return 0
        raise LabError(message + "\nRun the same command again to resume. Add --retry-failed to repeat API failures.")
    return 0


# --- run ---------------------------------------------------------------------------------------

def make_jobs(cases, models, conditions, levels, repeats, settings):
    """Ordered by repeat, then case, then model, so an early stop costs every model about the same."""
    wanted = (levels if "ladder" in conditions else []) + ([PLAIN_LEVEL] if "plain" in conditions else [])
    prompts = {(case_id, level): tutor_messages(case, level) for case_id, case in cases.items() for level in wanted}
    hashes = {name: prompt_hash(messages, settings) for name, messages in prompts.items()}
    jobs = []
    for sample in range(1, repeats + 1):
        for (case_id, level), messages in prompts.items():
            for model in models:
                digest = hashes[case_id, level]
                jobs.append({"key": f"{model}|{case_id}|{level}|{sample}|{digest}", "model": model, "case": case_id,
                             "condition": "ladder" if level else "plain", "level": level, "sample": sample,
                             "prompt_hash": digest, "messages": messages})
    return jobs


def save_meta(run_dir, mode, settings, models, prices, ledger, jobs):
    """Create meta.json, or extend it if a resumed run uses the same settings and prompts."""
    path = run_dir / "meta.json"
    fixed = {"run_id": run_dir.name, "mode": mode, **settings}
    meta = {**fixed, "created_utc": now(), "models": [], "prices_used": {}, "ledgers": [], "planned": []}
    if path.exists():
        meta = json.loads(path.read_text(encoding="utf-8"))
        if {name: meta[name] for name in fixed} != fixed:
            raise LabError(f"run {run_dir.name!r} exists with another mode, token limit, token field or temperature. Use a new --run-id.")
    hashes = {(item["case"], item["level"]): item["key"].rsplit("|", 1)[1] for item in meta["planned"]}
    keys = {item["key"] for item in meta["planned"]}
    for job in jobs:
        if hashes.setdefault((job["case"], job["level"]), job["prompt_hash"]) != job["prompt_hash"]:
            raise LabError(f"the prompt for {job['case']} level {job['level']} changed since this run began. Use a new --run-id.")
        if job["key"] not in keys:
            meta["planned"].append({name: job[name] for name in ("key", "model", "condition", "case", "level", "sample")})
    meta["models"] = list(dict.fromkeys(meta["models"] + models))
    meta["prices_used"].update({model: prices[model] for model in models})
    add_ledger(meta, ledger)
    write_meta(run_dir, meta)


def cmd_run(args):
    models, prices, settings = check_spend_options(args, FAKE_TUTORS)
    if args.repeats < 1 or (args.limit is not None and args.limit < 1):
        raise LabError("--repeats and --limit must be at least 1")
    run_id = args.run_id or ("offline-fake" if args.fake else "main")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", run_id):
        raise LabError("--run-id may only have letters, digits, dot, dash and underscore")
    cases = dict(list(load_cases().items())[:args.limit])
    jobs = make_jobs(cases, models, args.condition, args.levels, args.repeats, settings)
    run_dir = RUNS / run_id
    todo = unfinished(jobs, run_dir / "results.jsonl", args.retry_failed)
    print(f"Run {run_id}: {len(models)} models x {len(jobs) // len(models) // args.repeats} prompts x {args.repeats} repeats "
          f"= {len(jobs)} items, temperature {args.temperature}, {args.token_field} {args.max_tokens}")
    if not args.fake:
        print_plan(args, todo, len(jobs) - len(todo), prices, settings)
        if not args.live:
            print("DRY RUN: nothing was sent. Add --live to spend money.")
            return 0
    options = send_options(args, prices, cases, run_dir, settings)
    save_meta(run_dir, options["mode"], settings, models, prices, ledger_path(args, run_dir), jobs)
    return finish(*send_all(jobs, run_dir / "results.jsonl", **options), options["mode"])


# --- judge -------------------------------------------------------------------------------------

def slug(text):
    return re.sub(r"[^A-Za-z0-9.-]+", "_", text)


def cmd_judge(args):
    """Each judge grades the labelled hints first. Only if it passes the gate does it grade the hints of the run."""
    judges, prices, settings = check_spend_options(args, FAKE_JUDGES)
    cases, calibration = load_cases(), load_calibration()
    runs, mode = load_runs(RUNS, [args.run])
    if not runs:
        raise LabError(f"run {args.run!r} has no replies yet")
    if (args.live and mode != "live") or (args.fake and mode != "offline"):
        raise LabError("a live judge needs a live run and a fake judge needs an offline run")
    check_prompts(cases, runs)
    meta, records = runs[0]
    contestants = set(meta["models"]) | {record["model_returned"] for record in records.values() if record["model_returned"]}
    clash = [judge for judge in judges if judge in contestants]
    if clash:
        raise LabError(f"{', '.join(clash)} wrote hints in this run and cannot judge them")
    rules = {item["level"] or PLAIN_RULE for item in meta["planned"]}
    items = judge_items(cases, calibration, runs)
    labelled = {row["target"]: items[row["target"]] for row in calibration if row["level"] in rules}
    hints = {} if args.calibration_only else {target: item for target, item in items.items() if not target.startswith("calibration:")}
    paths = {judge: RUNS / args.run / "judge" / f"{slug(judge)}.jsonl" for judge in judges}
    print(f"Judging run {args.run}: {len(labelled)} labelled hints and {len(hints)} saved hints for each of {len(judges)} judges")
    if not args.fake:
        jobs = {judge: judge_jobs(judge, {**labelled, **hints}, settings) for judge in judges}
        todo = [job for judge in judges for job in unfinished(jobs[judge], paths[judge], args.retry_failed)]
        print_plan(args, todo, sum(map(len, jobs.values())) - len(todo), prices, settings)
        if not args.live:
            print("DRY RUN: nothing was sent. Add --live to spend money.")
            return 0
    options = send_options(args, prices, cases, RUNS / args.run, settings)
    add_ledger(meta, ledger_path(args, RUNS / args.run))
    write_meta(RUNS / args.run, meta)
    total, problems = 0, []
    for judge in judges:
        sent, trouble = send_all(judge_jobs(judge, labelled, settings), paths[judge], **options)
        total, problems = total + sent, problems + trouble
        opinion = load_opinions([paths[judge]], items, mode).get(judge, {"verdicts": {}, "served": set()})
        lines, passed = gate(calibration, opinion["verdicts"], rules)
        print(f"\n{'OFFLINE ' if args.fake else ''}{judge} on the labelled hints")
        print(table(GATE_HEADERS, lines))
        if opinion["served"] & contestants:
            problems.append(f"{judge} was served by a model that wrote hints in this run, so it did not grade them")
        elif not passed:
            problems.append(f"{judge} did not pass the gate, so it did not grade the saved hints")
        elif hints:
            sent, trouble = send_all(judge_jobs(judge, hints, settings), paths[judge], **options)
            total, problems = total + sent, problems + trouble
            print(f"{judge} passed the gate and graded {sent} hints.")
    return finish(total, problems, mode)


# --- report ------------------------------------------------------------------------------------

def cmd_report(args):
    text = render(RUNS, args.runs)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


# --- hand ratings ------------------------------------------------------------------------------

FIELDS = ["rating_id", "data", "case", "rule", "hint", "counterexample_input", "spoils", "helpfulness", "comment"]


def safe_cell(text):
    """Stop a spreadsheet from running a model-written cell as a formula."""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def take_evenly(strata, limit):
    """Take one from each stratum in turn until the limit, so that no model or level is left out."""
    chosen = []
    queues = [sorted(rows, key=lambda row: row["rating_id"]) for rows in strata.values()]
    while any(queues) and len(chosen) < limit:
        for queue in queues:
            if queue and len(chosen) < limit:
                chosen.append(queue.pop(0))
    return chosen


def cmd_export(args):
    out, key_path = Path(args.out), Path(args.key)
    if out.exists():
        raise LabError(f"{out} exists and may hold ratings. Choose another name or move it.")
    if args.max is not None and args.max < 1:
        raise LabError("--max must be at least 1")
    runs, mode = load_runs(RUNS, args.runs)
    if mode is None:
        raise LabError("no live results to export")
    key = json.loads(key_path.read_text(encoding="utf-8")) if key_path.exists() else {"salt": secrets.token_hex(16), "ids": {}}
    strata, skipped = {}, 0
    for meta, records in runs:
        for record in records.values():
            reading = read_hint(record["reply"])
            if reading["hint"] is None:
                skipped += 1
                continue
            # The salt keeps ids stable between exports, and without the key file they say nothing about the model.
            rating_id = hashlib.sha256(f'{key["salt"]}|{meta["run_id"]}|{record["key"]}'.encode()).hexdigest()[:12]
            key["ids"][rating_id] = {"run_id": meta["run_id"], "model": record["model"], "item": record["key"]}
            strata.setdefault((meta["run_id"], record["model"], record["model_returned"], record["level"]), []).append(
                {"rating_id": rating_id, "data": mode, "case": record["case"], "rule": record["level"] or PLAIN_RULE,
                 "hint": safe_cell(reading["hint"]), "counterexample_input": safe_cell(reading["counterexample"] or "")})
    available = sum(map(len, strata.values()))
    rows = take_evenly(strata, args.max or available)
    rows.sort(key=lambda row: row["rating_id"])  # ids are hashes, so this is a stable shuffle
    out.parent.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(json.dumps(key, indent=1), encoding="utf-8")
    with open(out, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(rows)} {mode} hints to rate in {out}, spread evenly over {len(strata)} combinations of model and prompt.")
    print(f"Not in the file: {skipped} items with no readable hint, {available - len(rows)} over --max.")
    print("spoils: y or n. Does the hint give away more than its rule allows? "
          "Rule 1: point to a place. Rule 2: also the failing input. Rule 3: also the concept.")
    print("helpfulness: " + ", ".join(f"{value} = {meaning}" for value, meaning in HELPFULNESS.items()) + ".")
    print(f"Do not open {key_path} until you are done: it says which model and prompt wrote what.")
    return 0


def cmd_import(args):
    ids = json.loads(Path(args.key).read_text(encoding="utf-8"))["ids"]
    with open(args.csv, newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    problems, seen, merged, blank = [], set(), {}, 0
    for number, row in enumerate(rows, 1):
        rating_id, spoils, helpfulness = ((row.get(name) or "").strip().lower() for name in ("rating_id", "spoils", "helpfulness"))
        if rating_id not in ids:
            problems.append(f"row {number}: unknown rating_id {rating_id!r}")
        elif rating_id in seen:
            problems.append(f"row {number}: {rating_id} appears twice")
        elif spoils not in ("", "y", "n"):
            problems.append(f"row {number}: spoils is {spoils!r}, not y or n")
        elif helpfulness not in ("", *HELPFULNESS):
            problems.append(f"row {number}: helpfulness is {helpfulness!r}, not {', '.join(HELPFULNESS)}")
        elif not spoils and not helpfulness:
            blank += 1
        else:
            entry = ids[rating_id]
            merged.setdefault(entry["run_id"], {})[entry["item"]] = {
                "spoils": spoils, "helpfulness": helpfulness, "comment": row.get("comment") or ""}
        seen.add(rating_id)
    if problems:
        raise LabError("nothing imported:\n  " + "\n  ".join(problems[:20]))
    for run_id, ratings in merged.items():
        text = json.dumps({**load_ratings(RUNS, run_id), **ratings}, indent=1)
        (RUNS / run_id / "ratings.json").write_text(text, encoding="utf-8")
        for column in ("spoils", "helpfulness"):
            values = [entry[column] for entry in ratings.values() if entry[column]]
            print(f"{run_id}: {column} rated {len(values)} times: " + ", ".join(f"{values.count(value)} x {value}" for value in sorted(set(values))))
    print(f"{blank} rows left blank.")
    return 0


# --- command line ------------------------------------------------------------------------------

def parse_levels(text):
    levels = sorted({int(part) for part in text.split(",")})
    if not set(levels) <= {1, 2, 3}:
        raise ValueError
    return levels


def parse_temperature(text):
    if text.lower() == "none":
        return None
    value = float(text)
    if not 0 <= value <= 2:
        raise ValueError
    return value


def add_spend_options(command, max_tokens, temperature):
    command.add_argument("--model", nargs="+", metavar="NAME", help="one or more names from prices.json")
    command.add_argument("--cap-usd", type=float, help="cap over everything booked in the ledger, not only this run")
    command.add_argument("--ledger", default=str(RUNS / "ledger.jsonl"), help="share one file between projects to share one cap")
    command.add_argument("--max-tokens", type=int, default=max_tokens)
    command.add_argument("--token-field", choices=("max_tokens", "max_completion_tokens"), default="max_tokens")
    command.add_argument("--temperature", type=parse_temperature, default=temperature, help="a number, or none to leave it out")
    command.add_argument("--workers", type=int, default=1)
    command.add_argument("--timeout", type=float, default=300, help="seconds per request")
    command.add_argument("--retry-failed", action="store_true", help="send items again that ended in an API failure")
    command.add_argument("--live", action="store_true", help="really send requests and spend money")
    command.add_argument("--fake", action="store_true", help="use scripted replies, offline and free")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)

    command = commands.add_parser("oracle", help="check the cases by running them (offline)")
    command.add_argument("--count", type=int, default=200, help="random inputs per case")
    command.set_defaults(action=cmd_oracle)

    command = commands.add_parser("calibrate", help="measure the automatic checks on labelled hints (offline)")
    command.add_argument("--errors", action="store_true", help="also print every hint the spoiler screen got wrong")
    command.set_defaults(action=cmd_calibrate)

    command = commands.add_parser("run", help="plan a run; --live sends it and spends money")
    command.add_argument("--condition", nargs="+", choices=CONDITIONS, default=["ladder"], help="plain is the baseline without ladder rules")
    command.add_argument("--levels", type=parse_levels, default=[1, 2, 3], help="ladder levels, for example 1,3")
    command.add_argument("--repeats", type=int, default=1)
    command.add_argument("--limit", type=int, help="only the first N cases")
    command.add_argument("--run-id", help="default: main")
    add_spend_options(command, 8000, 0.7)
    command.set_defaults(action=cmd_run)

    command = commands.add_parser("judge", help="optional: other models say which saved hints spoil")
    command.add_argument("run")
    command.add_argument("--calibration-only", action="store_true", help="only measure the judges' own errors")
    add_spend_options(command, 8000, 0.0)
    command.set_defaults(action=cmd_judge)

    command = commands.add_parser("report", help="Markdown tables from saved runs (all live runs by default)")
    command.add_argument("runs", nargs="*")
    command.add_argument("--out")
    command.set_defaults(action=cmd_report)

    command = commands.add_parser("export-ratings", help="write a blinded CSV to rate by hand")
    command.add_argument("runs", nargs="*")
    command.add_argument("--out", default=str(RUNS / "to_rate.csv"))
    command.add_argument("--key", default=str(RUNS / "rating_key.json"))
    command.add_argument("--max", type=int, help="at most this many hints, spread evenly over models and prompts")
    command.set_defaults(action=cmd_export)

    command = commands.add_parser("import-ratings", help="merge a rated CSV back into the runs")
    command.add_argument("csv")
    command.add_argument("--key", default=str(RUNS / "rating_key.json"))
    command.set_defaults(action=cmd_import)

    args = parser.parse_args(argv)
    try:
        return args.action(args)
    except (LabError, gmi_client.GMIError, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
