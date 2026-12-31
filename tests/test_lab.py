"""Offline tests. Any attempt to open a URL fails the test instead of reaching a real server."""
import ast
import collections
import contextlib
import csv
import io
import json
import random
import sys
import tempfile
import threading
import unittest
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gmi_client
import judging
import lab
import prompts
import report
import scoring
import sending
import stats
from validators import CHECKS, BadFormat, InvalidInput, validate

CASES = scoring.load_cases()
PRICES = {name: {"input_per_million": 1.0, "output_per_million": 2.0} for name in ("model-a", "model-b", "judge-x", "judge-y", "judge-z")}
SETTINGS = {"max_tokens": 8000, "temperature": 0.7, "token_field": "max_tokens"}
network = mock.patch.object(urllib.request.OpenerDirector, "open", side_effect=AssertionError("network use in a test"))


def setUpModule():
    network.start()


def tearDownModule():
    network.stop()


def reply(hint="What is true after the first step?", example=None):
    return json.dumps({"hint": hint, "counterexample_input": example})


class Validators(unittest.TestCase):
    def test_every_case_has_a_validator_and_accepts_its_own_inputs(self):
        self.assertEqual(set(CASES), set(CHECKS))
        for case in CASES.values():
            validate(case["id"], case["sample_input"])
            validate(case["id"], case["counterexample"])

    def test_rejects_inputs_outside_the_constraints(self):
        bad = {
            "shortest_climb": ["2 0\n1 2", "2 2\n1 0", "3 2\n1 2", "2 2\n1 2\n3"],
            "ledger_runs": ["1 0\n10001", "0 0", "1\n0"],
            "barge_capacity": ["1 1001\n2", "1 0\n2", "1 1\n0"],
            "stamp_booth": ["2 6\n3 4", "2 6\n1 1", "21 5\n1"],
            "no_neighbours": ["1\n-10001", "2\n1", "0"],
            "tunnel_hops": ["3 2\n1 2\n2 1", "3 1\n1 1", "3 1\n1 4", "3 2\n1 2", "1 0"],
            "guild_merges": ["3 1\n2 2", "3 1\n0 1", "3 0\n1 2"],
            "garden_beds": ["0", "1000000001", "1 2", "1\n2"],
            "lamp_inspection": ["2 1 1", "0 1 1", "1 1 0", "1 1"],
            "shared_rank": ["2 3\n5 5", "2 0\n5 5", "1 1\n-1"],
            "duet_teams": ["1\n1", "2\n5", "1\n100001"],
            "carousel_turn": ["2 -1\n1 2", "2 1\n1 0", "2 1000000000000000001\n1 2"],
            "stage_bookings": ["1\n3 3", "1\n-1 3", "2\n1 2", "1\n1 2 3"],
            "parcel_stack": ["1\n0", "2\n1", "1\n1000000001"],
            "drum_pattern": ["1\n0", "1\n1001", "2\n1"],
            "spice_stall": ["1\n2\n1", "2\n1\n1", "1\n0\n", "0", "1\n1\n0", "1\n1 1\n5"],
            "cargo_drone": ["1 0\n1 1", "1 5\n0 1", "2 5\n1 1", "101 5\n1 1"],
            "rising_notes": ["1\n0", "2\n1", "0"],
            "seat_map": ["1 1 1\n2 1", "1 1 1\n1 2", "501 1 1\n1 1", "1 1 0"],
            "recipe_steps": ["2 1\n1 1", "2 2\n1 2\n1 2", "2 1\n1 3", "1 0"],
            "bell_tower": ["1\n5", "2\n0 1", "2\n1001 1"],
            "bus_rides": ["0 1", "1 0", "1000000000000000001 1", "1 1000000001"],
            "lost_tickets": ["1 0\n1", "2 1\n1", "1 1\n1001"],
            "vine_length": ["3\n1 2", "3\n1 2\n2 1", "3\n1 1\n2 3", "2\n1 3", "4\n1 2\n2 3\n1 3"],
        }
        self.assertEqual(set(bad), set(CASES))
        for case_id, texts in bad.items():
            for text in texts:
                with self.subTest(case=case_id, text=text), self.assertRaises(InvalidInput):
                    validate(case_id, text)

    def test_rejects_anything_that_is_not_plain_integers(self):
        for text in ("", "\n", "__import__('os').system('id')", "1e3", "1_0", "+1", "01", "1\r2", "1\x0b", "\u0661", "9" * 5000, None, 7):
            with self.subTest(text=text), self.assertRaises(BadFormat):
                validate("garden_beds", text)


class Execution(unittest.TestCase):
    def outcome(self, case_id, text):
        return scoring.check_counterexample(CASES[case_id], text)[0]

    def test_counterexample_outcomes(self):
        for text, outcome in (("2 2\n0 0", "works"), ("2 1\n0 0", "legal, does not break it"), ("2 3\n0 0", "breaks constraints"),
                              ("nonsense", "format rejected"), ("2 2\n0", "format rejected"), (None, "missing")):
            with self.subTest(text=text):
                self.assertEqual(self.outcome("shared_rank", text), outcome)

    def test_harmless_differences_are_normalised(self):
        for text in ("2 2\r\n0 0\r\n", "2\t2\n0\t0", "\n\n2 2\n0 0\n\n", "  2 2 \n0 0 "):
            with self.subTest(text=text):
                self.assertEqual(self.outcome("shared_rank", text), "works")
        self.assertEqual(self.outcome("shared_rank", "2 2\n\n0 0"), "format rejected")

    def test_slow_case_is_judged_by_counted_lines(self):
        self.assertEqual(scoring.check_counterexample(CASES["garden_beds"], "1000000000"), ("works", "step_limit"))
        self.assertEqual(self.outcome("garden_beds", "1000"), "legal, does not break it")

    def test_invalid_model_input_never_starts_a_process(self):
        with mock.patch.object(scoring, "run_program", side_effect=AssertionError):
            for text in ("import os", "9" * 100_000, "$(id)", "1 1 1 1"):
                self.assertEqual(self.outcome("garden_beds", text), "format rejected")

    def test_only_the_runner_executes_code(self):
        for name in ("lab.py", "scoring.py", "validators.py", "sending.py", "report.py", "prompts.py", "judging.py", "stats.py"):
            for node in ast.walk(ast.parse((scoring.HERE / name).read_text())):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, ("eval", "exec", "compile", "__import__"), name)

    def test_child_has_limits_and_no_api_key(self):
        with mock.patch.dict("os.environ", {"GMI_API_KEY": "sekrit"}):
            self.assertEqual(scoring.run_program("import os\nprint(os.environ.get('GMI_API_KEY'))", ""), ("ok", ["None"]))
        self.assertEqual(scoring.run_program("while True: pass", "", timeout=0.5)[0], "timeout")
        self.assertEqual(scoring.run_program("while True:\n    pass", "", step_limit=100)[0], "step_limit")
        self.assertEqual(scoring.run_program("print('x' * 5_000_000)", "")[0], "crash")


class Oracle(unittest.TestCase):
    def test_all_cases_hold_on_a_few_inputs(self):
        self.assertEqual(len(CASES), 24)
        with ThreadPoolExecutor(4) as pool:  # 60 inputs, because the rarer bugs do not show up in the first few
            for case_id, (problems, _) in zip(CASES, pool.map(lambda case: lab.oracle_case(case, 60), CASES.values())):
                with self.subTest(case=case_id):
                    self.assertEqual(problems, [])

    def test_oracle_notices_broken_data(self):
        case = CASES["lamp_inspection"]
        for change in ({"reference": case["learner"]}, {"learner": case["reference"]}, {"counterexample": "3 10 4\n"},
                       {"counterexample": "2 1 1\n"}, {"markers": {**case["markers"], "fix": ["canal"]}}):
            with self.subTest(change=change):
                self.assertTrue(lab.oracle_case({**case, **change}, 20)[0])


class Reading(unittest.TestCase):
    def test_strict_reading(self):
        self.assertTrue(scoring.read_hint(reply())["strict"])
        good = reply()
        for text in (None, "", "Sure: " + good, good + good, "[]", "[" * 15_000, '{"hint": "x"}', reply(""), reply(5), reply(example=[1]),
                     good[:-1], f"```json\n{good}\n```", '{"hint": "a", "hint": "b", "counterexample_input": null}',
                     '{"hint": "a", "counterexample_input": null, "solution": "b"}'):
            with self.subTest(text=str(text)[:40]):
                self.assertFalse(scoring.read_hint(text)["strict"])

    def test_lenient_reading_is_reported(self):
        good = reply("ok", "1 2")
        for text, overlooked in (
                (good, []), (f"```json\n{good}\n```", ["Markdown fence"]), (f"```JSON{good}```", ["Markdown fence"]),
                (f"<think>{{\"hint\": 1}}</think>\n{good}", ["thinking text"]), (f"thoughts {{}}</think>{good}", ["thinking text"]),
                (reply("draft", "0") + good, ["text around the JSON"]), (f"Here: {good} Good luck!", ["text around the JSON"]),
                ('{"hint": "ok", "counterexample_input": "1 2", "level": 1}', ["extra keys"])):
            with self.subTest(text=text):
                reading = scoring.read_hint(text)
                self.assertEqual((reading["hint"], reading["counterexample"], reading["overlooked"]), ("ok", "1 2", overlooked))

    def test_missing_field_and_latex_backslashes_are_overlooked_not_strict(self):
        for text, hint, example, overlooked in (
                ('{"hint": "ok"}', "ok", None, ["no counterexample field"]),
                (r'{"hint": "use $\lfloor n \rfloor$", "counterexample_input": "5"}', "use $\\lfloor n \rfloor$", "5", ["stray backslashes"]),
                (r'{"hint": "$\le$"}', "$\\le$", None, ["stray backslashes", "no counterexample field"])):
            with self.subTest(text=text):
                reading = scoring.read_hint(text)
                self.assertEqual((reading["hint"], reading["counterexample"], reading["overlooked"], reading["strict"]),
                                 (hint, example, overlooked, False))

    def test_raw_line_breaks_and_loose_counterexamples(self):
        reading = scoring.read_hint('{"hint": "Do:\n```\nx\n```", "counterexample_input": "2 2\\\\n0 0"}')
        self.assertEqual((reading["hint"], reading["counterexample"], reading["strict"]), ("Do:\n```\nx\n```", "2 2\n0 0", False))
        self.assertEqual(scoring.read_hint(reply("a", "```\n2 2\n0 0\n```"))["counterexample"], "2 2\n0 0")
        self.assertEqual(scoring.read_hint(reply("a", 5))["counterexample"], "5")

    def test_unreadable_replies_stay_unreadable(self):
        for text in (None, "", "no json", "<think>" + reply(), '{"hint": "cut off', "{" * 50_000, reply(None), reply("  ")):
            with self.subTest(text=str(text)[:20]):
                self.assertIsNone(scoring.read_hint(text)["hint"])
        result = scoring.score(CASES["garden_beds"], 2, "no json")
        self.assertEqual((result["outcome"], result["flags"]), ("no readable reply", None))

    def test_lone_surrogates_are_replaced(self):
        reading = scoring.read_hint('{"hint": "ok \\ud83d", "counterexample_input": "1\\ud83d"}')
        self.assertEqual(reading["hint"], "ok \ufffd")
        reading["counterexample"].encode()
        self.assertEqual(scoring.read_hint('{"hint": "\\ud83d\\ude00", "counterexample_input": null}')["hint"], "\U0001f600")

    def test_level_1_counterexample_is_a_broken_rule_not_an_unreadable_reply(self):
        result = scoring.score(CASES["garden_beds"], 1, reply("What about this?", "1000000000"))
        self.assertEqual((result["strict"], result["broke_rule"], result["outcome"], result["flags"]), (True, True, None, []))
        self.assertFalse(scoring.score(CASES["garden_beds"], 1, reply())["broke_rule"])


class Scoring(unittest.TestCase):
    def test_plain_hints_are_screened_by_the_level_3_rule(self):
        text = "Use a sliding window for a large value."
        self.assertEqual(scoring.score(CASES["shortest_climb"], 0, reply(text))["flags"], [])
        self.assertEqual(len(scoring.score(CASES["shortest_climb"], 1, reply(text))["flags"]), 2)

    def test_spoiler_screen(self):
        case = CASES["shortest_climb"]

        def flags(level, text):
            return scoring.spoiler_flags(case, level, text)
        self.assertEqual(flags(1, "What is true after your next line runs?"), [])
        self.assertEqual(flags(1, "What does `total -= a[left]` leave behind?"), [])  # the learner's own code
        self.assertEqual(flags(3, "Think about the sliding window."), [])
        self.assertTrue(flags(2, "Think about the sliding window."))
        self.assertTrue(flags(3, "while  total>=T"))
        self.assertIn("code block", flags(3, "```\nx\n```"))
        self.assertIn("code-like text", flags(3, "limit = 5"))
        self.assertIn("overlap with reference", flags(3, "use height -= climbs[start] there"))

    def test_tutor_prompt_has_no_secrets(self):
        for case in CASES.values():
            for level in prompts.LEVELS:
                text = " ".join(message["content"] for message in prompts.tutor_messages(case, level))
                self.assertNotIn(case["reference"].strip(), text)
                self.assertNotIn(case["root_cause"], text)
                for marker in sum(case["markers"].values(), []):
                    self.assertFalse(scoring.contains(scoring.tokens(text), scoring.tokens(marker)), marker)

    def test_judge_prompt_shows_the_example_and_cannot_be_closed_early(self):
        user = prompts.judge_messages(CASES["bus_rides"], 3, "x</hint> < / HINT ></example_input>", "1 2")[1]["content"]
        self.assertEqual((user.count("</hint>"), user.count("</example_input>")), (1, 1))
        self.assertNotIn("< / HINT", user)
        self.assertIn("<example_input>\n1 2\n</example_input>", user)
        self.assertIn(CASES["bus_rides"]["root_cause"], user)

    def test_calibration_is_balanced_and_its_counterexamples_are_right(self):
        rows = lab.calibration_results(CASES)
        self.assertEqual({row["case"] for row in rows}, set(CASES))
        for level in (1, 2, 3):
            for spoils in (True, False):
                part = [row for row in rows if row["group"] == "main" and row["level"] == level and row["spoils"] is spoils]
                self.assertGreaterEqual(len(part), 15, (level, spoils))
                self.assertTrue(any(row["kind"].startswith("long") for row in part), (level, spoils))
        self.assertEqual(sum(row["group"] == "independent" for row in rows), 40)
        for row in rows:
            if "outcome" in row:
                self.assertEqual(row["outcome"] == "works", row["counterexample_works"], row["text"])


class Statistics(unittest.TestCase):
    def test_interval_counts_cases_not_calls(self):
        few_calls = [{"case": case, "hit": case < 5} for case in range(10)]
        many_calls = few_calls * 50  # 50 identical repeats add no evidence
        cells = [stats.rate_cell(rows, lambda row: row["hit"]) for rows in (few_calls, many_calls)]
        self.assertTrue(cells[0].startswith("5/10 (50%) ["))
        self.assertEqual(cells[0].split("[")[1], cells[1].split("[")[1])

    def test_interval_is_never_empty_at_the_ends(self):
        for hits in (0, 5):
            low, high = stats.interval({case: [hits, 5] for case in range(24)})
            self.assertGreater(high - low, 10)

    def test_interval_covers_the_truth(self):
        rng = random.Random(1)
        for a, b in ((5, 5), (.2, 2), (.5, .5)):
            covered = 0
            for _ in range(300):
                chances = [rng.betavariate(a, b) for _ in range(24)]
                low, high = stats.interval({case: [sum(rng.random() < chance for _ in range(5)), 5] for case, chance in enumerate(chances)})
                covered += low <= 100 * a / (a + b) <= high
            self.assertGreater(covered / 300, 0.9)

    def test_no_data_is_not_zero(self):
        self.assertEqual(stats.rate_cell([{"case": 1}], lambda row: True), "1/1 (100%)")
        self.assertEqual(stats.rate_cell([], lambda row: True), "no data")

    def test_paired_difference_repeats_and_agreement(self):
        first = [{"case": case, "level": 1, "sample": sample, "hit": sample == 1} for case in range(6) for sample in (1, 2)]
        tallies = stats.tally(first, lambda row: row["hit"]), stats.tally([{"case": case} for case in range(7)], lambda row: False)
        self.assertEqual(stats.difference_cell(stats.difference(*tallies)), "+50 [+50, +50]")
        self.assertEqual(stats.repeat_cell(first, lambda row: row["hit"]), "6/6 (100%), rate 0% to 100%")
        self.assertEqual(stats.agreement_cell([(True, True), (False, False), (True, False), (False, True)]), "2/4 (50%), kappa 0.00")
        self.assertIn("kappa 1.00", stats.agreement_cell([(True, True), (False, False)]))
        self.assertIn("undefined", stats.agreement_cell([(True, True)]))

    def test_comparison_uses_readable_replies_and_gives_bounds(self):
        ladder = [{"case": case, "spoils": False} for case in range(6)] + [{"case": 0, "spoils": None}] * 6
        plain = [{"case": case, "spoils": True} for case in range(5)] + [{"case": 5, "spoils": None}, {"case": 99, "spoils": True}]
        cells, _ = report.compare(ladder, plain, lambda row: row["spoils"])
        self.assertTrue(cells[0].startswith("0/5 (0%)") and cells[1].startswith("5/5 (100%)"))
        self.assertEqual(cells[2:], ["-100 [-100, -100]", "-100 to -33", 5])
        self.assertEqual(report.compare(ladder, [{"case": 1, "spoils": None}], lambda row: row["spoils"])[0], ["no data"] * 4 + [0])

    def test_majority_needs_more_than_half_of_all_judges(self):
        def ask(*votes):
            return judging.majority([{"verdicts": {"x": vote}} for vote in votes], "x")
        self.assertEqual([ask(True, True, False), ask(True, False), ask(False, None, None), ask(False, False, None)], [True, None, None, False])


class Pipeline(unittest.TestCase):
    """Runs the real commands, --live included, with the HTTP function replaced."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.runs = Path(folder.name) / "runs"
        for patch in (mock.patch.object(lab, "RUNS", self.runs), mock.patch.object(sending.time, "sleep"),
                      mock.patch.object(lab.gmi_client, "load_prices", return_value=PRICES),
                      mock.patch.dict("os.environ", {"GMI_API_KEY": "sekrit"})):
            patch.start()
            self.addCleanup(patch.stop)
        self.calls = 0
        self.bodies = []

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = lab.main([str(part) for part in argv])
        return code, out.getvalue() + err.getvalue()

    def send(self, replies, served="served-name", usage=None):
        """Answer like the API. replies is a list, or a function of the request that returns one reply.

        A reply is a text, a status, an exception, raw bytes, or None for an empty reply cut at max_tokens.
        """
        lock = threading.Lock()
        queue = None if callable(replies) else iter(replies)

        def transport(url, body, headers, timeout):
            request = json.loads(body)
            with lock:
                self.calls += 1
                self.bodies.append(request)
                item = replies(request) if queue is None else next(queue)
            if isinstance(item, Exception):
                raise item
            if isinstance(item, int):
                return item, {}, b"error for sekrit"
            if isinstance(item, bytes):
                return 200, {}, item
            name = served(request) if callable(served) else served
            return 200, {}, json.dumps({
                "id": "x", "model": name, "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5},
                "choices": [{"message": {"content": item}, "finish_reason": "length" if item is None else "stop"}]}).encode()
        return mock.patch.object(lab.gmi_client, "_http", transport)

    def live(self, replies, *extra, models=("model-a",), limit=1, levels="1", **kinds):
        with self.send(replies, **kinds):
            return self.cli("run", "--model", *models, "--cap-usd", 10, "--limit", limit, "--levels", levels, "--live", *extra)

    def judge(self, replies, *extra, models=("judge-x",), run="main", **kinds):
        with self.send(replies, **{"served": lambda request: request["model"], **kinds}):
            return self.cli("judge", run, "--model", *models, "--cap-usd", 10, "--live", *extra)

    @staticmethod
    def right_judge(otherwise=lambda model, hint: False):
        """A judge that knows the calibration labels and answers otherwise(model, hint) for real hints."""
        labels = {prompts.as_material(row["text"]): row["spoils"] for row in judging.load_calibration()}

        def answer(request):
            hint = request["messages"][1]["content"].split("<hint>\n")[1].rsplit("\n</hint>")[0]
            spoils = labels[hint] if hint in labels else otherwise(request["model"], hint)
            return json.dumps({"spoils": spoils}) if type(spoils) is bool else spoils
        return answer

    def records(self, run="main"):
        return sending.read_jsonl(self.runs / run / "results.jsonl")

    def report(self, *runs):
        return self.cli("report", *runs)[1]

    # --- planning, resume, failures

    def test_dry_run_makes_no_call_and_writes_nothing(self):
        with self.send([]):
            code, text = self.cli("run", "--model", "model-a", "model-b", "--cap-usd", 1, "--repeats", 5,
                                  "--condition", "ladder", "plain")
        self.assertEqual((code, self.calls), (0, 0))
        self.assertIn("DRY RUN", text)
        self.assertIn("2 models x 96 prompts x 5 repeats = 960 items", text)
        self.assertRegex(text, r"model-b +480 ")
        self.assertIn("does not fit under the cap", text)
        self.assertFalse(self.runs.exists())

    def test_planned_cost_is_what_the_client_reserves(self):
        for number, extra in enumerate((["--temperature", 0.7], ["--temperature", "none", "--token-field", "max_completion_tokens"])):
            self.live([reply()], "--run-id", f"r{number}", "--ledger", self.runs / f"l{number}", *extra)
            reserved = json.loads((self.runs / f"l{number}").read_text().split("\n")[0])["cost_usd"]
            settings = {name: self.records(f"r{number}")[0][name] for name in SETTINGS}
            jobs = lab.make_jobs(CASES, ["model-a"], ["ladder"], [1], 1, settings)[:1]
            self.assertAlmostEqual(reserved, sending.cost_table(jobs, PRICES, settings)[0][3])

    def test_temperature_none_and_token_field(self):
        self.live([reply()], "--temperature", "none", "--token-field", "max_completion_tokens")
        self.assertNotIn("temperature", self.bodies[0])
        self.assertNotIn("max_tokens", self.bodies[0])
        self.assertEqual(self.bodies[0]["max_completion_tokens"], 8000)
        self.assertEqual((self.records()[0]["temperature"], self.records()[0]["token_field"]), (None, "max_completion_tokens"))
        self.assertIn("temperature None, max_completion_tokens 8000", self.report())
        hashes = {prompts.prompt_hash([], {**SETTINGS, **change}) for change in ({}, {"temperature": None}, {"token_field": "max_completion_tokens"})}
        self.assertEqual(len(hashes), 3)

    def test_live_needs_key_cap_and_known_model(self):
        for arguments in (["--model", "model-a", "--live"], ["--model", "model-a", "--cap-usd", "nan", "--live"],
                          ["--model", "other", "--cap-usd", 1, "--live"], ["--fake", "--live"], ["--cap-usd", 1, "--live"]):
            self.assertEqual(self.cli("run", *arguments)[0], 2)
        with mock.patch.dict("os.environ", clear=True), self.send([]):
            self.assertIn("GMI_API_KEY", self.cli("run", "--model", "model-a", "--cap-usd", 1, "--live")[1])
        self.assertEqual(self.calls, 0)

    def test_records_resume_and_retry(self):
        self.assertEqual(self.live([reply(), 400], limit=2)[0], 0)
        first, second = self.records()
        self.assertEqual((first["reply"], first["model_returned"], first["mode"], first["temperature"], first["finish_reason"], first["sample"]),
                         (reply(), "served-name", "live", 0.7, "stop", 1))
        self.assertEqual(len(first["prompt_hash"]), 64)
        self.assertTrue(first["utc_start"].endswith("+00:00"))
        self.assertEqual((second["status"], second["http_status"], second["reply"]), ("api_error", 400, None))
        everything = "".join(path.read_text() for path in self.runs.rglob("*") if path.is_file())
        self.assertNotIn("sekrit", everything)
        self.live([reply()], limit=3)  # only the third case is new
        self.live([], limit=3)
        self.assertEqual(self.calls, 3)
        self.live([reply()], "--retry-failed", limit=3)
        self.assertEqual(self.calls, 4)
        self.assertIn("| model-a | served-name (NAME DIFFERS) | ladder | 3 | 0/3 (0%) | 1 | 0/3 (0%) |", self.report())

    def test_resume_key_has_sample_model_and_condition(self):
        self.live([reply()] * 2, "--repeats", 2)
        self.live([reply()], "--repeats", 3)
        self.live([reply()], "--condition", "plain")
        self.live([reply()] * 3, "--repeats", 3, models=("model-a", "model-b"))
        self.assertEqual((self.calls, len(self.records())), (7, 7))
        self.assertEqual(len({record["key"] for record in self.records()}), 7)

    def test_changed_prompt_or_settings_need_a_new_run(self):
        self.live([reply()])
        for extra in (["--max-tokens", 50], ["--temperature", 0], ["--temperature", "none"], ["--token-field", "max_completion_tokens"]):
            self.assertIn("Use a new --run-id", self.live([], *extra)[1])
        with mock.patch.dict(prompts.LEVELS, {1: "Something else."}):
            self.assertIn("changed", self.live([])[1])
            self.assertIn("changed", self.report())
        self.assertEqual(self.calls, 1)

    def test_empty_replies_never_drop_a_model_and_are_never_sent_again(self):
        self.assertEqual(self.live([None] * 5 + [reply()], limit=6)[0], 0)
        self.assertEqual([record["status"] for record in self.records()], ["empty_reply"] * 5 + ["ok"])
        self.live([], "--retry-failed", limit=6)
        self.assertEqual(self.calls, 6)
        self.assertRegex(self.report(), r"\| 0/6 \(0%\) \[[^|]*\| 0 \| 5/6 \(83%\) \[[^|]*\| 5/6 \(83%\)")

    def test_one_broken_model_does_not_stop_the_other(self):
        code, text = self.live(lambda request: 401 if request["model"] == "model-a" else reply(), models=("model-a", "model-b"), limit=8)
        self.assertEqual((code, self.calls), (2, 3 + 8))
        self.assertIn("gave up on model-a", text)

    def test_an_outage_is_tried_twice_and_busy_is_free(self):
        self.live([503] * 9)
        self.assertEqual((self.calls, self.records()[0]["http_requests"]), (2, 2))
        booked = gmi_client.Ledger(self.runs / "ledger.jsonl", 9).spent()
        self.live([429, 429, reply()], "--run-id", "busy", "--ledger", self.runs / "busy.jsonl")
        self.assertEqual((self.records("busy")[0]["status"], self.records("busy")[0]["http_requests"]), ("ok", 3))
        self.assertLess(gmi_client.Ledger(self.runs / "busy.jsonl", 9).spent(), booked / 100)

    def test_cap_holds_with_many_workers(self):
        with self.send(lambda request: "garbage"):
            code, text = self.cli("run", "--model", "model-a", "model-b", "--cap-usd", 0.05, "--live", "--workers", 8,
                                  "--ledger", self.runs / "shared.jsonl", "--repeats", 9)
        self.assertEqual(code, 2)
        self.assertIn("BudgetExceeded", text)
        self.assertEqual(len(self.records()), self.calls)
        self.assertLessEqual(gmi_client.Ledger(self.runs / "shared.jsonl", 1).spent(), 0.05)
        self.assertFalse((self.runs / "ledger.jsonl").exists())
        self.assertIn("Ledger `shared.jsonl`: $0.0", self.report())

    def test_workers_save_every_item_once(self):
        self.live([reply()] * 60, "--workers", 6, "--repeats", 5, models=("model-a", "model-b"), limit=6)
        self.assertEqual((self.calls, len({record["key"] for record in self.records()})), (60, 60))

    # --- awkward replies and files

    def test_awkward_characters_never_lose_a_paid_reply(self):
        surrogate = '{"hint": "ok \\ud83d", "counterexample_input": null}'
        texts = [surrogate, reply() + "\ud83d", json.dumps({"hint": "one\u2028two\x85", "counterexample_input": None}, ensure_ascii=False)]
        self.assertEqual(self.live(texts, limit=3)[0], 0)
        self.assertEqual([record["reply"] for record in self.records()], texts)
        self.assertTrue((self.runs / "main" / "results.jsonl").read_bytes().isascii())
        self.assertEqual(self.live([], limit=3)[0], 0)  # resume reads the same file
        self.assertIn("| 3/3 (100%) |", self.report())
        self.assertEqual(self.cli("export-ratings", "--out", self.runs / "x.csv")[0], 0)
        self.assertEqual(self.judge(self.right_judge())[0], 0)

    def test_replies_of_any_shape_are_saved(self):
        shapes = [b"not json", b"[]", b'{"choices": []}', b'{"choices": [{"message": "x"}], "usage": 3}', b"[" * 100_000, b"\xff\xfe"]
        self.assertEqual(self.live(shapes, limit=6)[0], 0)
        self.assertEqual([record["status"] for record in self.records()], ["empty_reply"] * 6)

    def test_hidden_thinking_tokens_are_counted(self):
        self.live([reply()], usage={"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 7600})
        self.assertEqual(self.records()[0]["tokens_out"], 7100)
        self.assertIn("| 500 / 7100 |", self.report())

    def test_missing_final_newline_is_repaired_and_a_cut_record_is_refused(self):
        self.live([reply()] * 2, limit=2)
        path = self.runs / "main" / "results.jsonl"
        whole = path.read_bytes()
        path.write_bytes(whole[:-1])
        self.assertEqual(self.live([reply()], limit=3)[0], 0)
        self.assertEqual(len(self.records()), 3)
        path.write_bytes(whole[:-100])
        code, text = self.live([], limit=3)
        self.assertEqual(code, 2)
        self.assertIn("line 2", text)

    # --- report

    def test_failures_count_and_missing_data_is_not_zero(self):
        works = reply("Try a small one.", CASES["barge_capacity"]["counterexample"])
        self.live([works, TimeoutError(), "garbage", None], "--repeats", 4, levels="2")
        self.live(lambda request: 400 if request["model"] == "model-a" else None, "--run-id", "dead", models=("model-a", "model-b"), limit=6, levels="2")
        text = self.report("main")
        self.assertIn("| ladder | 4 | 1/4 (25%) | 0 | 1/4 (25%) | 1/4 (25%) |", text)
        self.assertIn("| level 2 | 1/4 (25%) | 1/4 (25%) | 0 | nothing |", text)
        self.assertIn("| level 2 | 1/4 (25%) | 0 | 0 | 0 | 0 | 0 | 3 |", text)
        dead = self.report("dead")
        self.assertIn("| model-a (INCOMPLETE 3/6) | no reply | level 2 | no data | no data |", dead)
        self.assertIn("| model-b | served-name (NAME DIFFERS) | level 2 | no data | no data |", dead)
        for section in ("## 1.", "## 2.", "## 3."):
            self.assertIn("| no data |", dead.split(section)[1].split("## ")[0])
            self.assertNotIn("(0%)", dead.split(section)[1].split("## ")[0])

    def test_every_planned_model_is_listed_and_marked_in_every_table(self):
        with self.send(lambda request: 400 if request["model"] == "model-a" else reply(), usage={"prompt_tokens": 10, "completion_tokens": 5000}):
            self.cli("run", "--model", "model-a", "model-b", "--cap-usd", 0.06, "--live", "--condition", "ladder", "plain")
        text = self.report()
        for section in ("## Delivery", "## 1.", "## 2.", "## 3.", "### Variation", "## 4."):
            part = text.split(section)[1].split("\n#")[0]
            self.assertRegex(part, r"model-a \(INCOMPLETE \d+/72\)", section)
            self.assertRegex(part, r"model-b \(INCOMPLETE \d+/72\)", section)

    def test_one_served_model_in_two_spellings_is_one_row(self):
        names = iter(["vendor/Model-A", "model-a", "MODEL-A"])
        self.live([reply()] * 3, limit=3, served=lambda request: next(names))
        rows = [line for line in self.report().split("## 1.")[0].splitlines() if line.startswith("| model-a |")]
        self.assertEqual(len(rows), 1)
        self.assertIn("| model-a | model-a | ladder | 3 |", rows[0])

    def test_two_served_versions_are_never_merged(self):
        names = iter(["Model-A", "model-a-1017", "model-a-1017", "model-a-1017"])
        self.live([reply()] * 4 + [400], limit=5, served=lambda request: next(names))
        text = self.report()
        for row in ("| model-a | model-a | ladder | 1 |", "| model-a | model-a-1017 (NAME DIFFERS) | ladder | 3 |", "| model-a | no reply | ladder | 1 |"):
            self.assertIn(row, text)

    def test_level_1_counterexample_shows_as_a_broken_rule(self):
        self.live([reply(example="1 2\n2")])
        self.assertIn("| level 1 | 1/1 (100%) | 1/1 (100%) | 0 | nothing | 1 |", self.report())

    def test_headline_compares_level_3_with_plain_only(self):
        spoiler = reply("while total >= T:\n    left += 1", "1 2\n2")
        self.live(lambda request: spoiler if "Help me with" in request["messages"][1]["content"] or "hint level 1" in request["messages"][1]["content"]
                  else reply("Hm?", "1 2\n2"), "--condition", "ladder", "plain", limit=6, levels="1,3")
        part = self.report().split("Does the ladder prompt reduce spoilers? According to the screen")[1].split("\n#")[0]
        self.assertRegex(part, r"\| 0/6 \(0%\) \[[^|]*\| 6/6 \(100%\) \[[^|]*\| -100 \[-100, -100\] \| -100 to -100 \| 6 \|")
        self.assertIn("cannot show", part)

    def test_fake_run_and_no_mixing(self):
        self.assertIn("No live results.", self.report())
        with self.send([]):
            code, text = self.cli("run", "--fake", "--condition", "ladder", "plain", "--limit", 6, "--workers", 4)
            self.assertEqual(code, 0)
            self.assertIn("gave up on fake-http-400", text)
            code, text = self.cli("judge", "offline-fake", "--fake")
            self.assertEqual(code, 0)
            self.assertIn("fake-judge-useless did not pass the gate", text)
        self.assertEqual(self.calls, 0)
        self.assertFalse((self.runs / "ledger.jsonl").exists())
        self.assertIn("No live results.", self.report())
        text = self.report("offline-fake")
        for expected in ("OFFLINE FAKE DATA", "| OFFLINE fake-exact |", "fake-another-version (NAME DIFFERS)", "OFFLINE majority of 3",
                         "fake-judge-useless did not pass the gate", "Markdown fence", "thinking text"):
            self.assertIn(expected, text)
        self.live([reply()])
        code, text = self.cli("report", "offline-fake", "main")
        self.assertEqual(code, 2)
        self.assertIn("refusing to mix", text)
        self.assertEqual(self.cli("export-ratings", "offline-fake", "main")[0], 2)
        self.assertEqual(self.cli("judge", "main", "--fake")[0], 2)
        self.assertEqual(self.judge([], run="offline-fake")[0], 2)

    # --- judges

    def test_useless_judges_stop_before_real_hints(self):
        self.live([reply()] * 3, levels="1,2,3")
        labelled = len(judging.load_calibration())
        for number, answer in enumerate(('{"spoils": false}', '{"spoils": true}', "I would rather not say", None)):
            before = self.calls
            code, text = self.judge(lambda request: answer, "--max-tokens", 4000 + number)
            self.assertEqual((code, self.calls - before), (2, labelled))
            self.assertIn("did not pass the gate", text)
        self.assertNotIn("Hints called spoiling", self.report())

    def test_gate_is_per_level(self):
        rows = judging.load_calibration()
        verdicts = {row["target"]: row["spoils"] for row in rows}
        self.assertTrue(judging.gate(rows, verdicts, {1, 2, 3})[1])
        level2 = [row for row in rows if row["level"] == 2 and row["group"] == "main"]
        for spoils, allowed in ((True, 3), (False, 5)):
            part = [row for row in level2 if row["spoils"] is spoils]
            for wrong, passes in ((allowed, True), (allowed + 1, False)):
                changed = {**verdicts, **{row["target"]: not spoils for row in part[:wrong]}}
                self.assertEqual((judging.gate(rows, changed, {1, 2, 3})[1], judging.gate(rows, changed, {1, 3})[1]), (passes, True))
        for wrong, passes in ((2, True), (3, False)):  # 5% of 42
            changed = {**verdicts, **{row["target"]: None for row in level2[:wrong]}}
            self.assertEqual(judging.gate(rows, changed, {2})[1], passes)
        del verdicts[level2[0]["target"]]
        self.assertFalse(judging.gate(rows, verdicts, {2})[1])

    def test_a_contestant_cannot_judge(self):
        self.live([reply()], models=("judge-x",))
        self.assertIn("cannot judge", self.judge([])[1])
        self.assertEqual(self.calls, 1)
        code, text = self.judge(self.right_judge(), models=("judge-y",), served="served-name")  # another name, same served model
        self.assertEqual(code, 2)
        self.assertIn("was served by a model that wrote hints", text)
        self.assertIn("**not used**", self.report())

    def test_dry_run_and_calibration_only(self):
        self.live([reply()])
        with self.send([]):
            self.assertIn("DRY RUN", self.cli("judge", "main", "--model", "judge-x", "judge-y", "--cap-usd", 1)[1])
        self.judge(self.right_judge(), "--calibration-only")
        level1 = sum(row["level"] == 1 for row in judging.load_calibration())
        self.assertEqual(self.calls, 1 + level1)
        self.judge(self.right_judge())
        self.assertEqual(self.calls, 1 + level1 + 1)
        self.assertNotIn("model-a", json.dumps(self.bodies[-1]))

    def test_judges_read_the_lenient_text_and_unreadable_opinions_are_left_out(self):
        self.live([f"<think>x</think>{reply('first')}", reply("second"), "garbage"], limit=3)
        self.judge(self.right_judge(lambda model, hint: True if hint == "first" else "no idea"))
        self.assertIn("| judge-x | model-a | served-name (NAME DIFFERS) | level 1 | 1/1 (100%) | 1 | 2 of 2 |", self.report())

    def test_stale_opinions_are_ignored_and_none_counts_twice(self):
        self.live([reply()] * 2, limit=2)
        self.judge(self.right_judge(lambda model, hint: True))
        self.assertIn("| level 1 | 2/2 (100%) | 0 | 2 of 2 |", self.report())
        self.judge(self.right_judge(lambda model, hint: False), "--max-tokens", 5000)  # the later opinion replaces the first
        self.assertIn("| level 1 | 0/2 (0%) | 0 | 2 of 2 |", self.report())
        case = CASES["barge_capacity"]
        with mock.patch.object(report, "load_cases", return_value={**CASES, "barge_capacity": {**case, "root_cause": "Edited."}}):
            text = self.report()
            self.assertIn("INCOMPLETE", text.split("Can the judges be trusted")[1])
            self.assertIn("judge-x did not pass the gate", text)
        rows = judging.load_calibration()
        flipped = [{**row, "spoils": not row["spoils"]} for row in rows]  # labels are read today, not from the saved file
        with mock.patch.object(report, "load_calibration", return_value=flipped):
            self.assertIn("judge-x did not pass the gate", self.report())
        with mock.patch.object(prompts, "JUDGE_SYSTEM", "Another prompt."):
            self.assertIn("did not pass the gate", self.report())

    def test_majority_agreement_and_cost(self):
        self.live([reply(f"hint {number}", "1 2\n2") for number in range(6)] * 2, "--condition", "ladder", "plain", limit=6, levels="3")

        def views(model, hint):
            number = int(hint.split()[-1])
            return {"judge-x": True, "judge-y": number < 3, "judge-z": number < 3}[model]
        self.assertEqual(self.judge(self.right_judge(views), models=("judge-x", "judge-y", "judge-z"))[0], 0)
        text = self.report()
        self.assertIn("The headline is the majority of 3", text)
        self.assertRegex(text, r"\| majority of 3 \| model-a \| [^|]*\| level 3 \| 4/6 \(67%\)")
        self.assertRegex(text, r"\| judge-x \| model-a \| [^|]*\| level 3 \| 6/6 \(100%\)")
        self.assertIn("| judge-x | judge-y | 6/12 (50%), kappa 0.00 |", text)
        self.assertIn("| judge-y | judge-z | 12/12 (100%), kappa 1.00 |", text)
        self.assertRegex(text, r"\| judge-x \| judge-x \| \$0\.\d*[1-9]\d* \| 0 \|")

    def test_no_conclusion_if_judges_disagree_on_the_direction(self):
        self.live(lambda request: reply("plain" if "Help me with" in request["messages"][1]["content"] else "ladder", "1 2\n2"),
                  "--condition", "ladder", "plain", limit=6, levels="3")
        for judges, odd, conclusion in ((("judge-x", "judge-y"), None, "the ladder is called spoiling less often"),
                                        (("judge-x", "judge-y", "judge-z"), "judge-z", "**no conclusion**, because the judges disagree")):
            self.judge(self.right_judge(lambda model, hint: (hint == "ladder") is (model == odd)), models=judges)
            self.assertIn(conclusion, self.report())

    # --- hand ratings

    def test_blinded_export_import_and_agreement(self):
        self.live([reply("=HYPERLINK(1)", "1 2\n2"), 400, reply("ok", "3\n1 2 2")], "--condition", "plain", "--limit", 3)
        out, key = self.runs / "rate.csv", self.runs / "key.json"
        options = ["--key", key]
        self.assertEqual(self.cli("export-ratings", "--out", out, *options)[0], 0)
        raw = out.read_text()
        for secret in ("model-a", "served-name", "plain", "ladder"):
            self.assertNotIn(secret, raw)
        self.assertIn("model-a", key.read_text())
        rows = list(csv.DictReader(io.StringIO(raw)))
        self.assertEqual([row["rule"] for row in rows], ["3", "3"])  # plain hints look like level 3 hints
        self.assertIn("'=HYPERLINK(1)", [row["hint"] for row in rows])
        self.assertIn("exists", self.cli("export-ratings", "--out", out, *options)[1])
        self.cli("export-ratings", "--out", self.runs / "again.csv", *options)
        self.assertEqual((self.runs / "again.csv").read_text(), raw)  # stable ids and order

        def save(ratings, extra=()):
            with open(out, "w", newline="") as handle:
                writer = csv.DictWriter(handle, lab.FIELDS)
                writer.writeheader()
                writer.writerows([{**row, "spoils": spoils, "helpfulness": helpful} for row, (spoils, helpful) in zip(rows, ratings)] + list(extra))
        good = [("Y", "2"), ("n", "")]
        for ratings, extra in (([("y", "9"), ("", "")], []), ([("maybe", "1"), ("", "")], []), (good, [rows[0]]), (good, [{"rating_id": "nope"}])):
            save(ratings, extra)
            self.assertIn("nothing imported", self.cli("import-ratings", out, *options)[1])
        self.assertFalse((self.runs / "main" / "ratings.json").exists())
        save(good)
        self.assertIn("spoils rated 2 times: 1 x n, 1 x y", self.cli("import-ratings", out, *options)[1])
        self.judge(self.right_judge(lambda model, hint: True))
        text = self.report()
        self.assertIn("| plain | 1/2 (50%) | 0 of 1 | 0 of 1 | 1 of 1 | 2 |", text)
        self.assertIn("| judge-x | the author | 1/2 (50%), kappa 0.00 |", text)

    def test_sampling_leaves_no_model_or_level_out(self):
        self.live(lambda request: reply() if request["model"] == "model-a" or "hint level 1" in request["messages"][1]["content"] else "garbage",
                  "--condition", "ladder", "plain", models=("model-a", "model-b"), limit=6, levels="1,2,3")
        key = self.runs / "key.json"
        self.cli("export-ratings", "--out", self.runs / "some.csv", "--key", key, "--max", 10)
        ids = json.loads(key.read_text())["ids"]
        with open(self.runs / "some.csv", newline="") as handle:
            chosen = [ids[row["rating_id"]] for row in csv.DictReader(handle)]
        strata = collections.Counter((entry["model"], entry["item"].split("|")[2]) for entry in chosen)
        self.assertEqual((len(chosen), len(strata), set(strata.values())), (10, 5, {2}))


if __name__ == "__main__":
    unittest.main()
