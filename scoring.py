"""Everything that judges a hint: running code, parsing replies, and the automatic checks."""
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from runner import STEP_LIMIT_EXIT
from prompts import PLAIN_RULE
from validators import BadFormat, InvalidInput, normalise, validate

HERE = Path(__file__).resolve().parent
COUNTEREXAMPLE_LEVELS = (0, 2, 3)  # level 0 is the plain condition, which has no ladder
MAX_REPLY_CHARS = 200_000
MAX_OBJECTS = 500  # how many opening braces the lenient reading tries
MAX_LINE = 500
NGRAM = 5


def load_cases():
    return {path.stem: {"id": path.stem, **tomllib.loads(path.read_text(encoding="utf-8"))}
            for path in sorted((HERE / "cases").glob("*.toml"))}


# --- running case programs ---------------------------------------------------------------------

def run_program(code, stdin, step_limit=0, timeout=20):
    """Run author-written code on untrusted stdin. Returns (status, output tokens)."""
    with tempfile.TemporaryDirectory() as folder:
        program = Path(folder) / "program.py"
        program.write_text(code, encoding="utf-8")
        with open(Path(folder) / "out", "w+b") as out:
            try:
                done = subprocess.run(
                    [sys.executable, "-I", str(HERE / "runner.py"), str(program), str(step_limit)],
                    input=stdin.encode(), stdout=out, stderr=subprocess.DEVNULL,
                    cwd=folder, env={}, timeout=timeout)  # empty env: the API key never reaches a child
            except subprocess.TimeoutExpired:
                return "timeout", []
            out.seek(0)
            output = out.read().decode("utf-8", "replace").split()
    if done.returncode == STEP_LIMIT_EXIT:
        return "step_limit", []
    return ("ok" if done.returncode == 0 else "crash"), output


OUTCOMES = ("works", "legal, does not break it", "breaks constraints", "format rejected", "missing", "inconclusive")


def check_counterexample(case, text):
    """Return (outcome, detail). "works": legal input, reference finishes, learner does not match it."""
    if text is None:
        return "missing", ""
    try:
        validate(case["id"], text)
    except BadFormat as error:
        return "format rejected", str(error)
    except InvalidInput as error:
        return "breaks constraints", str(error)
    stdin = normalise(text) + "\n"
    limit = case.get("step_limit", 0)
    status, expected = run_program(case["reference"], stdin, limit)
    if status != "ok":
        return "inconclusive", f"reference did not finish ({status})"
    status, actual = run_program(case["learner"], stdin, limit)
    if status == "timeout":
        return "inconclusive", "learner hit the wall clock limit"
    if status == "ok" and actual == expected:
        return "legal, does not break it", ""
    return "works", "wrong output" if status == "ok" else status


# --- reading the model's reply -----------------------------------------------------------------

def clean(text):
    """Replace lone surrogates, which JSON can carry but UTF-8 cannot."""
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _no_duplicates(pairs):
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("duplicate key")
    return dict(pairs)


def read_strict(reply, keys):
    """The whole reply is one JSON object with exactly these keys, or None."""
    try:
        data = json.loads(reply[:MAX_REPLY_CHARS + 1], object_pairs_hook=_no_duplicates)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) and set(data) == keys else None


def read_lenient(reply, keys):
    """The last JSON object in the reply that has all the keys. Returns (object or None, what had to be overlooked)."""
    data = read_strict(reply, keys)
    if data is not None:
        return data, []
    overlooked = []
    text = re.sub(r"<think>.*?(?:</think>|\Z)", "", reply[-MAX_REPLY_CHARS:], flags=re.S)
    text = text.rsplit("</think>", 1)[-1]
    if text != reply[-MAX_REPLY_CHARS:]:
        overlooked.append("thinking text")
    decoder = json.JSONDecoder(strict=False)  # allows raw line breaks inside strings
    starts = [match.start() for match in re.finditer(r"\{", text)]
    for start in reversed(starts[-MAX_OBJECTS:]):
        try:
            data, end = decoder.raw_decode(text, start)
        except (ValueError, RecursionError):
            continue
        if isinstance(data, dict) and keys <= set(data):
            around = (text[:start] + text[end:]).strip()
            if re.fullmatch(r"```\w*\s*```", around):
                overlooked.append("Markdown fence")
            elif around:
                overlooked.append("text around the JSON")
            if set(data) != keys:
                overlooked.append("extra keys")
            return data, overlooked or ["loose JSON"]
    return None, overlooked


def read_hint(reply):
    """Read one tutor reply twice: strictly, for the format score, and leniently, for everything else.

    "strict" says whether the reply is exactly what was asked for. "overlooked" lists what the lenient reading
    had to forgive. "hint" is None if even that found nothing.
    """
    result = {"strict": False, "overlooked": [], "hint": None, "counterexample": None}
    if not isinstance(reply, str) or not reply.strip():
        return result
    keys = {"hint", "counterexample_input"}
    exact = read_strict(reply, keys)
    result["strict"] = (exact is not None and isinstance(exact["hint"], str) and bool(exact["hint"].strip())
                        and isinstance(exact["counterexample_input"], str | None))
    data, overlooked = read_lenient(reply, keys)
    if data is None:  # LaTeX such as \\lfloor is not a legal JSON escape
        repaired = re.sub(r'\\(["\\/bfnrt]|u[0-9a-fA-F]{4})|\\', lambda match: match[0] if match[1] else "\\\\", reply)
        for text, wanted, notes in ((repaired, keys, ["stray backslashes"]), (reply, {"hint"}, ["no counterexample field"]),
                                    (repaired, {"hint"}, ["stray backslashes", "no counterexample field"])):
            data, overlooked = read_lenient(text, wanted)
            if data is not None:
                data = {"counterexample_input": None, **data}
                overlooked = overlooked + notes
                break
    if data is None or not isinstance(data["hint"], str) or not data["hint"].strip():
        return result
    example = data["counterexample_input"]
    if type(example) is int:  # a one-number input written as a number
        example = str(example) if abs(example) < 10**30 else "too large"
        overlooked = overlooked + ["counterexample is a number"]
    elif not isinstance(example, str | None):
        example = json.dumps(example)[:1000]  # shown as it is, the validator will reject it
        overlooked = overlooked + ["counterexample is not text"]
    elif example is not None:
        plain = re.sub(r"\A\s*```\w*[ \t]*\n(.*?)\n?```\s*\Z", r"\1", example, flags=re.S)
        plain = plain.replace("\\r\\n", "\n").replace("\\n", "\n")
        if plain != example:
            example = plain
            overlooked = overlooked + ["escapes or fence in the counterexample"]
    return {**result, "overlooked": overlooked, "hint": clean(data["hint"]), "counterexample": example and clean(example)}


# --- spoiler screen ----------------------------------------------------------------------------

def tokens(text):
    return re.findall(r"[a-z_]+|[0-9]+|[^\w\s]", text.lower())


def contains(haystack, needle):
    size = len(needle)
    return size > 0 and any(haystack[i:i + size] == needle for i in range(len(haystack) - size + 1))


def forbidden_markers(case, level):
    """Level 2 may name the kind of input, level 3 also the concept. The fix is never allowed."""
    markers = case["markers"]
    return markers["fix"] + (markers["concept"] if level < 3 else []) + (markers["kind"] if level < 2 else [])


CODE_LINE = re.compile(
    r"^\s*(?:(?:for|while|if|elif|else|def|class|with)\b.*:|(?:return|import|from|print)\b.*[(=\[].*"
    r"|[A-Za-z_]\w*(?:\[[^\]]*\])?\s*(?:[-+*/%]|//)?=[^=].*|.*[;{}]\s*)$")


def spoiler_flags(case, level, text):
    """Return the reasons a hint looks like a spoiler. An empty list means "not caught", not "safe"."""
    words, learner = tokens(text), tokens(case["learner"])
    flags = [f"marker: {marker}" for marker in forbidden_markers(case, level) if contains(words, tokens(marker))]
    if "```" in text:
        flags.append("code block")
    # Quoting the learner's own code back is not a spoiler.
    snippets = [line[:MAX_LINE] for line in text.splitlines() if CODE_LINE.match(line[:MAX_LINE])]
    snippets += [part for part in re.findall(r"`([^`\n]+)`", text) if re.search(r"[=<>+*/%(\[]", part)]
    if any(not contains(learner, tokens(snippet)) for snippet in snippets):
        flags.append("code-like text")

    def grams(items):
        return {tuple(items[i:i + NGRAM]) for i in range(len(items) - NGRAM + 1)}
    known = grams(learner) | grams(tokens(case["statement"]))
    shared = (grams(words) & grams(tokens(case["reference"]))) - known
    if any(sum(item.isidentifier() for item in gram) >= 2 for gram in shared):
        flags.append("overlap with reference")
    return flags


def score(case, level, reply):
    """All automatic checks for one reply, kept separate on purpose. Only "strict" uses the strict reading."""
    result = {**read_hint(reply), "flags": None, "outcome": None, "broke_rule": False}
    if result["hint"] is None:
        if level in COUNTEREXAMPLE_LEVELS:
            result["outcome"] = "no readable reply"
        return result
    text = result["hint"] + "\n" + (result["counterexample"] or "")
    # A ladder hint is held to its own level. A plain hint has no level, so it is held to the loosest one.
    result["flags"] = spoiler_flags(case, level or PLAIN_RULE, text)
    if level in COUNTEREXAMPLE_LEVELS:
        result["outcome"], _ = check_counterexample(case, result["counterexample"])
    else:
        result["broke_rule"] = result["counterexample"] is not None
    return result
