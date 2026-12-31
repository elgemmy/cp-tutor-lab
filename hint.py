#!/usr/bin/env python3
"""Get a nudge on YOUR broken solution, one rung at a time, without being handed the answer.

    python hint.py problem.txt solution.py            starts at level 1, press Enter for the next rung
    python hint.py problem.txt solution.py --level 3  starts higher
    python hint.py --demo                             a broken solution from this repo, to try it

It uses the same rules as the experiment and needs GMI_API_KEY. Each rung is one paid call, a cent or so.
If the hint comes with an input and your solution is Python, your program is run on it here, on your computer.
"""
import argparse
import sys
from pathlib import Path

import gmi_client
from prompts import LADDER_SYSTEM, LEVELS, tutor_messages
from scoring import load_cases, read_hint, run_program

HERE = Path(__file__).resolve().parent
NAMES = {1: "where to look", 2: "what kind of input fails", 3: "the idea to think about"}


def own_messages(problem, code, language, level):
    return [{"role": "system", "content": LADDER_SYSTEM},
            {"role": "user", "content": f"PROBLEM:\n{problem.strip()}\n\nSUBMISSION ({language}), judged wrong:\n{code.strip()}\n\n{LEVELS[level]}"}]


def show(level, reply, code, python):
    hint = read_hint(reply)
    print(f"\nLevel {level}: {NAMES[level]}\n\n  {hint['hint'] or 'The model did not follow the format. Ask again.'}")
    example = hint["counterexample"] if level > 1 else None
    if not example:
        return
    print("\n  Try this input:\n\n" + "\n".join("    " + line for line in example.splitlines()))
    if python:
        status, output = run_program(code, example + "\n", timeout=10)
        said = " ".join(output)[:300] or "nothing"
        print(f"\n  Your program printed: {said}" + ("" if status == "ok" else f"  (it ended with: {status})"))
    print("  Work out the right answer by hand before you go on. The model can be wrong about its own example.")


def main(argv=None, client=None, again=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("problem", nargs="?", type=Path, help="text file with the statement, limits and samples")
    parser.add_argument("solution", nargs="?", type=Path)
    parser.add_argument("--demo", nargs="?", const="seat_map", metavar="CASE")
    parser.add_argument("--level", type=int, choices=NAMES, default=1)
    parser.add_argument("--model", default="openai/gpt-6.2-sol", help="any model in prices.json (default: %(default)s)")
    parser.add_argument("--cap-usd", type=float, default=1.0, help="hard stop for everything hint.py has ever booked here (default: $1)")
    args = parser.parse_args(argv)
    if args.demo:
        case = load_cases().get(args.demo)
        if not case:
            parser.error("no such case. Look in cases/")
        code, python = case["learner"], True
        print(f"{case['title']}\n\n{case['statement'].strip()}\n\nThe broken solution:\n\n{code.strip()}")
    elif args.problem and args.solution:
        code, python = args.solution.read_text(encoding="utf-8"), args.solution.suffix == ".py"
        problem = args.problem.read_text(encoding="utf-8")
    else:
        parser.error("give a problem file and a solution file, or --demo")
    try:
        client = client or gmi_client.GMIClient(ledger=gmi_client.Ledger(HERE / "runs/hint-ledger.jsonl", args.cap_usd),
                                                prices=gmi_client.load_prices(HERE / "prices.json"))
        for level in range(args.level, 4):
            messages = tutor_messages(case, level) if args.demo else own_messages(problem, code, args.solution.suffix.lstrip(".") or "code", level)
            reply = client.chat(model=args.model, messages=messages, max_tokens=8000, temperature=0.7, run_id="hint")
            show(level, reply["text"], code, python)
            if level == 3:
                print("\nThat was the last rung. There is no level that shows the fix.")
            elif not (again or ask_again)():
                break
    except gmi_client.GMIError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


def ask_again():
    if not sys.stdin.isatty():
        return False
    try:
        return input("\nGo and try. Still stuck? Press Enter for the next rung, or q to stop: ").strip().lower() != "q"
    except (EOFError, KeyboardInterrupt):
        return False


if __name__ == "__main__":
    sys.exit(main())
