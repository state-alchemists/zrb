🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > History & Compaction

# History & Compaction

> **Tier 3 · Peripheral flow** · Code: `src/zrb/llm/capabilities/history_manager/` · Read first: [The LLM Turn](../1-spine/llm-turn.md)

History is what lets a conversation continue: the next turn, a resumed session, or a retry after a crash all start from the saved message list. This page covers how that list is loaded, shrunk when it outgrows the model's window, repaired before it is sent, and saved. The one idea to take away: the summary is not a side channel; it is a message inside the list, and that list is exactly what gets saved.

## Table of Contents

- [Design](#design)
  - [The problem](#the-problem)
  - [Principles](#principles)
  - [Invariants](#invariants)
- [Realization](#realization)
  - [The parts](#the-parts)
  - [How it runs](#how-it-runs)
  - [Variations](#variations)
  - [Change it here](#change-it-here)
- [See Also](#see-also)

## Design

### The problem

- **Conversations outgrow the context window.** Old messages must be shrunk, but the model still needs the decisions and the original goal they hold.
- **The list has structure a provider checks.** Every tool call needs its result, roles must alternate, and empty parts are rejected. Cutting the list in the wrong place, or saving a broken one, fails every later request.
- **A turn can die halfway.** A crash, an error or the user pressing Esc can stop a turn after tools already ran. If that work is not saved, the next turn repeats it blindly.
- **Writing the file is itself a risk.** A crash in the middle of a write must not destroy the whole conversation, and a second writer (another manager, an external edit) must not silently win over unsaved work.

### Principles

1. **The summary is part of the history, not beside it.** Compaction replaces the old part of the list with one restoration message, keeps the opening user goal (the session's first prompt alone, attachments reduced to a one-line placeholder, labelled historical so it is not read as the newest request) and the recent tail as a rendered-to-text copy (not resent as separate structured messages), and that new list is what gets saved. The next turn loads it like any other history. → [ADR-0079](../../adr/adr-0079.md), [ADR-0080](../../adr/adr-0080.md)

2. **Shrink the cheapest thing first, and fail open.** First, an oversized tool result is summarized on its own. Only when the whole conversation is still over the threshold is the old part condensed into a state snapshot. If summarizing fails, the history goes through unchanged rather than failing the turn. → [ADR-0077](../../adr/adr-0077.md)

3. **Compact once per turn, before the first model call, or between turns.** Between the rounds of one turn the list is carried forward as it is. Compacting again mid-turn could drop the message that holds an approved tool call. A chat that sits quiet near its threshold is compacted between turns instead, as a queued job, while the provider still has the conversation cached. → [ADR-0070](../../adr/adr-0070.md), [ADR-0086](../../adr/adr-0086.md)

4. **Repair at the provider boundary, in a fixed order.** Right before each model call, and again on each result, the list passes one repair pipeline: fill empty content, drop orphaned tool calls, merge same-role neighbours. The order is data, not a sequence of statements, so reordering it is a visible edit. → [ADR-0071](../../adr/adr-0071.md)

5. **Re-seed what compaction would lose.** The memory block is injected on a session's first turn, and every summary carries it again, so it survives compaction without any per-turn detection. → [ADR-0122](../../adr/adr-0122.md)

### Invariants

| Must stay true | If it breaks | Pinned by |
| --- | --- | --- |
| A tool call still awaiting its result survives compaction in native, resumable form | pydantic-ai cannot match the deferred result to a `ToolCallPart` that was flattened away | `test/llm/engine/summarizer/test_verbatim_tail.py::test_a_trailing_deferred_call_stays_in_native_message_form` |
| The real opening user message survives every compaction round | The model loses the task's goal; a later round keeps an old summary instead | `test/llm/engine/summarizer/test_history_summarizer_preservation.py::test_summarize_history_second_round_preserves_the_true_first_user_message` |
| The re-appended opening is the session's first prompt alone, however many compactions ran | Prompts the user typed after a compaction are merged into message 0 and carried into the next one, so the opening (and any image in it) grows by a turn per compaction and every later request re-reads it | `test/llm/engine/summarizer/history_summarizer/test_history_assembly.py::test_message_zero_holds_only_the_original_opening_after_three_compactions` |
| The opening is labelled historical and every user prompt keeps the time it was typed | An old request arrives as the newest turn after a compaction, so the model answers it again and ignores the current plan | `test/llm/engine/summarizer/history_summarizer/test_history_assembly.py::test_each_compaction_labels_the_opening_as_history`, `test/llm/engine/summarizer/test_history_summarizer_conversion.py::test_a_merged_message_keeps_each_user_prompts_own_time` |
| The summary continues the conversation's last request: the same tools and messages, with the task last | The provider reads none of the conversation from its cache, and the summarizer sees the history in pieces instead of whole | `test/llm/engine/summarizer/test_summary_fork.py::test_a_forked_summary_resends_the_turn_and_asks_last` |
| A history no recorded request sent is still summarized, from its own text: compaction never waits a turn | A threshold crossed with nothing to fork leaves the history over the limit and the next request fails, or a `/compress` does nothing | `test/llm/engine/summarizer/test_summary_fork.py::test_a_history_no_request_sent_is_quoted` |
| A summarizer that cannot be built leaves the history unchanged | A missing API key for the summarizer's model kills every turn | `test/llm/engine/summarizer/test_summarizer_resilience.py::test_processor_survives_unbuildable_summarizer` |
| Repair keeps a tool call whose approved result is pending | The approved call is deleted and its result has nothing to answer | `test/llm/engine/agent/run/test_history_utils_strip_to_text.py::test_sanitize_history_allow_orphaned_tool_calls_keeps_pending_call` |
| A failed write leaves the conversation marked unsaved | The cache evicts the only copy of the turn | `test/llm/capabilities/history_manager/test_file_history_manager_parts.py::test_save_handles_os_error` |
| An unsaved in-memory update wins over a newer file on load | An external write between update and save discards the turn | **unpinned** |
| A context-length failure saves the history without growing it | Every retry is longer than the last and fails the same way | `test/llm/orchestration/task/test_history.py::TestHandleRunError::test_skips_partial_summary_on_context_length` |

## Realization

### The parts

```mermaid
flowchart TD
    Task[LLMTask] -->|name and manager| Hist[LLMTaskHistory]
    Hist --> Files[FileHistoryManager]
    Task -->|history| Run[run_agent]
    Run -->|once per turn| Proc[summarizer processor]
    Proc --> Sum[summarize_history]
    Run -->|every round| San[sanitize_history]
```

| Part | Where | What it is responsible for |
| --- | --- | --- |
| `LLMTaskHistory` | `src/zrb/llm/orchestration/task/history.py` | Picks the manager and the conversation name; saves what a failed or cancelled turn did |
| `resolve_conversation_name` | `src/zrb/llm/orchestration/task/shared_getters.py` | The configured name, or a fresh random one when it is blank |
| `FileHistoryManager` | `src/zrb/llm/capabilities/history_manager/file_history_manager/manager.py` | The default store: a small LRU cache, load-time cleanup, validated atomic JSON writes, backups and retention |
| `AnyHistoryManager` | `src/zrb/llm/capabilities/history_manager/any_history_manager.py` | The protocol a custom store implements: `load`, `update`, `save`, `search` |
| `create_summarizer_history_processor` | `src/zrb/llm/engine/summarizer/history_summarizer/summary_processor.py` | Builds the processor that runs both tiers: first per-message, then the whole conversation |
| `process_message_for_summarization` | `src/zrb/llm/engine/summarizer/message_processor.py` | Tier one: shrinks one oversized tool result, or truncates it if summarizing fails |
| `summarize_history` | `src/zrb/llm/engine/summarizer/history_summarizer/summary_flow.py` | Tier two: splits the list, summarizes the old part, rebuilds the list |
| `split_history` | `src/zrb/llm/engine/summarizer/history_splitter.py` | Finds a token-budget cut, preferring the start of a turn |
| `archive_verbatim_history` | `src/zrb/llm/engine/summarizer/verbatim_archive.py` | Appends the messages a summary replaced to a private, append-only markdown file; returns `None` instead of raising when it cannot |
| `sanitize_history` | `src/zrb/llm/engine/agent/run/history_utils.py` | The provider-boundary repair pipeline: a fixed tuple of steps, run in order |
| `PartialRunAccumulator` | `src/zrb/llm/engine/agent/run/partial_run.py` | Records what a turn did as it streams, so a failed turn can be saved honestly |

### How it runs

**One turn.** `LLMTask` loads the history in a worker thread, hands it to `run_agent`, and saves what comes back:

```mermaid
sequenceDiagram
    participant T as LLMTask
    participant M as FileHistoryManager
    participant R as run_agent
    participant S as summarize_history
    T->>M: load(name)
    M-->>T: messages
    T->>R: run with messages
    R->>S: compact if over threshold
    S-->>R: compacted list
    R->>M: checkpoint after each tool round
    R-->>T: new history
    T->>M: update, then save
```

**Loading.** `load` serves the cache while the file's modification time is unchanged, or while the entry has unsaved updates. Otherwise it reads the file, cleans broken parts (a tool result with no content becomes `null`, so the call it answers keeps its result), and validates it. A missing or empty file gives an empty list; an unreadable or invalid one gives an empty list with a warning, so a bad file never blocks a turn.

**Concurrent use.** A save runs in a worker thread while the loop keeps updating, and the web runner drives many sessions through one manager. One lock guards the cache, the modification times and the dirty set; saves of one conversation take turns, and a save clears the dirty flag only when the history it wrote is still the cached one, so an update that landed mid-save stays dirty and is written next.

**Compacting.** The processor runs inside `run_agent`, between the `PreCompact` and `PostCompact` hooks, and counts the system prompt against the threshold. Tier one runs on every turn. Tier two runs only when the list is over the message window or the token threshold. When only the message count is over, it is skipped if summarizing would free too small a share of the token budget to be worth a model call. `summarize_history` then:

1. splits the list with `split_history` into an old part and a kept tail;
2. writes the summary by continuing the conversation's last request on the conversation's model:
   - **Cache-preserving fork (preferred):** The runner keeps the last requests it sent; the one this history continues, by value, is re-sent with the compaction task as its last message, so the provider reads the conversation from cache and the summarizer sees every tool result whole. The history is compared in the copy from before this turn pruned fat results, then in the pruned one, because the request sent those results raw; a history one message past the request (the prompt that opened the turn) is forked whole too.
   - **Quoted-text fallback:** When no matching request exists in this process (loaded from disk, edited history, or switched model) — or when the provider refuses a fork (not on network outages) — the conversation is quoted as text (tool results clipped to 2,000 chars, other messages capped at a quarter of the budget, total within 90% of the trigger minus prompt) and summarized in one call or sequential chunks. A failed summary call leaves the history unchanged;
3. adds the memory block and a pointer to the verbatim archive to the summary text, all held under the summary cap (`LLM_SUMMARY_MAX_TOKEN_RATIO`) — the memory yields first when both cannot fit;
4. returns the restoration message, then the historical-opening marker, the first real user message, the kept tail rendered as text, and any still-unresolved tool call kept in native message form (orphaned tool results dropped from that native tail, same-role neighbours merged);
5. appends the replaced messages, word for word, to the verbatim archive, one markdown file per conversation under `<LLM_HISTORY_DIR>/verbatim/`. If that write fails, the summary is rebuilt without the pointer. The tail messages that step 4's render clipped join that section, message by message: the clip keeps 2,000 characters of a result, half from each end, and a result under `LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD` was never pruned to a spill file, so the archive is the only copy of its middle. Tail messages the render reproduced faithfully stay out.

The cut in step 1 is chosen by budget, not by count ([ADR-0080](../../adr/adr-0080.md)):

- The tail may fill `LLM_HISTORY_TAIL_BUDGET_RATIO` of the trigger threshold, and never more than `LLM_HISTORY_TAIL_MAX_TOKENS`.
- The cut lands on a turn boundary when one still keeps half of that budget.
- When the newest message alone overflows the budget, the split is retried at twice the ratio (never above 0.8).
- A tail is measured as the text it is sent as: `count_tail_tokens` renders it with the same clip step 4 applies. It does not use the provider's usage count on the newest response, which covers the whole history before it and so reports the unsplit list as the size of any suffix.
- The whole history is the one exception. At split zero nothing is rendered, so `count_history_tokens` counts its content instead; otherwise a tool-heavy history would "fit" a budget it overruns, and a compaction that summarized nothing would leave it whole.
- A counting subclass keeps its own counter, because the bisected scan declines to trust one.

**Saving.** `save` serializes and validates the list, writes a unique temporary file in the same directory (`tempfile.mkstemp`, so concurrent saves never share an inode), and `os.replace`s it over the live file.

- **Backups:** The final save of a turn may also write a timestamped backup under `<LLM_HISTORY_DIR>/backups/<conversation>/` (mid-turn checkpoints pass `write_backup=False`). On POSIX, that write traverses from the history root with `O_NOFOLLOW` directory descriptors and publishes the temp file via an exclusive hard link, refusing swapped symlinks and preventing same-second overwrites.
- **Session listing:** Backups stay separate from live transcripts so rotation never confuses a timestamped conversation name (like `standup-2026-11-20-09-00`) with a backup, and `search` reads only the root and `subagent/`. Legacy flat backups in the root stay readable as-is without auto-migration, and every root `.json` lists by its exact filename.

**Probing.** Every round boundary is measured and the measurement rides on the round's usage line: what the trigger would see (`count_tokens(history)` against the threshold less the system prompt, and the message window), how many model calls the turn has made, what the tool results older than twenty messages carry and what masking them would re-send, whether a deferred call is pending, and the wait since the previous round. Nothing acts on it. The processors run only before a turn's first round, so a tool-heavy turn can cross the threshold and stay past it; whether a mid-turn re-check pays depends on how many calls remain after the crossing, which these rows record.

**Cold-cache masking.** The history processor ends with one more step (`mask_cold_tool_results`, `src/zrb/llm/engine/summarizer/cold_cache_mask.py`). The gap is read from the newest model response's timestamp in the history as it arrived, before compaction can add a fresh summary message. When it reaches `LLM_COLD_CACHE_MASK_MINUTES` (default 20, `0` off), every tool result older than `MASK_AGE_MESSAGES` (20) and at least 256 tokens is written verbatim to the same `.tool-results` file the pruner uses and replaced by a bare `PRUNED TOOL RESULT (zrb):` header naming it. That header is what `is_condensed_result` already recognises, so the step is idempotent and composes with pruning. It skips a history that ends on pending tool calls, and a result it could not save. It does not run in the idle compaction job.

### Variations

| Case | Where it is decided | What is different |
| --- | --- | --- |
| Mid-turn checkpoint | the stream handler in `src/zrb/llm/engine/agent/run/event_stream.py` | Saved in the background whenever the list ends in a completed tool round; all checkpoints finish before the turn returns |
| The turn fails | `LLMTaskHistory.handle_run_error` | Closes dangling tool calls, appends an error note and a summary of the tools that ran |
| A context-length failure | `LLMTaskHistory.handle_run_error` | Saves the history as it was, with nothing appended |
| The user cancels | `LLMTaskHistory.save_cancelled_history` | Saves the live messages, closes dangling calls, adds an "interrupted" reply |
| `/compress` | `LLMTask`, before any agent is built | Runs `summarize_history` with `force=True`, even under the threshold |
| A quiet chat near its threshold | `MessageQueue.get_ready_or_idle`, then `compact_idle_history` | After `LLM_IDLE_COMPACTION_DELAY_MINUTES` with no turn, a history at `LLM_IDLE_COMPACTION_THRESHOLD_RATIO` of the threshold is compacted as a queued job, forking the last turn's request; recorded as `idle` |
| A turn opens after a long quiet gap | `create_summarizer_history_processor`, then `mask_cold_tool_results` | When the newest response is `LLM_COLD_CACHE_MASK_MINUTES` old, tool results beyond the newest 20 messages become pointers to their `.tool-results` files, since the provider's cache has lapsed and the history is re-read at full price |
| A `PreCompact` hook blocks | `run_agent` history preparation | Summarization is skipped; the emergency prune to the last message still runs if the list does not fit |
| A delegated sub-agent's transcript | `src/zrb/llm/contracts/util/subagent_session_naming.py` | Saved under `subagent/{agent}/` with no backup, and pruned by count — see [Sub-agents](../2-extension-surface/sub-agents.md) |
| An old auto-named conversation | `FileHistoryManager` on its first save | Deleted once it is older than `LLM_HISTORY_RETENTION`, whether it still has just its generated name or a `-topic` after it (see `LLM_AUTO_NAME_ENABLED`); a name someone chose is never pruned. The conversation's backup set goes with it, and a set whose live transcript was renamed or removed outside the manager is collected by the same cutoff once its newest backup is older. A verbatim archive that no saved history refers to is deleted by the same cutoff |

### Change it here

| To… | Open | Then run |
| --- | --- | --- |
| Change naming or what a failed turn saves | `src/zrb/llm/orchestration/task/history.py` | `test/llm/orchestration/task/test_history.py` |
| Change caching, file layout, backups or retention | `src/zrb/llm/capabilities/history_manager/file_history_manager/` | `test/llm/capabilities/history_manager/` |
| Change the cold-cache mask | `src/zrb/llm/engine/summarizer/cold_cache_mask.py` | `test/llm/engine/summarizer/test_cold_cache_mask.py` |
| Change when or how history is summarized | `src/zrb/llm/engine/summarizer/history_summarizer/summary_processor.py`, `src/zrb/llm/engine/summarizer/history_summarizer/summary_flow.py` | `test/llm/engine/summarizer/` |
| Change what a round boundary records, or decide a mid-turn trigger check | `src/zrb/llm/engine/agent/run/round_budget.py` | `test/llm/engine/agent/run/test_round_budget.py` |
| Change where the list may be cut | `src/zrb/llm/engine/summarizer/history_splitter.py` | `test/llm/engine/summarizer/` |
| Change the provider-boundary repair | `src/zrb/llm/engine/agent/run/history_utils.py` | `test/llm/engine/agent/run/` |
| Change what a partial run records | `src/zrb/llm/engine/agent/run/partial_run.py` | `test/llm/engine/agent/run/test_partial_run.py` |

## See Also

- [The LLM Turn](../1-spine/llm-turn.md) — the loop this history feeds
- [LLM History Sanitization](../../technical-specs/llm-history-sanitization.md) — the provider quirks the repair pipeline handles
- [LLM Memory](../../technical-specs/llm-memory.md) — what a first turn carries, and what a summary re-emits
- [LLM Notes Directory](../../technical-specs/llm-context.md) — the notes layout an older zrb left behind
- [Sub-agents](../2-extension-surface/sub-agents.md) — where delegated transcripts go

🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > History & Compaction
