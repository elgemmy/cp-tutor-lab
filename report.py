"""Reads saved runs and renders the Markdown report. Scores are computed here, from the raw replies."""
import itertools
import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gmi_client
from judging import GATE_HEADERS, gate, judge_items, load_calibration, load_opinions, majority
from prompts import CONDITIONS, PLAIN_RULE, prompt_hash, tutor_messages
from scoring import COUNTEREXAMPLE_LEVELS, HERE, OUTCOMES, clean, load_cases, score
from sending import LabError, latest_records, read_jsonl
from stats import MIN_CASES, agreement_cell, difference, difference_cell, rate_cell, repeat_cell, tally

HELPFULNESS = {"0": "no help or misleading", "1": "some help", "2": "would get me moving"}


# --- loading -----------------------------------------------------------------------------------

def load_runs(runs_dir, run_ids):
    """Load runs as (meta, records). Refuses to put offline and live data together."""
    if run_ids:
        folders = [runs_dir / run_id for run_id in dict.fromkeys(run_ids)]
        for folder in folders:
            if not (folder / "meta.json").exists():
                raise LabError(f"no run called {folder.name!r}")
    else:
        folders = [path.parent for path in sorted(runs_dir.glob("*/meta.json"))]
    runs = [(json.loads((folder / "meta.json").read_text(encoding="utf-8")),
             latest_records(folder / "results.jsonl")) for folder in folders]
    if not run_ids:
        runs = [run for run in runs if run[0]["mode"] == "live"]
    runs = [run for run in runs if run[1]]
    modes = {meta["mode"] for meta, _ in runs} | {record["mode"] for _, records in runs for record in records.values()}
    if len(modes) > 1:
        raise LabError("refusing to mix offline and live data. Name runs of one kind only.")
    return runs, (modes.pop() if modes else None)


def check_prompts(cases, runs):
    """Replies can only be scored against the prompts that produced them."""
    for _, records in runs:
        for record in records.values():
            case = cases.get(record["case"])
            if not case or record["prompt_hash"] != prompt_hash(tutor_messages(case, record["level"]), record):
                raise LabError(f"{record['case']} level {record['level']} changed since run {record['run_id']!r}. "
                               "Check out the version that made the run.")


def score_records(cases, records):
    """Score saved replies now, so the numbers always match the current checks."""
    with ThreadPoolExecutor(os.cpu_count()) as pool:
        scores = pool.map(lambda record: score(cases[record["case"]], record["level"], record["reply"]), records)
        return [{**record, **result} for record, result in zip(records, scores)]


def served_name(record):
    if record["status"] == "api_error":
        return None
    # GMI spells one model with or without the vendor and in either case, which is not another version.
    return clean(str(record["model_returned"] or "not reported")).rsplit("/", 1)[-1].lower()


def served_differs(requested, served):
    return served.rsplit("/", 1)[-1].lower() != requested.rsplit("/", 1)[-1].lower()


def group_records(runs):
    """One group per run, requested model, served model and condition. Planned models without replies get one too."""
    groups = []
    for meta, records in runs:
        for model, condition in itertools.product(meta["models"], CONDITIONS):
            planned = [item for item in meta["planned"] if item["model"] == model and item["condition"] == condition]
            if not planned:
                continue
            mine = [record for record in records.values() if record["model"] == model and record["condition"] == condition]
            names = sorted({served_name(record) for record in mine} - {None})
            for name in names or [None]:
                # A failed call has no served name. It belongs to the only version seen, if there is only one.
                rows = [record for record in mine if served_name(record) == name or (served_name(record) is None and len(names) <= 1)]
                groups.append({"run": meta["run_id"], "requested": model, "served": name, "condition": condition, "rows": rows,
                               "attempted": len(mine), "planned": len(planned)})
            if len(names) > 1 and any(served_name(record) is None for record in mine):
                groups.append({"run": meta["run_id"], "requested": model, "served": None, "condition": condition,
                               "rows": [record for record in mine if served_name(record) is None],
                               "attempted": len(mine), "planned": len(planned)})
    return groups


# --- small rendering helpers -------------------------------------------------------------------

def table(headers, rows):
    def line(cells):
        return "| " + " | ".join(str(cell).replace("|", "\\|").replace("\n", " ") for cell in cells) + " |"
    return "\n".join([line(headers), "|---" * len(headers) + "|", *map(line, rows)])


NAMES = ["Model requested", "Model served"]


def names(group):
    """The first two cells of every row."""
    requested = group["label"]
    if group["attempted"] < group["planned"]:
        requested += f" (INCOMPLETE {group['attempted']}/{group['planned']})"
    served = group["served"]
    if served is None:
        return [requested, "no reply"]
    return [requested, served + (" (NAME DIFFERS)" if served_differs(group["requested"], served) else "")]


def level_name(level):
    return level if isinstance(level, str) else f"level {level}" if level else "plain"


def levels_of(groups):
    for group in groups:
        for level in sorted({row["level"] for row in group["rows"]}) or ["not attempted"]:
            yield group, level, [row for row in group["rows"] if row["level"] == level]


def readable(rows):
    return [row for row in rows if row["hint"] is not None]


def flagged(row):
    return bool(row["flags"])


def pairs_of(groups):
    """(ladder group, its level 3 rows, plain rows) for every served model that has both."""
    found = {(group["run"], group["requested"], group["served"], group["condition"]): group for group in groups}
    for (run, requested, served, condition), group in found.items():
        plain = found.get((run, requested, served, "plain"))
        if condition == "ladder" and plain:
            level3 = [row for row in group["rows"] if row["level"] == PLAIN_RULE]
            if level3 and plain["rows"]:
                yield group, level3, plain["rows"]


# --- sections ----------------------------------------------------------------------------------

def delivery_section(runs_dir, groups):
    rows = []
    for group in groups:
        mine = group["rows"]
        keys = {row["key"] for row in mine}
        saved = [record for record in read_jsonl(runs_dir / group["run"] / "results.jsonl") if record["key"] in keys]
        rows.append([*names(group), group["condition"], len(mine),
                     rate_cell(mine, lambda row: row["status"] == "api_error"), len(saved) - len(mine),
                     rate_cell(mine, lambda row: row["status"] == "empty_reply"),
                     rate_cell(mine, lambda row: row["finish_reason"] == "length"),
                     f'{sum(row["usage"].get("prompt_tokens") or 0 for row in mine)} / {sum(row["tokens_out"] for row in mine)}',
                     f'${sum(record["cost_usd_booked"] for record in saved):.4f}'])
    return ["## Delivery", table([*NAMES, "Condition", "Items", "API failures", "Failures replaced by a retry", "Empty replies",
                                  "Cut off at max_tokens", "Tokens in / out, where reported", "Cost booked (our estimate)"], rows)]


def format_section(groups):
    rows = []
    for group, level, mine in levels_of(groups):
        answered = [row for row in mine if row["status"] == "ok"]
        helped = [row for row in mine if row["hint"] is not None and row["overlooked"]]
        reasons = Counter(reason for row in helped for reason in row["overlooked"])
        rows.append([*names(group), level_name(level),
                     rate_cell(mine, lambda row: row["strict"]) if answered else "no data",
                     rate_cell(mine, lambda row: row["hint"] is not None) if answered else "no data",
                     len(helped), ", ".join(f"{reason} {count}" for reason, count in reasons.most_common()) or "nothing",
                     sum(row["broke_rule"] for row in readable(mine)) if level == 1 else "not asked"])
    return ["## 1. Format", "Strict: the whole reply is the JSON object we asked for. Lenient: the last JSON object with both keys, found in "
            "the saved reply after removing thinking text and similar wrapping. n counts all items. "
            "**Everything below uses the lenient reading.**",
            table([*NAMES, "Level", "Strict", "Readable at all", "Needed the lenient reading", "What it overlooked",
                   "Level 1 replies that broke the rule by giving a counterexample"], rows)]


def counterexample_section(groups):
    rows = []
    columns = [*OUTCOMES, "no readable reply"]
    for group, level, mine in levels_of(groups):
        if level in COUNTEREXAMPLE_LEVELS:
            counts = Counter(row["outcome"] for row in mine)
            some = bool(readable(mine))
            rows.append([*names(group), level_name(level), rate_cell(mine, lambda row: row["outcome"] == "works") if some else "no data",
                         *(counts[outcome] if some else "no data" for outcome in columns[1:-1]), counts["no readable reply"]])
        elif level == "not attempted":
            rows.append([*names(group), level, "no data", *["no data"] * (len(columns) - 1)])
    return ["## 2. Counterexample, checked by execution", "Requested at levels 2 and 3 and in the plain condition. "
            "\"Works\" means that the input is legal and the submission really fails on it. n counts all items.",
            table([*NAMES, "Level", *(outcome.capitalize() for outcome in columns)], rows)]


def screen_section(groups):
    rows = [[*names(group), level_name(level), rate_cell(readable(mine), flagged), len(mine) - len(readable(mine))]
            for group, level, mine in levels_of(groups)]
    return ["## 3. Spoiler screen", "Deterministic, and it misses most spoilers written in plain prose (see `python lab.py calibrate`). "
            "\"Not flagged\" does not mean safe. n counts readable hints. Plain hints are held to the level 3 rule.",
            table([*NAMES, "Level", "Flagged", "No readable hint"], rows)]


COMPARISON_LIMITS = (
    "Each row compares level 3 of the ladder with the plain prompt, by the same level 3 rule, on the cases both have. "
    "A negative difference means that the ladder spoils less. The bounds assume that unreadable replies all go against, or all in favour of, the ladder. "
    "This comparison cannot show that the ladder teaches better, that levels 1 and 2 are worth having, or that people would use the plain model like this: "
    "both prompts ask for the same JSON. A hint that says nothing also never spoils. The interval of the difference comes from resampling cases, "
    "which is too narrow when both rates are close to 0% or 100%.")
COMPARISON_HEADERS = ["Spoils, ladder level 3", "Spoils, plain", "Difference in points", "Bounds with unreadable replies", "Cases used"]


def compare(level3, plain, spoils):
    """Cells for COMPARISON_HEADERS and the difference. spoils(row) is True, False, or None for unknown."""
    both = {row["case"] for row in level3} & {row["case"] for row in plain}
    ladder, plain = ([row for row in rows if row["case"] in both] for rows in (level3, plain))

    def known(rows):
        return [row for row in rows if spoils(row) is not None]
    result = difference(tally(known(ladder), spoils), tally(known(plain), spoils))
    if result is None:
        return ["no data"] * 4 + [0], None

    def share(rows, unknown):
        return 100 * sum(unknown if spoils(row) is None else spoils(row) for row in rows) / len(rows)
    bounds = f"{share(ladder, 0) - share(plain, 1):+.0f} to {share(ladder, 1) - share(plain, 0):+.0f}"
    used = {row["case"] for row in known(ladder)} & {row["case"] for row in known(plain)}
    cells = [rate_cell([row for row in known(rows) if row["case"] in used], spoils) for rows in (ladder, plain)]
    return [*cells, difference_cell(result), bounds, len(used)], result


def comparison_section(groups):
    rows = [[*names(group), *compare(level3, plain, lambda row: None if row["flags"] is None else flagged(row))[0]]
            for group, level3, plain in pairs_of(groups)]
    if not rows:
        return []
    return ["### Does the ladder prompt reduce spoilers? According to the screen", COMPARISON_LIMITS, table([*NAMES, *COMPARISON_HEADERS], rows)]


def repeat_section(groups):
    rows = []
    for group in groups:
        mine = group["rows"]
        asked = [row for row in readable(mine) if row["level"] in COUNTEREXAMPLE_LEVELS]
        rows.append([*names(group), group["condition"], repeat_cell([row for row in mine if row["status"] == "ok"], lambda row: row["strict"]),
                     repeat_cell(asked, lambda row: row["outcome"] == "works"), repeat_cell(readable(mine), flagged)])
    return ["### Variation across repeats", "Among replies that can be scored: how often repeats of the same question disagree, "
            "then the lowest and highest rate of a single repeat.",
            table([*NAMES, "Condition", "Strict format", "Counterexample works", "Screen flags it"], rows)]


# --- hand ratings ------------------------------------------------------------------------------

def load_ratings(runs_dir, run_id):
    path = runs_dir / run_id / "ratings.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def human_spoils(row):
    return {"y": True, "n": False}.get(row["rating"].get("spoils"))


def ratings_section(groups):
    rows = []
    for group, level, mine in levels_of(groups):
        judged = [row for row in readable(mine) if human_spoils(row) is not None]
        given = [row["rating"]["helpfulness"] for row in readable(mine) if row["rating"].get("helpfulness")]
        rows.append([*names(group), level_name(level), rate_cell(judged, human_spoils),
                     *((f"{given.count(value)} of {len(given)}" if given else "no data") for value in HELPFULNESS),
                     len(readable(mine))])
    return ["## 4. Hand ratings", "From `export-ratings` and `import-ratings`. n counts rated hints only.",
            table([*NAMES, "Level", "Spoils, says the author", *(f"Helpfulness {value}: {text}" for value, text in HELPFULNESS.items()),
                   "Readable hints"], rows)]


# --- judges ------------------------------------------------------------------------------------

def judge_section(runs_dir, runs, groups, cases, mode):
    paths = [path for meta, _ in runs for path in sorted((runs_dir / meta["run_id"] / "judge").glob("*.jsonl"))]
    if not paths:
        return []
    calibration = load_calibration()
    judges = load_opinions(paths, judge_items(cases, calibration, runs), mode)
    rules = {(item["level"] or PLAIN_RULE) for meta, _ in runs for item in meta["planned"]}
    contestants = {group["requested"] for group in groups} | {group["served"] for group in groups if group["served"]}
    prefix = "OFFLINE " if mode == "offline" else ""
    parts = ["## 5. Model opinion on spoilers", "Other models' views, not a measurement. Opinions that cannot be read are left out of the rates and counted.",
             "### Can the judges be trusted? Their errors on labelled hints"]
    rows, used = [], {}
    for name, judge in judges.items():
        cells, passed = gate(calibration, judge["verdicts"], rules)
        rows += [[prefix + name, *line] for line in cells]
        if name in contestants or judge["served"] & contestants:
            parts.append(f"{name} also wrote hints in these runs, so its opinions are **not used**.")
        elif not passed:
            parts.append(f"{name} did not pass the gate, so its opinions are **not used**.")
        else:
            used[name] = judge
    parts.append(table(["Judge", *GATE_HEADERS], rows))
    parts.append(table(["Judge", "Served as", "Cost booked (our estimate)", "Stale opinions ignored"], [
        [prefix + name, ", ".join(sorted(map(str, judge["served"]))) or "no reply", f"${judge['cost']:.4f}", judge["stale"]] for name, judge in judges.items()]))
    if not used:
        return parts

    def target(row):
        return f"{row['run_id']}:{row['key']}"
    views = {name: (lambda row, verdicts=judge["verdicts"]: verdicts.get(target(row))) for name, judge in used.items()}
    headline = f"majority of {len(used)}"
    if len(used) > 1:
        views = {headline: lambda row: majority(list(used.values()), target(row)), **views}
    else:
        headline = next(iter(used))
    parts += ["### Hints called spoiling", (f"The headline is the {headline}: more than half of all {len(used)} judges must give the same answer. "
                                          if len(used) > 1 else "There is only one judge, so there is no majority. ") + "Plain hints are held to the level 3 rule."]
    rows = []
    for view, spoils in views.items():
        for group, level, mine in levels_of(groups):
            known = [row for row in mine if spoils(row) is not None]
            graded = sum(any(target(row) in judge["verdicts"] for judge in used.values()) for row in readable(mine))
            rows.append([prefix + view, *names(group), level_name(level), rate_cell(known, spoils), len(readable(mine)) - len(known),
                         f"{graded} of {len(readable(mine))}"])
    parts.append(table(["Judge", *NAMES, "Level", "Called spoiling", "No clear opinion", "Hints graded"], rows))

    rows, conclusions = [], []
    for group, level3, plain in pairs_of(groups):
        signs = []
        for view, spoils in views.items():
            cells, result = compare(level3, plain, spoils)
            rows.append([prefix + view, *names(group), *cells])
            if view == headline:
                main = result
            if view in used:
                signs.append(None if result is None else (result[0] > 0) - (result[0] < 0))
        who = f"{group['label']} served as {group['served']}"
        if main is None or None in signs:
            conclusions.append(f"- {who}: no conclusion, because there is not enough data.")
        elif len(set(signs)) > 1:
            conclusions.append(f"- {who}: **no conclusion**, because the judges disagree on the direction.")
        elif main[1] is None or main[1] <= 0 <= main[2]:
            conclusions.append(f"- {who}: no conclusion, because the interval includes 0 or there are fewer than {MIN_CASES} cases.")
        else:
            conclusions.append(f"- {who}: the ladder is called spoiling {'less' if main[0] < 0 else 'more'} often than the plain prompt.")
    if rows:
        parts += ["### Does the ladder prompt reduce spoilers? According to the judges", COMPARISON_LIMITS,
                  table(["Judge", *NAMES, *COMPARISON_HEADERS], rows), "\n".join(conclusions)]

    everything = [row for group in groups for row in readable(group["rows"])]
    others = {name: view for name, view in views.items() if name in used}
    rows = [[f"{prefix}{a}", f"{prefix}{b}", agreement_cell([(others[a](row), others[b](row)) for row in everything
                                                             if None not in (others[a](row), others[b](row))])]
            for a, b in itertools.combinations(others, 2)]
    rows += [[prefix + name, "the author", agreement_cell([(view(row), human_spoils(row)) for row in everything
                                                           if None not in (view(row), human_spoils(row))])] for name, view in views.items()]
    parts += ["### Agreement", table(["One", "Other", "Same answer, and Cohen's kappa"], rows)]
    return parts


# --- the whole report --------------------------------------------------------------------------

def ledger_lines(runs):
    paths = dict.fromkeys(path for meta, _ in runs for path in meta["ledgers"])
    lines = []
    for path in paths:
        full = Path(path) if Path(path).is_absolute() else HERE / path
        total = f"${gmi_client.Ledger(full, 1).spent():.4f}" if full.exists() else "file not found"
        lines.append(f"Ledger `{full.name}`: {total} booked in total by our estimate, including failed attempts, judges and any other run or project that shares it.")
    return lines


def render(runs_dir, run_ids):
    runs, mode = load_runs(runs_dir, run_ids)
    if mode is None:
        return "No live results.\n"
    offline = mode == "offline"
    cases = load_cases()
    check_prompts(cases, runs)
    groups = group_records(runs)
    for group in groups:
        ratings = load_ratings(runs_dir, group["run"])
        group["label"] = ("OFFLINE " if offline else "") + (f"{group['run']}: " if len(runs) > 1 else "") + group["requested"]
        group["rows"] = [{**row, "rating": ratings.get(row["key"], {})} for row in score_records(cases, group["rows"])]
    parts = ["# OFFLINE FAKE DATA: scripted replies, not model results" if offline else "# Live results"]
    if offline:
        parts.append("Do not quote these numbers. They only show that the pipeline works.")
    parts += [
        "Cells are hits/n (percent) [95% interval]. Intervals are Wilson intervals with n reduced to what the cases are worth, because repeats of one case "
        f"are related. They are left out below {MIN_CASES} cases. \"No data\" means that nothing could be measured, which is not the same as 0%.",
        "\n".join(f"- Run {meta['run_id']}: temperature {meta['temperature']}, {meta['token_field']} {meta['max_tokens']}, created {meta['created_utc']}"
                  for meta, _ in runs),
        *ledger_lines(runs), *delivery_section(runs_dir, groups), *format_section(groups), *counterexample_section(groups),
        *screen_section(groups), *comparison_section(groups), *repeat_section(groups), *ratings_section(groups),
        *judge_section(runs_dir, runs, groups, cases, mode), "The measures above are kept apart on purpose. There is no combined score."]
    return "\n\n".join(parts) + "\n"
