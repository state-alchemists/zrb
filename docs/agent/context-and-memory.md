🔖 [Documentation Home](../README.md) > [Agent](README.md) > Context and Memory

# Context and Memory

How the agent keeps a long conversation inside the model's context window, what it remembers between sessions, and how you control, inspect or replace each part. Read it when a chat gets long, when you want the agent to remember (or forget) something, or when you build a task that needs its own compaction.

This page is the user view. Every setting is in [LLM Conversation Context](../configuration/llm-context.md). The storage format is in [LLM Memory](../technical-specs/llm-memory.md), and the internals in [History and Compaction](../architecture/3-peripheral-flow/history-and-compaction.md).

## Table of Contents

- [What does the agent keep, and for how long?](#what-does-the-agent-keep-and-for-how-long)
- [What happens when a conversation grows?](#what-happens-when-a-conversation-grows)
- [How do I control compaction?](#how-do-i-control-compaction)
- [How does long-term memory work?](#how-does-long-term-memory-work)
- [How do sessions and history work?](#how-do-sessions-and-history-work)
- [How do I undo what the agent did?](#how-do-i-undo-what-the-agent-did)
- [How do I see what the context costs?](#how-do-i-see-what-the-context-costs)
- [How do I add compaction to my own task?](#how-do-i-add-compaction-to-my-own-task)
- [Related](#related)

## What does the agent keep, and for how long?

| Layer | Holds | Lives | You control it with |
| --- | --- | --- | --- |
| **Context window** | The messages the model reads this turn | One request | Compaction (below) |
| **Conversation history** | Every message of a session, saved after each turn | `ZRB_LLM_HISTORY_DIR`, pruned after `ZRB_LLM_HISTORY_RETENTION` unless you named it | `/save`, `/load`, `/clear`, `--session` |
| **Verbatim archive** | Messages compaction replaced, word for word | `<ZRB_LLM_HISTORY_DIR>/verbatim/<session>.md` | Read it; it is append-only |
| **Long-term memory** | Facts, open loops, diary, weekly and yearly notes that outlive a session | `ZRB_LLM_NOTES_DIR` (memory store in `memory-v2/`) | `Remember`, `Forget`, `SearchMemory`, `ZRB_LLM_MEMORY_ENABLED` |
| **Todos and goal** | The session's checklist and completion contract | `~/.zrb/todos/<session>.json` | `/todo`, `/goal`, `TodoWrite`, `CreateGoal` |
| **File snapshots** | Your working directory before each turn | `ZRB_LLM_SNAPSHOT_DIR` | `/rewind` |

## What happens when a conversation grows?

Every round re-sends the whole conversation, so how large it may grow matters more than how often it is compressed. zrb acts in two tiers, both inside the one history-processor pass that runs before a turn's first model request:

| Tier | Trigger | Action |
| --- | --- | --- |
| **Message** | One tool result is too large | Keep its head and tail, and point to a file holding the rest verbatim. No model is asked, so the evidence cannot drift into a paraphrase |
| **Conversation** | The whole history is too large | Compress the older messages into a `<state_snapshot>` briefing, and keep the newest turns word for word |

- **The token trigger is the real one.** Compaction starts when total tokens cross the prompt budget (`LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD`: the smaller of 200,000 and 75% of the model's prompt budget). `LLM_HISTORY_SUMMARIZATION_WINDOW` (300 messages) is a backstop for conversations of many small messages. Past 200,000 tokens the extra history is paid for again on each following round.
- **The split is token-first.** zrb keeps the newest turns that fit 40% of the trigger threshold (`LLM_HISTORY_TAIL_BUDGET_RATIO`) and at most `LLM_HISTORY_TAIL_MAX_TOKENS` (12,000), whichever is smaller. The message window only caps that tail.
- **A turn boundary is preferred, at a price.** If reaching one would keep less than half the tail budget, the earliest safe split wins, so a single long tool loop is not summarized whole just to land on a user message. A cut may fall inside a tool loop, and a tool call is never separated from its return.
- **The archive keeps what was compressed.** Replaced messages are appended word for word to the verbatim file. zrb, never the summarizer, writes the paragraph that names its path, so the agent can read back what the summary dropped, and only when the write succeeded.
- **A summarizer that cannot be built leaves the history alone.** With no credentials, say, history passes through unsummarized.

To compress on demand, type `/compress` (or `/compact`). A chat that sits idle near its threshold is compacted before the provider's cache lapses ([Compacting a quiet chat](../configuration/llm-context.md#compacting-a-quiet-chat)).

## How do I control compaction?

| You want… | Do |
| --- | --- |
| Compact earlier or later | Tune the thresholds in [Summarization Thresholds](../configuration/llm-context.md#summarization-thresholds) |
| Compact right now | `/compress` |
| Stop a compaction from a hook | Return a block from a [`PreCompact` hook](hooks.md) |
| Use a different summarizer or different thresholds in your own task | [Add compaction to your own task](#how-do-i-add-compaction-to-my-own-task) |
| Scrub or prune the history in your own way | A [history processor](llm-tasks.md#history-processors) |
| Keep a tool result whole instead of pruned | Spill it and read it on demand: `ZRB_LLM_TOOL_SPILL_ENABLED` and the `ReadToolResult` tool ([Tools](tools.md#memory-history-and-overflow)) |

## How does long-term memory work?

Memory is a store of Markdown pages the agent writes and reads, so what it learns survives the session.

- **Pages.** `facts/`, `journal/days/`, `journal/weeks/`, `journal/years/`, `journal/sessions/` and `log/`, inside a git repository under `ZRB_LLM_MEMORY_DIR`. Every write is a commit, so git is the audit log and the undo button.
- **The agent's three tools.** `Remember` records or revises a durable fact, open loop, diary entry or handover. `Forget` retires a claim. `SearchMemory` reads facts, diary entries, weeks and logs. See [Tools](tools.md#memory-history-and-overflow).
- **A reviewer writes most of it.** A Stop hook reads completed turns in batches (`ZRB_LLM_MEMORY_REVIEWER_BATCH_TURNS`) with the small model and records what is durable. Its usual answer is "nothing". Other hooks close a finished week and recall a claim whose name a prompt contains.
- **The core is projected, not stored.** A session opens with the pinned claims and open loops, plus a short `## Recent` block, computed fresh on the first turn.
- **Scope follows your project.** It resolves from `ZRB_LLM_MEMORY_SCOPE`, a `.zrb-scope` file, `ZRB_LLM_MEMORY_WORKSPACE_ROOTS`, the git remote or the directory name.
- **One switch turns it all off.** `ZRB_LLM_MEMORY_ENABLED=off` (or `--memory false`) unregisters the three tools, stops the reviewer and the `<memory>` block, and leaves the store on disk untouched.
- **Browse it.** Point `ZRB_LLM_MEMORY_DIR` at an Obsidian vault subfolder to read memory as a graph.

How pages are laid out, and when a page reaches the prompt: [LLM Memory](../technical-specs/llm-memory.md). The knobs (caps, retention, reviewer, git): [Memory & Notes Storage](../configuration/llm-context.md#memory--notes-storage). An older layout that an earlier zrb left in `~/.zrb/llm-notes` is described in [LLM Notes Directory](../technical-specs/llm-context.md), and `zrb memory migrate` reads it.

## How do sessions and history work?

- **Name a session** with `--session <name>` at startup, `/save <name>` (copies the conversation and continues in the copy), or `/load <name>` (alias `/resume`). `/clear` (or `/new`) starts an empty session and leaves the old one saved.
- **Generated names are pruned, yours are not.** A conversation with a generated name (`bold-arch-1234`, or `bold-arch-1234-greetings` once auto-named by the small model) is deleted after `ZRB_LLM_HISTORY_RETENTION` (30 days). A name you chose is kept.
- **Search across sessions.** The `SearchTranscript` tool finds exchanges in every recorded conversation, sub-agent transcripts included.
- **Recall what you typed.** `↑` in the input box walks back through your earlier messages, across sessions ([Chat](chat.md#recall-and-queue-messages)).
- **Store history elsewhere.** Subclass `AnyHistoryManager` to keep it in a database or object store ([LLMChatTask API Reference → History Manager](llmchat-task-reference.md#history-manager)).
- **Sub-agents keep transcripts**, under `subagent/<agent-type>/` (`ZRB_LLM_SUBAGENT_HISTORY_RETAIN`), and `/load` re-registers saved ones as idle sessions you can message ([Sub-agents](sub-agents.md)).

## How do I undo what the agent did?

Before each turn zrb snapshots your working directory into a private git store, so `/rewind` can restore an earlier state of **both** the files and the conversation history:

- `/rewind` lists the snapshots, newest first.
- `/rewind <n>` restores snapshot `n`; `/rewind <sha>` restores by full or partial SHA.

It is on by default (`ZRB_LLM_REWIND_ENABLED`) and needs git on `PATH`. Limits (gitignored files, very large directories, files over 50 MB) and every setting are in [Rewind & Snapshots](../configuration/llm-context.md#rewind--snapshots). From Python, `LLMChatTask(enable_rewind=..., snapshot_dir=...)`.

## How do I see what the context costs?

- **`/usage [session|today|week|all]`** shows token spend, prompt-cache hits, cost where the model is priced, a breakdown by component, compaction, tool and memory statistics. The log is in `ZRB_LLM_USAGE_DIR`.
- **The status bar** shows the running count (`💸 1.5k in · 34 out`, plus cached tokens and the current context size when the provider reports them).
- **The turn trace** (`ZRB_LLM_TRACE_ENABLED=on`) writes one JSON line per hidden stage of a turn (model resolution, hooks, retries, pruning, compaction). See [Turn Trace](../configuration/llm-context.md#turn-trace).

## How do I add compaction to my own task?

`LLMChatTask` always appends zrb's summarizer after your own `history_processors`, so a chat built in code compresses like `zrb llm chat`. A bare `LLMTask` has no summarizer unless you add one:

```python
from zrb.llm.engine.summarizer import create_summarizer_history_processor

task.append_history_processor(
    create_summarizer_history_processor(
        message_token_threshold=8_000,         # summarize one tool result above this
        conversational_token_threshold=60_000, # compress the history above this
        summary_window=40,                     # cap on messages in the verbatim tail
    )
)
```

Every argument is optional and defaults to its `ZRB_LLM_*` setting. `limiter` defaults to the shared `llm_limiter`. `message_agent` and `conversational_agent` replace the two summarizer agents (by default they are built fresh each call, so a `/model` switch applies at once).

The building blocks are in `zrb.llm.engine.summarizer`, all `async` except `split_history`:

| Function | What it does |
| --- | --- |
| `summarize_history(messages, agent=None, summary_window=None, limiter=None, conversational_token_threshold=None, force=False)` | Replace older messages with one summary, keeping the newest that fit the tail token budget, capped at `summary_window`. `force=True` compresses even under the threshold, as `/compress` does |
| `summarize_messages(messages, agent=None, limiter=None, message_token_threshold=None, conversational_token_threshold=None)` | Summarize each tool result above `message_token_threshold`, leaving the rest |
| `split_history(messages, summary_window, limiter, conversational_token_threshold)` | Return `(to_summarize, to_keep)` without cutting a tool call from its return |
| `summarize_text_plain(text, agent, limiter, threshold)` and `summarize_long_text(...)` | Summarize any text. Long text is summarized in chunks, then consolidated |

Careful when you change this machinery: keep the last messages verbatim, keep each tool call paired with its return, and compare the history before and after on a real transcript. The contract is in [History and Compaction](../architecture/3-peripheral-flow/history-and-compaction.md) and [History Sanitization](../technical-specs/llm-history-sanitization.md).

## Related

- [LLM Conversation Context](../configuration/llm-context.md): every threshold, memory, history and rewind setting
- [LLM Memory](../technical-specs/llm-memory.md): how the store is laid out and when a page reaches the model
- [History and Compaction](../architecture/3-peripheral-flow/history-and-compaction.md): how compaction is built
- [Programming the Agent](llm-tasks.md): history processors, the general hook for rewriting history
- [Tools](tools.md): `Remember`, `Forget`, `SearchMemory`, `SearchTranscript`, `ReadToolResult`
- [Hooks](hooks.md): the memory reviewer and `PreCompact` are hooks
- [Chat](chat.md): `/compress`, `/save`, `/load`, `/usage`, `/rewind` in the TUI
- [Models](models.md): the small model that writes summaries and memory
- [Session Messaging](session-messaging.md): sessions that message each other
- [LLMTask API Reference](llm-task-reference.md) and [LLMChatTask API Reference](llmchat-task-reference.md): `history_manager`, `history_processors` and `conversation_name`
- [Built-in hooks](built-in-hooks.md): the hooks zrb ships and the settings that tune them

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Context and Memory
