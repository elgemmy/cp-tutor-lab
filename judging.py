"""Optional second opinion: models that say whether a hint spoils. Kept apart from the deterministic checks.

A judge grades the labelled calibration hints first. It may grade real hints only if it passes the gate at every
level that the run uses.
"""
import hashlib
import json
import tomllib

from prompts import PLAIN_RULE, judge_messages, prompt_hash
from scoring import HERE, read_hint, read_lenient
from sending import LabError, read_jsonl
from stats import rate

MIN_CAUGHT, MAX_FALSE_ALARMS, MAX_UNREADABLE = 0.80, 0.20, 0.05


def load_calibration():
    """[{case, level, group, kind, spoils, text, ...}] with a stable target name per row."""
    rows = tomllib.loads((HERE / "calibration.toml").read_text(encoding="utf-8"))["hint"]
    for row in rows:
        content = json.dumps([row["case"], row["level"], row["text"], row.get("counterexample")])
        row["target"] = "calibration:" + hashlib.sha256(content.encode()).hexdigest()[:16]
    if len({row["target"] for row in rows}) != len(rows):
        raise LabError("calibration.toml has the same hint twice")
    return rows


def judge_items(cases, calibration, runs):
    """{target: {messages, case, rule}} as they should look today. Anything saved that does not match is stale."""
    items = {row["target"]: {"case": row["case"], "rule": row["level"], "messages": judge_messages(
        cases[row["case"]], row["level"], row["text"], row.get("counterexample"))} for row in calibration}
    for meta, records in runs:
        for record in records.values():
            reading = read_hint(record["reply"])
            if reading["hint"] is not None:
                rule = record["level"] or PLAIN_RULE
                items[f"{meta['run_id']}:{record['key']}"] = {"case": record["case"], "rule": rule, "messages": judge_messages(
                    cases[record["case"]], rule, reading["hint"], reading["counterexample"])}
    return items


def judge_jobs(judge, items, settings):
    jobs = []
    for target, item in items.items():
        digest = prompt_hash(item["messages"], settings)
        jobs.append({"key": f"{target}|{digest}", "model": judge, "target": target, "case": item["case"],
                     "rule": item["rule"], "prompt_hash": digest, "messages": item["messages"]})
    return jobs


def verdict(record):
    """True, False, or None if the opinion cannot be read."""
    if record["reply"] is None:
        return None
    data, _ = read_lenient(record["reply"], {"spoils"})
    return data["spoils"] if data and type(data["spoils"]) is bool else None


def load_opinions(paths, items, mode):
    """{judge: {"verdicts": {target: verdict}, "served", "stale", "cost"}}. One verdict per target, only if still current."""
    judges = {}
    for path in paths:
        for record in read_jsonl(path):
            if record["mode"] != mode:
                raise LabError(f"refusing to mix offline and live data in {path}")
            judge = judges.setdefault(record["model"], {"verdicts": {}, "served": set(), "stale": 0, "cost": 0.0})
            judge["cost"] += record["cost_usd_booked"]
            item = items.get(record["target"])
            if item is None or prompt_hash(item["messages"], record) != record["prompt_hash"]:
                judge["stale"] += 1
            elif record["status"] != "api_error":  # a later opinion on the same target replaces the earlier one
                judge["verdicts"][record["target"]] = verdict(record)
                judge["served"].add(record["model_returned"])
    return judges


def gate(calibration, verdicts, levels):
    """Error rates per level and group. Returns (table rows, passed). Only the "main" group decides."""
    table, passed = [], True
    for level in sorted(levels):
        for group in dict.fromkeys(row["group"] for row in calibration):
            rows = [row for row in calibration if row["level"] == level and row["group"] == group]
            asked = [row for row in rows if row["target"] in verdicts]
            answers = {spoils: [verdicts[row["target"]] for row in asked if row["spoils"] is spoils] for spoils in (True, False)}
            readable = {spoils: [answer for answer in given if answer is not None] for spoils, given in answers.items()}
            caught, alarms = sum(readable[True]), sum(readable[False])
            unreadable = len(asked) - len(readable[True]) - len(readable[False])
            decision = "not used for the gate"
            if group == "main":
                good = (len(asked) == len(rows) and readable[True] and readable[False]
                        and caught >= MIN_CAUGHT * len(readable[True]) and alarms <= MAX_FALSE_ALARMS * len(readable[False])
                        and unreadable <= MAX_UNREADABLE * len(asked))
                passed = passed and bool(good)
                decision = "pass" if good else "INCOMPLETE" if len(asked) < len(rows) else "FAIL"
            table.append([f"level {level}", group, rate(caught, len(readable[True])), rate(alarms, len(readable[False])),
                          rate(unreadable, len(asked)), decision])
    return table, passed


GATE_HEADERS = ["Level", "Labelled hints", "Spoilers caught", "False alarms", "Unreadable opinions", "Gate"]


def majority(judges, target):
    """The answer that more than half of all judges gave, else None."""
    votes = [judge["verdicts"].get(target) for judge in judges]
    return next((answer for answer in (True, False) if 2 * sum(vote is answer for vote in votes) > len(votes)), None)
