🔖 [Documentation Home](../README.md) > [Contributing](./) > Evaluating the Agent

# Evaluating the Agent

Tests prove the components work. This page is about the other question: does a real `zrb llm chat` turn produce a good result? Use it before and after a prompt, tool or loop change. The suite's own `./zrb-test.sh eval` mode is described in the [Maintainer Guide → Running Tests](maintainer-guide.md#running-tests).

## Evaluating and Improving the LLM Agent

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

### One-on-One LLM Session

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
    --model <model> --prompt lean_reviewer.md --env KEY=VAL
python scripts/memory_reviewer_replay.py compare ~/memrev/base ~/memrev/lean
python scripts/memory_reviewer_replay.py judge ~/memrev/base ~/memrev/lean \
    --model ollama:deepseek-v4-pro:cloud --out ~/memrev/judge.jsonl
```

- `sample` picks completed turns from `~/.zrb/llm-history` (read-only), stratified into chat, light and tool-heavy turns, skipping slash commands and injected prompts. The manifest freezes each turn next to it, with a hash, so every replay runs the same turn.
- `run` replays each turn through the real reviewer hook against a throwaway copy of the memory store and records, per turn, every model request's tokens, the cost, the tool calls and tool errors by name (read from the same `usage-*.jsonl` line production writes), the reviewer's final text, and the memory effect as a diff of the store: facts added, changed and forgotten with their claims, and diary text appended or rewritten.
- `compare` prints the summary deltas, a per-tool table, and each turn's effects side by side, flagging turns where the written facts differ.

- `judge` has an LLM compare the two runs turn by turn, because the fact-level `compare` is too noisy to say which wrote the better memory (two identical baselines disagreed on written facts in about half of 50 turns). For each turn both runs completed, it builds one prompt holding the transcript as the reviewer saw it (rendered by the hook's own renderer), what each side did to memory (claims added, changed with their earlier wording, forgotten with the reason, diary text, handover), and the reviewer's own "What to record" table and "Never" list as the criteria. The two runs are labelled X and Y, shuffled per turn from `--seed`, and the mapping is recorded. For each side the judge reports `missed`, `wrong` and `needless` items and `diary_ok`, then `better` (X, Y or tie) with a one-sentence reason; the same thing recorded in different words is a tie. `--model` is resolved exactly as the reviewer's is, so `ollama:deepseek-v4-pro:cloud` works. `--limit N` judges the first N turns, `--concurrency` bounds the parallel calls. Each call runs in this process and touches no memory store, and the harness checks that the real store is unchanged afterwards. The output is one JSONL line per turn (turn id, category, mapping, the raw verdict, the verdict mapped back to A and B, and the call's tokens and cost) and a `<out>.summary.json` beside it with the mean `missed`, `wrong` and `needless` per run, the `diary_ok` rate, A wins, B wins and ties overall and by turn category, and the judge's total cost.

The unchanged-store check compares fingerprints taken before and after the run, so it also reports a change when a live zrb session writes to your memory or usage log while the judge runs. A judge run makes no memory write of its own: on a "changed" report, check whether the new commits in the store came from a live session.

**The judge holds both runs to one standard.** It renders the turn with the transcript cuts the code ships, ignoring any cut setting in its own environment, and takes its criteria from the reviewer prompt this checkout ships, never from a run's `--prompt`. A fact a variant's tighter cut hid from its reviewer is a fact that variant missed, and a variant prompt cannot lower the bar it is judged against.

**Calibrate the judge before you trust it.** Judge two identical baseline runs against each other: the wins should be roughly balanced and mostly ties. A judge that finds a winner between identical runs, or that favours X or A, measures its own noise or position bias, and a variant's verdict is only meaningful beyond that.

**Isolation.** Every turn runs in its own subprocess with `ZRB_LLM_MEMORY_DIR`, `ZRB_LLM_NOTES_DIR` and `ZRB_LLM_USAGE_DIR` pointing into a temporary directory that holds a copy of the store, and memory git is off. The worker refuses to start unless it sees all three resolved there, so a replay cannot write to your real `~/.zrb/llm-notes` or `~/.zrb/llm-usage`; the run's `summary.json` also records whether those paths changed during the run.

**Where the reviewer runs.** The history does not record the directory a turn ran in, so the reviewer runs in `--cwd` (default: where you started the script). It is the reviewer's context directory and the root of what its `Read` may open, so replay one project's turns with `--cwd` set to that project's checkout. A relative `PYTHONPATH` is made absolute first, so `PYTHONPATH=src` still names the checkout you typed it in.

**Replays are real model calls and cost money.** Pass `--model` (and the provider's environment) as your live session has it: with nothing set, the reviewer falls back to the default model. A model missing from the script's price table needs `--price MODEL=IN,CACHED,OUT` (USD per 1M tokens), or cost is withheld.

**Reading the numbers.**

- Compare `modelled_cost`. It prices each review from its token counts alone: the first request caches the static prefix (`min(input, 4,224)` tokens), every later request caches `min(input, previous input + previous output)`, the rest of the input is uncached, and output is priced as output. Nothing in it depends on the provider's cache, so it moves only when the reviewer does. The summary and `compare` give it per review, with its standard error: a difference smaller than the two standard errors together is not a difference.
- `cost` and `cold_cost` are not comparable. `cost` is what the provider billed, and the provider's prompt cache is unreliable: across runs the hit rate swung between 57% and 94% on the same prompts, and a turn replayed soon after another run finds its transcript cached, so whichever run goes second looks cheaper. `cold_cost` caps the cache reads at what a review could have cached itself, but it still starts from the reads the provider actually gave, so it inherits the same swing. Read them as a sanity check on `modelled_cost`, never as the comparison.
- A review that times out is excluded from every mean, so a variant with timeouts looks cheaper than it is. Check `timed_out` in the summary, and rerun the timed-out turns at a lower `--concurrency` before comparing.
- Run-to-run noise is large. Two identical baselines wrote different sets of facts on about half of 50 turns, so the `FACTS DIFFER` flag is not a quality signal by itself. Run the baseline twice and judge a variant against the base-versus-base differences, not against zero.

## Quick Reference

| Task | Command |
|------|---------|
| Clone + run LLM challenges | `git clone https://github.com/state-alchemists/llm-challenges && cd llm-challenges && zrb-llm-evaluator run --models <list> --test-cases <dirs> --output-dir ./experiment` |
| Run one-on-one LLM session | `zrb chat "What is your honest analysis about your current system prompt..."` |
| Compare a memory-reviewer change on real turns | `python scripts/memory_reviewer_replay.py compare <run_a> <run_b>` (see [Replaying the Memory Reviewer](#replaying-the-memory-reviewer)) |

---

🔖 [Documentation Home](../README.md) > [Contributing](./) > Evaluating the Agent
