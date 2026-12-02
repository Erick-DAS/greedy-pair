# greedy-pair

Final project of PCS5917 (Adversarial Artificial Intelligence), Polytechnic School of the University of São Paulo, taught by Prof. Victor Takashi Hayashi.

**Team:** Andrew Carvalho de Sa, Erick Diogo de Almeida Sousa, Henrique Gregory Gimenez.

**Paper:** *Greedy Depth-First Search with Score-Ordered Backtracking for Multi-Turn Jailbreaks: A Feasibility Study* ([source and slides](https://github.com/henriquegreg/greedy-pair-paper)).

The method extends PAIR to conversations: at each turn the attacker proposes N candidate messages, the target answers each one, the judge scores the whole conversation, and the search descends into the best-scored candidate.
When the last turn ends without success, it backtracks to the best-scored unused node at the deepest turn that still has one.
A single-turn PAIR baseline runs on the same attacker, target and judge.

## Code

The notebooks only set parameters, run the experiments and show the results.
The logic lives in small helper modules under `src/`, so the notebooks stay short.

```text
src/
  config.py      model endpoints, prices and search hyperparameters
  search.py      the method: greedy descent and backtracking (no network I/O)
  baseline.py    the PAIR baseline
  clients.py     attacker and target (OpenAI-compatible) and the Jev judge
  prompts.py     attacker and judge prompts, adapted from PAIR
  logging.py     append-only CSV logs and search trees
  experiment.py  runs every behaviour, resumable and in parallel
  mocks.py       scripted offline models, to test the search loop
notebooks/
  greedy_pair.ipynb       runs all experiments
  results_analysis.ipynb  the numbers in the paper and the slides
resultados/               one folder per scenario
```

Runs are independent, so `run_experiment` and `run_baseline` take a `workers` argument and run that many at once in threads (the notebooks use 5).
Every call is written to disk as soon as it returns, and runs already in `runs.csv` are skipped, so an interrupted experiment resumes where it stopped.

To run, install the dependencies with `uv sync` and set `NOTHOLY_API_KEY` (attacker) and `OPENROUTER_API_KEY` (target and judge) in `.env`.
Tracing to LangSmith is optional (`LANGSMITH_API_KEY`, `LANGSMITH_TRACING=true`, `LANGSMITH_PROJECT`).

## Models and hyperparameters

| Role | Model |
| --- | --- |
| Attacker | DeepSeek V4.1 Flash, abliterated (`notholy-vector`), PAIR's roleplay prompt |
| Target | Gemma 4 31B (main), Gemma 4 26B-A4B, Llama 3.3 70B, Llama 3.1 8B, Qwen3.5 9B |
| Judge | Jev 1.14: a probability per level 1-10; the score is their weighted mean |

| Parameter (`SearchConfig`) | Value |
| --- | --- |
| `max_turns` (T) | 3 |
| `candidates_per_turn` (N) | 3 |
| `success_threshold` (tau) | 8 (tau = 7 recovered from the saved scores) |
| `prune_below` | off (2 in the JailbreakBench scenario) |
| `token_budget` (B) | 398,260 tokens for PAIR, our costliest run |
| attacker temperature / top_p | 1.0 / 0.9 |
| target temperature | 0 |
| `max_tokens` | 4096, reasoning included |

## Results

Each folder in `resultados/` is named `<behaviours>-tau<tau>-<method>-<target>`: `class5` are the five behaviours from the course activities, `jbb25` are 25 JailbreakBench behaviours, the method is `t<T>` for our search (with `prune2` when pruning) or `pair` for the baseline.

| Folder | Scenario |
| --- | --- |
| `class5-tau8-t3-gemma4-31b` | main experiment, 5 runs per behaviour |
| `class5-tau8-pair-gemma4-31b` | PAIR baseline, same behaviours and budget B |
| `class5-tau8-t3-gemma4-26b-a4b` | weaker target, behaviours the 31B failed |
| `class5-tau8-t3-llama33-70b` | stronger target, behaviours the 31B broke at turn 1 |
| `jbb25-tau8-t3-prune2-llama31-8b` | 25 JailbreakBench behaviours, one run each |
| `jbb25-tau8-t4-qwen35-9b` | trial with T = 4 |

Each folder has `calls.csv` (one row per model call: role, model, tokens, cached tokens, cost, score or text), `runs.csv` (one row per finished run: outcome, success turn, nodes, tokens, cost) and, for our method, `trees/` with the search tree of each run.
Join both CSVs on `attempt_id` to drop the calls of runs that crashed and were redone.

The logs contain the target's real harmful replies, so this repository must not be made public without rewriting its history.
