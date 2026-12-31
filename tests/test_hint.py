import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import hint


class Fake:
    def __init__(self):
        self.asked = []

    def chat(self, **request):
        self.asked.append(request["messages"][1]["content"])
        example = None if "hint level 1" in self.asked[-1] else "2\n3 4"
        return {"text": json.dumps({"hint": "Look at the loop.", "counterexample_input": example})}


class HintTest(unittest.TestCase):
    def go(self, *args, again=lambda: True):
        client, out = Fake(), io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(hint.main(list(args), client, again), 0)
        return client, out.getvalue()

    def test_climbs_three_rungs_and_runs_own_program(self):
        with tempfile.TemporaryDirectory() as folder:
            problem, code = Path(folder, "p.txt"), Path(folder, "s.py")
            problem.write_text("Add the numbers.")
            code.write_text("input(); print(sum(map(int, input().split())) + 1)")
            client, out = self.go(str(problem), str(code))
        self.assertEqual(len(client.asked), 3)
        self.assertIn("Add the numbers.", client.asked[0])
        self.assertEqual(out.count("Your program printed: 8"), 2)
        self.assertIn("last rung", out)

    def test_stops_when_told(self):
        client, _ = self.go("--demo", again=lambda: False)
        self.assertEqual(len(client.asked), 1)


if __name__ == "__main__":
    unittest.main()
