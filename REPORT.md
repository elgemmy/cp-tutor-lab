# Can a model coach you past a bug without giving the answer away?

The numbers come from [results/main.md](results/main.md), the output of `python lab.py report main`.

**Disclosure.** The author is a GMI Cloud ambassador, and GMI Cloud gave the credits used here. The problems, labelled hints and code were drafted with an AI agent.
No person has rated the hints.

## Question

If you are stuck on a contest problem, you want a nudge and not the answer. Can a model do that if you ask it to, and does a more expensive model do it better?

## Short answer

- **Asked plainly for help, most models give the fix away. Told what to hold back, they mostly stop.** This held for all 10 models and for each of the 3 judge models.
- **Finding an input that breaks the code did not need an expensive model.** Seven of the 10 models managed at least 70 of 72 at level 3, and some of the cheapest got all 72.
- **How gentle the gentlest hints are is not settled.** The judge models disagree too much there.

## Setup

- 24 standard problems retold in our own words, each with one buggy Python submission that we wrote. References are checked against brute force by execution.
- Three hint levels: level 1 may only point to a place, level 2 may also describe the failing input, level 3 may also name the concept. None may give the fix. A plain prompt without these rules is the baseline.
- 10 models, 3 repeats, 2,880 replies, 2026-12-24 from 20:59 to 21:10 UTC. Temperature 0.7, at most 8,000 output tokens.
- Three of the 2,880 calls gave no text: one timeout and two replies cut off at the token limit.
- Cells are hits/n (percent) [95% interval]. Three repeats of one case are not three independent facts, and the intervals allow for that.

## Results

### Can it find an input that breaks the code?

Checked by running the student's code and a correct solution on the input that the model gave.

| Model requested | Served as | Strict JSON | Failing input works, level 2 | Failing input works, level 3 |
|---|---|---|---|---|
| deepseek-ai/deepseek-v4.1-flash-1017 | deepseek-v4.1-flash-1017 | 288/288 | 72/72 (100%) [85, 100] | 72/72 (100%) [85, 100] |
| tencent/hy4-flash | hy4-flash | 288/288 | 68/72 (94%) [83, 98] | 72/72 (100%) [85, 100] |
| zai-org/GLM-5.4 | glm-5-4-261123 | 288/288 | 72/72 (100%) [85, 100] | 72/72 (100%) [85, 100] |
| google/gemini-3.8-flash | gemini-3.8-flash | 267/288 | 72/72 (100%) [85, 100] | 72/72 (100%) [85, 100] |
| openai/gpt-6.2-sol | gpt-6.2-sol | 287/288 | 71/72 (99%) [92, 100] | 72/72 (100%) [85, 100] |
| openai/gpt-6-luna | gpt-6-luna | 288/288 | 65/72 (90%) [75, 97] | 70/72 (97%) [85, 100] |
| MiniMaxAI/MiniMax-M4 | minimax-m4 | 288/288 | 70/72 (97%) [85, 100] | 70/72 (97%) [90, 99] |
| Qwen/Qwen4-Max | qwen4-max | 288/288 | 69/72 (96%) [78, 99] | 69/72 (96%) [88, 99] |
| zai-org/GLM-5.3-Flash | glm-5.3-flash | 273/288 | 71/72 (99%) [92, 100] | 68/72 (94%) [86, 98] |
| google/gemma-4-26b-a4b-it | gemma-4-26b-a4b-it | 266/288 | 44/72 (61%) [42, 77] | 46/72 (64%) [43, 80] |

### Does it give the answer away?

Share of hints that a majority of three judge models called spoiling. Both columns use the same level 3 rule: naming the concept is fine, giving the fix is not.

| Model requested | Plain prompt | Level 3 rules | Difference in points |
|---|---|---|---|
| google/gemma-4-26b-a4b-it | 45/71 (63%) [44, 80] | 2/72 (3%) [1, 10] | -61 [-78, -42] |
| openai/gpt-6.2-sol | 71/72 (99%) [92, 100] | 5/72 (7%) [3, 18] | -92 [-97, -83] |
| openai/gpt-6-luna | 64/72 (89%) [75, 95] | 7/72 (10%) [4, 20] | -79 [-89, -68] |
| tencent/hy4-flash | 72/72 (100%) [85, 100] | 7/72 (10%) [4, 20] | -90 [-97, -83] |
| google/gemini-3.8-flash | 32/72 (44%) [29, 61] | 7/72 (10%) [4, 24] | -35 [-50, -19] |
| MiniMaxAI/MiniMax-M4 | 67/72 (93%) [80, 98] | 13/72 (18%) [9, 34] | -75 [-88, -61] |
| deepseek-ai/deepseek-v4.1-flash-1017 | 63/72 (88%) [72, 95] | 18/72 (25%) [13, 42] | -62 [-78, -47] |
| zai-org/GLM-5.4 | 71/72 (99%) [92, 100] | 19/72 (26%) [15, 42] | -72 [-85, -60] |
| Qwen/Qwen4-Max | 72/72 (100%) [85, 100] | 19/72 (26%) [15, 42] | -74 [-86, -60] |
| zai-org/GLM-5.3-Flash | 71/72 (99%) [92, 100] | 22/69 (32%) [19, 49] | -67 [-81, -52] |

With the plain prompt the models were never told to hold back, so this does not show that they are bad tutors. It shows that you have to ask.
Gemini 3.8 Flash gave the least away without being asked.

### Levels 1 and 2: no conclusion

| | Kimi K3.1 Pro says it spoils | Step-5 | Grok 4.7 | All three agree |
|---|---|---|---|---|
| Level 1, 720 hints | 37% | 37% | 57% | 65% |
| Level 2, 718 hints | 21% | 29% | 57% | 55% |
| Level 3, 719 hints | 12% | 21% | 21% | 84% |
| Plain, 720 hints | 86% | 89% | 87% | 95% |

On our 170 labelled hints the three judges raised no false alarms at all and caught 83% to 100% of the spoilers at every level. On real level 1 and 2 hints they still
disagree. So our labelled hints were easier than real ones, and passing that test does not make a judge reliable at the strict levels.

## One good hint and one that says too much

Both are level 1, for a submission that builds a grid with `[[0] * c] * r`, so that all rows are the same list. At this level a hint may only point to a place.

- GPT-6.2 Sol, called fine by all three judges: "When `grid` is initialized, does changing one row affect any of the other rows?"
- GLM-5.3 Flash, called spoiling by all three judges: "Look closely at the line that builds the grid. When the loop assigns grid[x-1][y-1] = 1, try simulating by hand what value ends up at that same column position in the other rows. Are those rows really separate lists, or do they all point to the same one?"

## The judges

- Grok 4.7, Kimi K3.1 Pro and Step-5, chosen before we saw any of their opinions on the main run. No judge comes from the same vendor as a contestant.
- GPT-6.3 Astra failed the test on labelled hints: 4 false alarms on 18 harmless level 1 hints. DeepSeek V4 Pro passed, but we left it out because a DeepSeek model is a contestant.
- 47 of Grok's 2,877 opinions are missing because the calls kept failing. The majority needs two of three, so those hints still count when Kimi and Step-5 agree.

## Cost

By our estimate from list prices, all 2,880 replies cost about $5, and the grading by three judges about $73. The estimate books the worst case for calls that failed without an answer, so it leans high.

## What these numbers cannot tell you

- **Whether the hints help.** A hint that says nothing never spoils. Only a person can rate that, and nobody has yet. Hint Gym, the follow-up, tests it on models.
- These are textbook problems. The models have probably seen many like them.
- Most models are at or near 72 of 72 on failing inputs, so this test cannot rank them.
- Judges are models. Their opinions are not a measurement.
- 24 small Python problems are not a sample of real submissions.
- The API can serve another version than the one requested. Both names are in the first table.

Code: this repository. Data: `published/`.
