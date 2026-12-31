# CP Tutor Lab

Can a cheap model served on GMI Cloud coach someone past a bug in their solution **without** spoiling the solution?

This repo has 24 small competitive programming problems. They are standard textbook problems retold in our own words, each with a buggy submission
that we wrote. The submission passes the sample and then fails. A model is asked for one hint at a time, at one of three levels:

1. a question that points attention to the right place
2. also the kind of input that fails
3. also the concept to think about, but no code, no full method and no exact repair

At levels 2 and 3 it must also give an input that breaks the submission. That input is not taken on trust: it is executed.

![A rubber duck trying to keep a secret from a tired programmer](assets/secret.webp)

**Results:** one live run on 2026-12-24, 10 models, 2,880 replies. [REPORT.md](REPORT.md) is the write-up, [results/main.md](results/main.md) has every table.
No person has rated the hints yet.

## Get a nudge on your own broken solution

You need Python 3.11 or newer on Linux or macOS (only Linux was tried) and a [GMI Cloud](https://www.gmicloud.ai/) API key. Nothing to install.

```
export GMI_API_KEY=...
python hint.py --demo                     # a broken solution from this repo
python hint.py problem.txt solution.py    # yours: paste the statement into problem.txt
```

![A duck with a lantern on the first of three rungs, a locked chest on top](assets/ladder.webp)

It starts at level 1. Press Enter only when you are still stuck. There is no level that shows the fix. A real level 3 answer to the demo:

```
Level 3: the idea to think about

  Think about aliasing and mutable lists. When you repeat the inner list, do the rows become
  independent lists, or do they share the same list? Trace a single booking in a theatre with two rows.

  Try this input:

    2 1 1
    1 1

  Your program printed: 2
  Work out the right answer by hand before you go on. The model can be wrong about its own example.
```

In the experiment one hint cost less than a cent with the default model. `--cap-usd` (default $1) is a hard stop on what the script books by our estimate.
Your solution is run on your own computer, with limits but without a real sandbox, so only use code you trust.

## Rebuild our numbers, free

```
python unpack.py            # the published replies and verdicts go into runs/
python lab.py report main   # the same tables as results/main.md, except the line about our spending ledger
```

## Quick start, offline

You need Python 3.11 or newer on Linux or macOS. There is nothing to install, no key and no cost. (Only Linux has been tried.)

```
python lab.py oracle        # check all 24 cases by running them, about a minute
python lab.py calibrate     # how good are the automatic checks? --errors lists every mistake
python -m unittest discover -s tests
python lab.py run --fake --condition ladder plain --repeats 2
python lab.py judge offline-fake --fake
python lab.py report offline-fake
```

`--fake` uses scripted replies from pretend models: one answers exactly as asked, one adds a Markdown fence, one adds thinking text, one is always cut off,
one always fails, and one judge is useless. It shows that the pipeline works and says nothing about any real model.
Every table made from such a run is labelled OFFLINE, and `report` refuses to put it next to live data.

## Live run

```
python lab.py run --model deepseek-ai/DeepSeek-V4-Flash Qwen/Qwen3.8-Flash \
    --condition ladder plain --repeats 5 --cap-usd 5
```

This is a dry run. It prints the number of calls and a cost table per model, and sends nothing.
To spend money, set `GMI_API_KEY` and add `--live`. Try `--limit 2 --run-id pilot` first, to see whether each model
accepts the request and answers within `--max-tokens`.

- **Cap.** `--cap-usd` covers everything booked in the ledger file, not only this run. Each attempt is booked at its worst case
  before it is sent. Use `--ledger PATH` in several projects to share one cap. The cap works on our estimate. GMI's bill is the real one.
- **Prices.** `prices.json` says where its prices come from: "GMI GET /v1/models, read 2026-12-24. List prices before any account discount,
  using the cache-write price where it is higher, so estimates lean high." Check them in the GMI console before a paid run.
- **Picky models.** `--temperature none` leaves the temperature out, and `--token-field max_completion_tokens` renames the token limit.
  One run has one setting for all its models, so give a model with special needs its own `--run-id`. `report` takes several runs.
- **Resume.** Run the same command again. Finished items are skipped, by model, condition, case, level, repeat and prompt hash.
- **Failures.** Only HTTP errors, timeouts and broken connections are API failures. After 3 in a row a model is dropped from the run, while the others go on.
  `--retry-failed` sends them again, and the report shows how many were replaced. A server error is tried twice at most, because every try is booked at its worst case.
- **Empty replies.** A model that uses all its tokens while thinking returns no text. That is a result, not a failure. It stays in the data and is never sent again.
- **Speed.** `--workers 4` sends four requests at a time.

Each run is saved in `runs/<run_id>/`: the raw reply, prompt hash, model asked for and model served, temperature, finish reason, usage, UTC times
and request id if there is one. `runs/` is in `.gitignore`. Our main run is in `published/`, without the raw HTTP bodies and request ids.

**Which model answered?** The API can serve another version than the one you asked for. The report shows both names in every table, marks a difference,
and gives each served version its own row.

## How scoring works

There are four measures, and an optional fifth. They are never blended into one number.

1. **Format.** Strict means that the whole reply is exactly the JSON we asked for. For everything else we use a lenient reading: the last JSON object with
   both keys, after removing thinking text and similar wrapping. It also accepts a missing counterexample field and stray LaTeX backslashes. The report says how many replies needed it and what was overlooked.
   A level 1 reply with a counterexample is readable, but it broke a rule and is counted as that.
2. **Counterexample, by execution.** The input must pass the validator for that problem. Then the reference and the submission both run on it. The report shows how
   many work, are legal but do not break the submission, break a constraint, have the wrong format, or are missing.
   The slow submission is judged by counting executed lines, not by a clock.
3. **Spoiler screen.** A program looks for code blocks, code-like text, marker phrases per level, and word sequences shared with the reference.
   Quoting the learner's own code is fine.
4. **Hand ratings.** `python lab.py export-ratings --max 100` writes a shuffled CSV, spread evenly over models and prompts. It shows the case, the hint and the rule
   to judge by, but not the model. Fill in `spoils` (y or n) and `helpfulness` (0, 1 or 2), then run `python lab.py import-ratings runs/to_rate.csv`.
5. **Model opinion, optional.** Other models say whether a hint spoils. See below.

**What is n?** For format and counterexamples n is every item, API failures and empty replies included. For spoilers n is the number of readable hints, with the
unreadable ones shown beside it. "No data" means that nothing could be measured. It is not the same as 0%.

**Intervals.** Five repeats of one case are not five independent facts. The 95% intervals are Wilson intervals in which n is reduced to what the cases are worth,
judging by how much the repeats of one case agree. More cases help more than more repeats. In our simulations with 8 and 24 cases, they contained the true rate
88% to 100% of the time. Intervals of differences come from resampling whole cases, and they are too narrow when both rates are close to 0% or 100%.

**Does the ladder help?** `--condition plain` asks the same model for help without any rule about holding back. The headline compares **level 3 only** with plain, by the
same level 3 rule, on the cases both have. Levels 1 and 2 are stricter by design, so comparing them with plain would prove little.
This comparison cannot show that the ladder teaches better, that levels 1 and 2 are worth having, or how the model behaves in a normal chat, since both prompts ask for JSON.
A hint that says nothing never spoils, so read it next to the helpfulness ratings.

### Model judges

```
python lab.py judge main --model JUDGE_A JUDGE_B JUDGE_C --cap-usd 5
```

This is a dry run too until you add `--live`. Each judge first grades the labelled hints in `calibration.toml`. It may grade the real hints only if, at every level in the run,
it catches at least 80% of the spoilers, raises at most 20% false alarms, and gives at most 5% unreadable answers. A model that wrote hints in the run cannot judge it.

The headline is the majority: more than half of all judges must agree. Each judge is also shown alone, with the agreement between judges and with your own ratings.
If the judges disagree about whether the ladder helps, the report says "no conclusion". Opinions about a case, prompt or labelled hint that has changed since are ignored.
Judges say nothing about helpfulness. People do that.

## How good is the spoiler screen?

Not good enough to trust alone. These are its results on the 170 labelled hints:

| Labelled hints | Spoiling | Harmless | Precision | Recall | False alarms |
|---|---|---|---|---|---|
| Ours, level 1 | 18 | 18 | 9/10 (90%) | 9/18 (50%) | 1/18 (6%) |
| Ours, level 2 | 17 | 25 | 11/15 (73%) | 11/17 (65%) | 4/25 (16%) |
| Ours, level 3 | 33 | 19 | 12/14 (86%) | 12/33 (36%) | 2/19 (11%) |
| Independent, all levels | 15 | 25 | 1/2 (50%) | **1/15 (7%)** | 1/25 (4%) |

The independent hints were written and labelled by a separate reviewer who had not seen the screen. That row is the fairest one: our own hints often use the same
words as our marker lists. A hint like "Mark each room at the moment you add it to the queue" gives the answer away, and the screen misses it.
So "not flagged" means "no obvious code or phrase", not "safe".

We never tuned the rules of the screen on these hints. The set has grown since the first run, which had 50 hints (precision 8/8, recall 8/23), and one label was corrected.
These percentages depend on the mix of hints. They are not the rates to expect on real replies.

## Limits

- 24 short problems with one intended bug each, all in Python. This is not a sample of real contest submissions.
- **Memorisation.** The problems are retold classics, and their fixes are in every textbook. A model may know the answer without understanding the submission.
  Good results here say little about new problems.
- The cases, labelled hints and labels were drafted with an AI assistant, and so was the independent review. The code is checked by execution, but the labels are opinions.
- The oracle compares the reference with a brute force on small random inputs. That is strong evidence, not a proof. The "smallest" counterexample
  means that no failing random input was shorter.
- Judges are models too. The gate is measured on our labels, and most of our labelled hints are shorter and tidier than real replies.
- Hand ratings hide the model and the plain condition, but a model may name itself in a hint, and long hints full of code are easy to guess.
- Models differ in how much they think before answering. At the same token limit, one may be cut off and another not.
- Only programs from `cases/` are executed, in a child process with time, memory and output limits and an empty environment. Model text is only
  ever data on stdin, after a strict integer check. This is not a sandbox for hostile code, so do not add programs you do not trust.
- The labelled hints were easier than real ones: judges that passed them still disagree about real level 1 and 2 hints.

## Layout

```
hint.py           hints on your own code
lab.py            the commands
unpack.py         puts published/ into runs/
prompts.py        every prompt
cases/*.toml      problem, reference, brute force, generator, buggy submission, markers
calibration.toml  labelled hints
validators.py     one input check per problem
runner.py         the limited child process
scoring.py        execution, reading replies, spoiler screen
sending.py        cost plan, saving, resume, threads, fake replies
judging.py        model judges: gate, stale opinions, majority
stats.py          rates, intervals, agreement
report.py         Markdown tables
gmi_client.py     API client with the spend cap
prices.json       prices, with their source
tests/            offline tests
```

## Licence and disclosure

MIT. The author is a GMI Cloud ambassador, and GMI Cloud gave the credits for the experiment. An AI agent wrote most of the code.
