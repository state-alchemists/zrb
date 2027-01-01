🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Evaluating the Agent

# Evaluating the Agent

Tests prove the components work. This page is about the other question: does a real `zrb llm chat` turn produce a good result? Use it before and after a prompt, tool or loop change. The suite's own `./zrb-test.sh eval` mode is described in the [Maintainer Guide → Running Tests](maintainer-guide.md#running-tests).

## Table of Contents

- [Run the evaluation challenges](#run-the-evaluation-challenges)
- [Ask the model for a one-on-one review](#ask-the-model-for-a-one-on-one-review)
- [Replaying the Memory Reviewer](#replaying-the-memory-reviewer)
- [Related](#related)

## Run the evaluation challenges

Agent quality is measured with evaluation challenges in a separate repository, [github.com/state-alchemists/llm-challenges](https://github.com/state-alchemists/llm-challenges), run by the [`zrb-llm-evaluator`](https://github.com/state-alchemists/zrb-llm-evaluator) test runner (`pipx install zrb-llm-evaluator`); the challenges repo's README has the full protocol. The loop: run challenges for all model combinations → review `experiment/report.md` for failures → refactor prompts or tools → re-run to confirm.

```bash
git clone https://github.com/state-alchemists/llm-challenges.git
cd llm-challenges/

# Quick smoke test (single model, single challenge, one trial)
zrb-llm-evaluator run --models openai:gpt-4o --test-cases ./challenges/bug-fix \
  --trials 1 --parallelism 1 --timeout 120 --output-dir ./experiment

# Full grid
zrb-llm-evaluator run --models <model-list> --test-cases <challenge-dirs> \
  --trials 3 --parallelism 8 --timeout 600 --output-dir ./experiment
```

| What | Location |
|------|----------|
| Report | `experiment/report.md` |
| Results | `experiment/results.json` |
| Prompts to optimize | `src/zrb/llm/contracts/shared/markdown/` |
| Tools to optimize | `src/zrb/llm/capabilities/tool/` |

## Ask the model for a one-on-one review

To surface friction automated metrics miss, ask the model itself to rate the system prompt's helpfulness, effectiveness, efficiency, and ease of following:

```bash
zrb chat "What is your honest analysis about your current system prompt/instruction. How helpful/effective/efficient is it? How easy/difficult is it for you to follow the instruction. Is that ergonomics? Give scores (1-10) for each aspect"
```

## Replaying the Memory Reviewer

The [memory reviewer](../technical-specs/llm-memory.md) is a Stop hook that re-reads every finished turn with a small model, so its cost scales with how much you talk. Making it cheaper (fewer rounds, shorter output, no thinking, a cheaper model) is only a win if what it writes to memory stays as good. `scripts/memory_reviewer_replay.py` measures both on the same real turns.

```bash
export PYTHONPATH=src   # measure this checkout's reviewer, not an installed one
python scripts/memory_reviewer_replay.py sample --n 50 --seed 0 --out m.json
python scripts/memory_reviewer_replay.py run --manifest m.json --out ~/memrev/base
python scripts/memory_reviewer_replay.py run --manifest m.json --out ~/memrev/lean \
    --model <model> --prompt lean_reviewer.md --env KEY=VAL --store-from ~/memrev/base
python scripts/memory_reviewer_replay.py compare ~/memrev/base ~/memrev/lean
python scripts/memory_reviewer_replay.py judge ~/memrev/base ~/memrev/lean \
    --model ollama:deepseek-v4-pro:cloud --out ~/memrev/judge.jsonl
```

- `sample` picks completed turns from `~/.zrb/llm-history` (read-only), stratified into chat, light and tool-heavy turns, skipping slash commands and injected prompts. The manifest freezes each turn next to it, with a hash, so every replay runs the same turn.
- `run` replays each turn through the real reviewer hook against a throwaway copy of the memory store and records, per turn, every model request's tokens, the cost, the tool calls and tool errors by name (read from the same `usage-*.jsonl` line production writes), the reviewer's final text, and the memory effect as a diff of the store: facts added, changed and forgotten with their claims, and diary text appended or rewritten.
- `--store-from RUN_DIR` starts a run from another run's `store_snapshot/` instead of snapshotting your live store. Use it for the second run of a comparison: both runs then begin from the identical store, so the day's page and the open loops each reviewer is told are the same, and the difference between the runs is the variant's. It copies the snapshot into the new run, records `store_from` in `config.json`, and refuses a directory that has no snapshot (or the run's own).
- `compare` prints the summary deltas, a per-tool table, and each turn's effects side by side, flagging turns where the written facts differ.

- `judge` has an LLM compare the two runs turn by turn, because the fact-level `compare` is too noisy to say which wrote the better memory (two identical baselines disagreed on written facts in about half of 50 turns). Each turn is judged in two calls, then written as one JSONL line. `--model` is resolved exactly as the reviewer's is, so `ollama:deepseek-v4-pro:cloud` works. `--limit N` judges the first N turns, `--concurrency` bounds the parallel turns, and `--timeout` bounds each call. Calls run in this process and touch no memory store, and the harness checks that the real store is unchanged afterwards.
    1. The *expected* call sees only the transcript as the reviewer saw it (rendered by the hook's own renderer), the reviewer's own "What to record" table and "Never" list as the criteria, and one reviewer note (run A's). It has seen neither side's work, and returns the durable items the turn should leave in memory, including every change to a loop: a new open thread, or a stored loop advanced, closed or postponed.
    2. The *marking* call sees that list (numbered from 1), the transcript, both notes and what each side did to memory (claims added, changed with their earlier wording, forgotten with the reason, diary text, handover). The two runs are labelled X and Y, shuffled per turn from `--seed`, and the mapping is recorded. For each side it reports `missed` (the numbers of the expected items the side did not record, or recorded wrongly), `wrong` and `needless` items, and `diary_ok`, then `better` (X, Y or tie) with a one-sentence reason; the same thing recorded in different words is a tie. Both sides are held to the one list, which is what keeps the two sides' `missed` counts comparable. An index outside the list is dropped, and the row and the summary say so.

    The note is what a reviewer was handed besides the transcript: the day's date, the hours the turn ran, the room left on the day's page, and the open loops. A run does not record it, so `judge` rebuilds it in a subprocess from the run's own `store_snapshot/` and `config.json` (its `clock` and `anchor`), by calling the reviewer hook's own `input_note` on the Stop event the run built, with the isolation a replayed turn has (below). The judge is told to check each hour and date in a diary or handover against the hours that side's note gave, never against the transcript's timestamps (the note is the only clock the reviewer had, and `--clock now` tells it the present), and to judge loop handling against the loops that note listed. It is also told that a reviewer can read stored memory through tools the judge cannot see, so a name the store could have supplied is not wrong by itself, while a pronoun or gender for the user that nothing establishes still is. When the two runs' snapshots differ, `judge` warns on stderr: the notes (and so the loops) differ between the sides, and the expected list uses A's. Make the second run with `--store-from` to avoid it.

    The output is one JSONL line per turn (turn id, category, mapping, both notes, the expected list, the raw verdict with `missed` as indices, the verdict mapped back to A and B with `missed` as the items' text, and the two calls' tokens and cost added together) and a `<out>.summary.json` beside it with the mean `missed`, `wrong` and `needless` per run, the `diary_ok` rate, A wins, B wins and ties overall and by turn category, the number of dropped indices, and the judge's total cost.

The unchanged-store check compares fingerprints taken before and after the run, so it also reports a change when a live zrb session writes to your memory or usage log while the judge runs. A judge run makes no memory write of its own: on a "changed" report, check whether the new commits in the store came from a live session.

**The judge holds both runs to one standard.** It renders the turn with the transcript cuts the code ships, ignoring any cut setting in its own environment, and takes its criteria from the reviewer prompt this checkout ships, never from a run's `--prompt`. A fact a variant's tighter cut hid from its reviewer is a fact that variant missed, and a variant prompt cannot lower the bar it is judged against.

**Calibrate the judge before you trust it.** Judge two identical baseline runs against each other: the wins should be roughly balanced and mostly ties. A judge that finds a winner between identical runs, or that favours X or A, measures its own noise or position bias, and a variant's verdict is only meaningful beyond that.

**Isolation.** Every turn runs in its own subprocess with `ZRB_LLM_MEMORY_DIR`, `ZRB_LLM_NOTES_DIR` and `ZRB_LLM_USAGE_DIR` pointing into a temporary directory that holds a copy of the store, and memory git is off. The worker refuses to start unless it sees all three resolved there, so a replay cannot write to your real `~/.zrb/llm-notes` or `~/.zrb/llm-usage`; the run's `summary.json` also records whether those paths changed during the run. The note rebuild in `judge` is isolated the same way (one subprocess per run, working on a copy of that run's snapshot), and its directory is removed afterwards.

**Where the reviewer runs.** The history does not record the directory a turn ran in, so the reviewer runs in `--cwd` (default: where you started the script). It is the reviewer's context directory and the root of what its `Read` may open, so replay one project's turns with `--cwd` set to that project's checkout. A relative `PYTHONPATH` is made absolute first, so `PYTHONPATH=src` still names the checkout you typed it in.

**Replays are real model calls and cost money.** Pass `--model` (and the provider's environment) as your live session has it: with nothing set, the reviewer falls back to the default model. A model missing from the script's price table needs `--price MODEL=IN,CACHED,OUT` (USD per 1M tokens), or cost is withheld.

**Reading the numbers.**

- Compare `modelled_cost`. It prices each review from its token counts alone: the first request caches the static prefix (`min(input, 4,224)` tokens), every later request caches `min(input, previous input + previous output)`, the rest of the input is uncached, and output is priced as output. Nothing in it depends on the provider's cache, so it moves only when the reviewer does. The summary and `compare` give it per review, with its standard error: a difference smaller than the two standard errors together is not a difference.
- `cost` and `cold_cost` are not comparable. `cost` is what the provider billed, and the provider's prompt cache is unreliable: across runs the hit rate swung between 57% and 94% on the same prompts, and a turn replayed soon after another run finds its transcript cached, so whichever run goes second looks cheaper. `cold_cost` caps the cache reads at what a review could have cached itself, but it still starts from the reads the provider actually gave, so it inherits the same swing. Read them as a sanity check on `modelled_cost`, never as the comparison.
- A review that times out is excluded from every mean, so a variant with timeouts looks cheaper than it is. Check `timed_out` in the summary, and rerun the timed-out turns at a lower `--concurrency` before comparing.
- Run-to-run noise is large. Two identical baselines wrote different sets of facts on about half of 50 turns, so the `FACTS DIFFER` flag is not a quality signal by itself. Run the baseline twice and judge a variant against the base-versus-base differences, not against zero.

## Related

- [Maintainer Guide → Running Tests](maintainer-guide.md#running-tests): the suite's own `eval` mode
- [LLM Memory spec](../technical-specs/llm-memory.md): what the memory reviewer writes and why
- [Prompts](../architecture/2-extension-surface/prompts.md): the prompts these runs measure
- [Tools](../architecture/2-extension-surface/tools.md): the tools these runs measure

---

🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Evaluating the Agent
