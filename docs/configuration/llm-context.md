🔖 [Documentation Home](../README.md) > [Configuration](README.md) > [LLM Configuration](llm-config.md) > Context

# LLM Conversation Context

How long conversations are summarized, what the memory store keeps across sessions, and how `/rewind` snapshots your files.

## Table of Contents

- [Summarization Thresholds](#summarization-thresholds)
  - [The knobs](#the-knobs)
  - [Why the tail is smaller than the ratio it was given](#why-the-tail-is-smaller-than-the-ratio-it-was-given)
  - [Compacting a quiet chat](#compacting-a-quiet-chat)
  - [The archive](#the-archive)
  - [The summary itself](#the-summary-itself)
  - [Other oversized content](#other-oversized-content)
  - [Round cost, the batch tool call nudge, and the round meter](#round-cost-the-batch-tool-call-nudge-and-the-round-meter)
- [Memory & Notes Storage](#memory--notes-storage)
- [Turn Trace](#turn-trace)
- [Rewind & Snapshots](#rewind--snapshots)
  - [Python API](#python-api)
  - [`/rewind` commands](#rewind-commands)
- [Related](#related)

---

## Summarization Thresholds

Zrb summarizes in the background when history or a single message grows too large, so a long conversation keeps going instead of failing against the model's context window. Three things happen, in this order:

1. **A message too big is pruned on its own.** An oversized tool result keeps a token-budgeted head and tail; the middle is replaced by a marker and the path to a file holding the output verbatim. No model rewrites it, so the evidence cannot drift into a paraphrase before the compaction step sees it.
2. **A conversation over the threshold is compacted.** The older part is replaced by a briefing — where the work stands, what was in flight, what comes next, the decisions and the landmines — and whatever a resumed agent needs beyond prose is carried over beside it.
3. **What was replaced is archived.** Every replaced message is written word for word to a file, append-only, and the summary names that file, so detail dropped from context is still readable later.

A compacted history is therefore not just a summary. This is what the next turn loads:

```mermaid
flowchart TD
    Hist[History over the threshold] --> Cut[Split on the tail budget]
    Cut -->|older messages| Sum[Briefing summary]
    Cut -->|opening user message| Open[Kept word for word, labelled historical]
    Cut -->|recent messages| Tail[Kept as rendered text]
    Cut -->|pending tool call| Pend[Kept native and resumable]
    Sum -.->|also written in full| Arch[(Verbatim archive)]
    Sum --> Next[The list the next turn loads]
    Open --> Next
    Tail --> Next
    Pend --> Next
```

Two details of that picture are easy to miss. The recent tail is rendered back into the request as text rather than resent as separate structured messages, and each tool result inside it is cut to 2,000 characters with the omitted count stated in its place — the tail is a handover, not evidence. A tool call still waiting for its result is the exception, kept as a real call so it can be resumed rather than flattened away. The opening kept from the start of the session is labelled historical, so it is read for its goal and never mistaken for the newest request.

### The knobs

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD` | Token count triggering full history summarization. Left unset, it is recomputed on every request from the run's actual model (`/model` included): 75% of the model's known context window, or of `MAX_TOKEN_PER_REQUEST` for a model zrb doesn't recognize, and never more than `200000` however large that window is. Set explicitly — its own env var, or `DEFAULT_LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD` in `zrb_init.py` — it is a fixed value instead | The smaller of `200000` and 75% of the effective context window |
| `ZRB_LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD` | Token budget for one tool result before it is pruned to a head, a tail and a pointer to the verbatim file | `8000` |
| `ZRB_LLM_HISTORY_SUMMARIZATION_WINDOW` | Message-count backstop for compaction: triggers compaction if history exceeds this many messages and caps the token-budgeted verbatim tail at this many messages (the tail itself is sized by `ZRB_LLM_HISTORY_TAIL_BUDGET_RATIO` and `ZRB_LLM_HISTORY_TAIL_MAX_TOKENS`) | `300` |
| `ZRB_LLM_HISTORY_TAIL_BUDGET_RATIO` | Share of the summarization threshold the verbatim tail may fill (further capped by `ZRB_LLM_HISTORY_TAIL_MAX_TOKENS` and `ZRB_LLM_HISTORY_SUMMARIZATION_WINDOW`). The newest messages that fit it are kept instead of summarized. It is a budget, not a target: the splitter usually keeps less. Values outside `0.05`–`0.8` are clamped | `0.4` |
| `ZRB_LLM_HISTORY_TAIL_MAX_TOKENS` | Absolute ceiling on the verbatim tail, in tokens, applied on top of the ratio: whichever is smaller wins, including on the retry that fires when the newest message alone overflows. `0` leaves the ratio in charge | `12000` |
| `ZRB_LLM_SUMMARY_MAX_TOKEN_RATIO` | Share of the summarization threshold one summary may fill; a summary over it is shortened before it replaces the history. `0` disables the cap | `0.05` |
| `ZRB_LLM_IDLE_COMPACTION_DELAY_MINUTES` | Minutes a chat must sit quiet after a turn before a history near the threshold is compacted while nobody waits; see [Compacting a quiet chat](#compacting-a-quiet-chat). `0` turns it off | `15` |
| `ZRB_LLM_IDLE_COMPACTION_THRESHOLD_RATIO` | Share of the summarization threshold a quiet history must reach to be compacted then. `0` compacts on every quiet spell; `1` only a history the next turn would compact anyway. Values outside `0`–`1` are clamped | `0.7` |
| `ZRB_LLM_COLD_CACHE_MASK_MINUTES` | Minutes since the previous model response after which the next turn treats the provider's prefix cache as lapsed and masks the tool results older than the newest 20 messages; see [Masking old tool results after a long gap](#masking-old-tool-results-after-a-long-gap). `0` turns it off | `20` |

A tool result over `ZRB_LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD` keeps the first 75% and last 12.5% of the remaining budget, inserting `[... N tokens pruned ...]` in the middle. The threshold covers the marker, pointer, and separators (with a floor of at least 64 tokens and the measured marker/pointer size so paths are never truncated).

The replacement's first line reports the original size and the verbatim copy path under `<LLM_HISTORY_DIR>/verbatim/<conversation>.tool-results/` (or states if saving failed). That directory is pruned once no transcript references it, and the threshold stays fixed rather than scaling with the compaction trigger so large results shrink well before full compaction.

Compaction has two halves, and each is bounded differently. The summary is bounded by `ZRB_LLM_SUMMARY_MAX_TOKEN_RATIO`; the kept tail by `ZRB_LLM_HISTORY_TAIL_BUDGET_RATIO`, held under `ZRB_LLM_HISTORY_TAIL_MAX_TOKENS`, whichever of the two is smaller. The ratio on its own would allow 80,000 tokens of tail on the default 200,000-token trigger — nearly half of it, re-read on every later turn — which is what the ceiling is there to prevent: at its default 12,000 the ceiling is what binds, not the ratio. The summary's share on the same trigger is 10,000.

### Why the tail is smaller than the ratio it was given

The ratio is a budget, not a target, and the tail usually comes in under it, for three reasons worth knowing before you change the number:

- **It prefers a turn boundary.** The splitter walks back from the newest message to the earliest point that fits, and prefers a user message when that boundary still keeps at least half the budget. A budget of 0.3 and one of 0.4 can therefore produce the very same tail, because the boundary binds first.
- **The message window caps the count.** `ZRB_LLM_HISTORY_SUMMARIZATION_WINDOW` stops the tail at 300 messages regardless of tokens, which is what bounds a long session of small messages.
- **If nothing fits, the retry follows the ratio.** When even the newest message alone is bigger than the budget — one huge tool result, say — the splitter retries at twice the ratio, capped at 0.8. That retry is the only case where the tail can exceed your setting, and never by more than that factor. Only when neither budget fits is nothing kept.

Lowering the ratio makes compaction more lossy by design: the tail exists to carry recency, so a smaller tail means more of the recent conversation reaches the next request only as summary. Counting follows `ZRB_TIKTOKEN_ENABLED`; the default `char/4` estimate runs about a tenth low against a real tokenizer on code- and path-heavy text, so treat these numbers as a budget rather than a bill. The count the banner reports for the kept tail is the size of the text that tail is sent as — each tool result inside it already clipped to 2,000 characters — not the size of the unclipped messages and not the size of the history it was cut from, so a tail the banner calls 12,000 tokens weighs 12,000 in the next request, to within the few tokens of the turn that carries it.

### Compacting a quiet chat

The threshold is checked at the start of a turn, and after a break that is the worst moment to compact: the provider's prefix cache has lapsed — about 20 quiet minutes on the providers measured — so the turn re-reads the whole history at full price, and the summary is paid for on top of it. A chat that has sat quiet for `ZRB_LLM_IDLE_COMPACTION_DELAY_MINUTES` with a history of at least `ZRB_LLM_IDLE_COMPACTION_THRESHOLD_RATIO` of the threshold is compacted then instead. The summary forks the last turn's request, as a compaction at a turn's start does, so it reads the conversation while it is still cached, and the turn you come back to opens on the compacted history.

- **Only a history near the threshold.** A compaction costs a summary and the detail it drops. A history at 70% of the threshold was going to pay that within a turn or two; a small one would pay it for nothing, and is left alone.
- **Once per quiet spell.** It fires once after a turn ends and not again until another turn has run, and never before the first turn of the process: a history loaded from disk has no request here to fork, so its summary would read it at full price.
- **It waits its turn.** It runs as a queued job, after any turn and never beside one. A message you type while it runs waits behind it; `Esc` cancels it and leaves the history as it was.
- **It is recorded as `idle`.** `/usage` lists it among the compaction fires with the history it saw and the gate it passed.

This only moves a compaction that was coming anyway to a cheaper moment; `/compress` and the threshold work as usual.

### Masking old tool results after a long gap

A turn that opens after the provider's cache has lapsed re-reads the whole history at full price, and the tool results older than the newest 20 messages are most of its weight: a median ~58k tokens of a ~122k history on the logs this was measured on. When the previous model response is `ZRB_LLM_COLD_CACHE_MASK_MINUTES` or more behind (default 20), the turn replaces each such result with a short pointer before the request is sent.

- **The pointer is the pruner's.** The result's full text is written to the conversation's `.tool-results` directory, the same file an over-budget result gets, and the placeholder opens with the same `PRUNED TOOL RESULT (zrb):` header naming it, so the model can open the file and the result is never pruned or masked a second time.
- **Only old, large, saved results.** The newest 20 messages are never touched, nor is a history that ends on tool calls still waiting for their results; a result under 256 tokens stays as it is, and so does one whose file could not be written. Tool-call ids and pairing are unchanged.
- **After compaction, not instead of it.** A summary is still written from the full text. The gap is read from the history as it arrived, so a compaction in between does not hide it, and whatever it left of the old part is masked the same way. The idle compaction at `ZRB_LLM_IDLE_COMPACTION_DELAY_MINUTES` does not mask: the cache is often still warm at 15 minutes, and a rewrite then would throw a warm prefix away.
- **Visible.** The turn prints and logs how many results were masked and the tokens freed, and the next usage line's `tool_tokens` shows the old results gone.

### The archive

What a summary replaces is also written word for word, append-only, to `<history dir>/verbatim/<session>.md` — the history directory the conversation is actually stored in, `ZRB_LLM_HISTORY_DIR` unless a custom history manager says otherwise — and, if the archive write succeeds, the summary names that file so the agent can read back the detail it dropped. The two go together in both directions: when the cap has room for the summary but not for that paragraph, nothing is written, because a file no summary names is one the cleanup may delete while it is still the only copy. The archive holds the history as the conversation held it, before oversized tool results were reduced to summaries, so a tool's output remains available after compaction.

An archive is pruned, with its lock sidecar, only once **no history refers to it**: no transcript anywhere in the history tree — the conversation's own file, a backup of it, or a delegated sub-agent's transcript under `subagent/<agent-type>/` — carries its pointer, and it is older than `ZRB_LLM_HISTORY_RETENTION` (so an archive written just before its history is saved is never mistaken for an orphan, and `0` keeps every archive). Sub-agent transcripts are searched because they point at the same shared `verbatim/` directory. That keeps the directory bounded without leaving a summary pointing at text that is gone. Archives may still contain sensitive text: protect access to the history directory and back it up as needed.

A directory written before these permissions existed is narrowed **once**, on first use, with a marker (`<dir>.owner-only`) beside it so later runs leave it alone — a mode you change back after that stays as you set it. This applies to both the history directory and the memory store.

### The summary itself

The summary reaches the next model as a fenced block opening with `# SYSTEM: Automated Context Restoration`, explicitly marked as derived data rather than user text and closed with an end marker (needed because role alternation merges it into the next user turn).

Its total rendered size — framing, snapshot, memory block, and archive pointer — is bounded by `ZRB_LLM_SUMMARY_MAX_TOKEN_RATIO` (default `0.05`, or 10,000 tokens on the 200,000-token trigger, with a 1,000-token floor). An oversized block is shortened up to twice and then cut from its least durable sections while keeping the closing tag; if framing alone fills the cap, the snapshot is dropped with a warning naming the setting to raise, and an empty summary leaves history unchanged.

### Other oversized content

The same mechanism keeps one large repo or file read from blowing the context window; like the conversation thresholds above, each of these is clamped to a fraction of the smaller of `MAX_TOKEN_PER_MINUTE` and `MAX_TOKEN_PER_REQUEST` (75% for those two, 40% here):

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_REPO_ANALYSIS_EXTRACTION_TOKEN_THRESHOLD` | Token count above which repo-analysis content is extracted in chunks | 40% of `MAX_TOKEN_PER_REQUEST` |
| `ZRB_LLM_REPO_ANALYSIS_SUMMARIZATION_TOKEN_THRESHOLD` | Token count triggering summarization of repo-analysis results | 40% of `MAX_TOKEN_PER_REQUEST` |
| `ZRB_LLM_FILE_ANALYSIS_TOKEN_THRESHOLD` | Token count above which a single file's analysis is summarized | 40% of `MAX_TOKEN_PER_REQUEST` |

### Round cost, the batch tool call nudge, and the round meter

Every round re-sends the whole conversation, so a turn that issues sixty tool calls one at a time pays for its context sixty times: an agentic turn's input grows with rounds × history size, not with the output it produces. A response may carry several calls at once, and independent ones are cheaper together — that is the one lever that needs no threshold change.

The prompt asks the model to batch; when that is ignored, zrb injects one reminder, controlled by `ZRB_LLM_BATCH_TOOL_CALL_NUDGE_ENABLED` (on by default). Three consecutive rounds that each carried a single lookup call — `Read`, `Grep`, `Glob`, `LS` or a read-only `Shell` command, in any mix — on *different* arguments is what it counts, and the reminder says why in one line — this is the whole text, so a transcript carrying it can be recognised:

```text
[SYSTEM SUGGESTION]: batching — the last 3 rounds each carried one `Read` call on different arguments. If those calls did not depend on each other's results, put them in one response: each extra round re-sends the whole conversation.
```

A streak that mixed the tools names none of them: the same sentence reads `…each carried a single lookup on different arguments.` The tool is part of what was asked, so `Grep x` after `Glob x` counts as two lookups, while the same tool on the same arguments is one lookup repeated and is not counted.

A `Shell` call counts only when every piece of its command line merely reads: `git status`/`log`/`diff`/`show`, `ls`, `cat`, `head`, `tail`, `wc`, `rg`/`grep`, `find` with listing predicates, `sed` as a filter, `pwd`, `which`, `gh pr view`, and the like, alone or joined by `&&`, `;` or `|`. A leading `cd dir &&` is ignored, but a standalone `cd` is not read-only: it changes the directory the next calls depend on. The classifier is an allowlist at every level: a command that is not named is not read-only, and neither is a named command with an option that is not named. So each git read subcommand has its own small set of options (`diff -o`, `--output`, `--ext-diff`, `grep -O` and `git -c ...` are out), `gh api` passes only as a GET with no `-f`/`-F`/`--field`/`--raw-field`/`--input` (also when glued, as in `-XPOST` or `--method=POST`), `gh` verbs other than `view`/`list`/`status`/`diff`/`checks` are out, `find` accepts listing predicates only (no `-exec`, `-delete`, `-fprint`), and `date` (setting the time), `hostname NAME`, `sort -o`, `uniq IN OUT` and `rg --pre` are out. `xargs`, `env`, `awk`, `tee` and `sh -c` are not on any list. A redirect to a file (`>`, `>>`), a substitution, a background `&`, a subshell, `git` writes (`add`, `commit`, `checkout`, `push`, `branch NAME`, ...), `rm`, `sed -i` or a `sed` script with an `e`, `w` or `r` command or flag (or one it cannot parse), a call outside the sandbox or in a non-POSIX shell all make it not read-only. The classifier is `is_read_only_shell` in `src/zrb/llm/capabilities/tool_call/read_only_command.py`, with one module per family beside it (`read_only_git.py`, `read_only_gh.py`, `read_only_find.py`, `read_only_sed.py`) on a shared option scanner (`read_only_options.py`); it reuses the read-only allowlist of the auto-approve policy and, unlike it, trusts git's read subcommands, because a wrong answer here costs one reminder rather than an unapproved run. When the streak is all `Shell` the reminder reads ``…each carried one read-only `Shell` call on different arguments.`` A read-only command can feed the next one (`ls` then `cat` of what it listed), which is why the reminder is conditional ("If those calls did not depend on each other's results") rather than a rule.

`Write`, `Edit` and any other `Shell` command — builds, test runs, anything that writes — are never counted: there the next call usually depends on what the previous one printed, so batching them would be wrong. The reminder is said at most once per user turn: a turn that keeps issuing one lookup per round after being told stays silent for the rest of that turn, and a turn that begins after it is told again. The turn is the boundary, so an hour later, a new topic, or a conversation resumed after a compaction hears the rule afresh. It reaches sub-agents too, since a delegated run pays the same price.

The nudge is a history processor, so it runs before a turn's first round and never inside the rounds that follow: a turn that has already made twenty calls has never been told what the twenty-first costs. `ZRB_LLM_ROUND_METER_AFTER_REQUESTS` (20 by default) closes that gap. Once a turn has made that many requests, every request after them carries one line — where the turn has got to, what the request re-sends, and the same rule:

```text
[SYSTEM SUGGESTION]: round cost — request 21 of this turn. It re-sends about 137k tokens of conversation, and every further round re-sends them again. Calls that do not depend on each other belong in one response.
```

The note is appended to the request and never written to the history: the screen, the saved conversation and what the next turn reads are unchanged, and the number is counted again from the history each time rather than remembered. It rides as one more part of the last request, after the prefix a provider can cache, so a long turn does not lose its cache to the reminder, and it is added before the request is paced, so the per-minute budget pays for it too. Only the first send of a turn resumed after an approval can carry a note and still be fitted, and the fit keeps 64 tokens back for that case. The default threshold of 20 requests keeps ordinary turns quiet while surfacing round cost on long tool-calling loops where re-sent context dominates input spend. `0` switches it off.

`/usage` reports the shape beside the totals: **tool calls per round**. A window of several rounds averaging one call per round was issuing lookups serially; the same calls issued two or three to a response would have cost a fraction of the input tokens. A call here is a tool-call part the model wrote — a call that failed or was retried counts, and the output call that carries the answer does not — so the total in the footer and the per-tool table describe the same thing.

The tokens have a shape too. On the round that opens a turn, `/usage` counts what the request was made of — the system prompt, the fitted history, and your own message — and prints that split beside the provider's own input for the same request. Both are shown because they answer different questions: the split says whether the history is the weight or the instructions are, and the gap between them says how much framing the provider adds over a local count. Tool definitions are not in the split, because their weight is a constant of the configuration rather than of the turn, and it moves with the number of visible tools rather than with their prose ([ADR-0127](../adr/adr-0127.md)).

The same arithmetic is what `/usage`'s one forward-looking line measures. A conversation left idle past the provider's prompt-cache lifetime re-sends its whole history as fresh input on the next turn, whereas starting a fresh session pays only the initial system prompt (typically 18–24k tokens). When the history holds more than [`ZRB_LLM_UI_USAGE_RESUME_HISTORY_TOKENS`](llm-limits.md#usage-resume-line) and its newest message is older than `ZRB_LLM_UI_USAGE_RESUME_GAP_SECONDS`, `/usage` prints what each choice costs next.

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_BATCH_TOOL_CALL_NUDGE_ENABLED` | Remind the model, once per user turn, that three consecutive rounds each carried a single lookup call — `Read`, `Grep`, `Glob`, `LS` or a read-only `Shell` command, in any mix — on different arguments. `off` leaves the conversation untouched: the reminder is never injected. It is withheld too for a model whose `supports_parallel_tool_calls` is `False` | `on` |
| `ZRB_LLM_ROUND_METER_AFTER_REQUESTS` | How many requests a turn may make before each further request carries the round-cost note: the request's number, the tokens it re-sends, and that independent calls belong in one response. The note rides the request and never the history. `0` switches it off, and it is withheld for a model whose `supports_parallel_tool_calls` is `False` | `20` |

Neither the reminder nor the round-cost note is sent to a model on zrb's parallel-call deny-list (`supports_parallel_tool_calls` is `False`): the System Context already tells such a model to issue exactly one call per response, and either one arguing the other way would cost it both calls in the round. An unrecognised model is treated as able, since the list names only models known to malform.

## Memory & Notes Storage

How the store works — its files, what reaches the model and when — is explained once, in [LLM Memory](../technical-specs/llm-memory.md). This section lists the knobs.

The journal's fourteen `ZRB_LLM_JOURNAL_*` settings are retired. A start that still sets one names it and what to set instead, from the list in `src/zrb/config/retired.py`: the directory became `ZRB_LLM_NOTES_DIR`, the git backing and the judge became `ZRB_LLM_MEMORY_GIT_ENABLED` and `ZRB_LLM_MEMORY_REVIEWER_ENABLED`, the lock timeout became `ZRB_LLM_MEMORY_LOCK_TIMEOUT`, and the rest controlled a system that no longer exists.

> **Note on White-labeling:** the `ZRB_` prefix and the `~/.zrb/` paths below are the stock build's. A white-labeled build reads its own `<PREFIX>_LLM_…` variables and puts the notes directory under its root group name (`~/.<ROOT_GROUP_NAME>/llm-notes/`, e.g. `~/.acme/llm-notes/`). See [White-labeling](../operations/white-labeling.md).

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_MEMORY_ENABLED` | The privacy switch, not a choice between stores. `off` unregisters `SearchMemory`, `Remember` and `Forget`, suppresses the `<memory>` block and the reviewer, and leaves the store untouched on disk — the session neither reads nor writes a memory, and nothing takes its place | `on` |
| `ZRB_LLM_NOTES_DIR` | The notes directory: the store lives inside it as `memory-v2` (leaving `memory-v1` untouched beside it for instant rollback), and it is what `zrb memory migrate` reads. One directory to back up. `.version` and `.version-v2` at its root record completed migrations | `~/.zrb/llm-notes/` |
| `ZRB_LLM_MEMORY_DIR` | The memory-v2 store: `facts/`, `journal/{days,weeks,years,sessions}/`, `log/` and a git repository. Point it at an Obsidian vault subfolder to browse memory as a graph. The version segment keeps older installs reading `memory-v1` safely and makes rollback instant | `<ZRB_LLM_NOTES_DIR>/memory-v2` |
| `ZRB_LLM_MEMORY_CORE_MAX_CHARS` | Characters of the runtime-projected memory core — the pinned claims and open loops injected on a conversation's first turn (computed dynamically on each turn, never persisted to a shared `core.md`). The cap is enforced by refusal, not truncation: a pin that does not fit fails and names the deficit. `0` means no pins fit | `4000` |
| `ZRB_LLM_MEMORY_DIARY_MAX_CHARS` | Characters of one diary entry's body. A day grows as it goes on and `Remember(body_mode='a')` appends to it, so this is page size, not a conversation budget: a body is never injected, so raising it costs nothing until someone reads the day. A write is refused above it, and the refusal names the whole the body would become | `40000` |
| `ZRB_LLM_MEMORY_DIARY_COMPACT_AT` | Characters at which a diary page is compacted rather than grown. Past it an append is refused, and a rewrite must land below it — from a page past it because a compaction has to free something, from a page under it because growth is an append's job: a page that is only ever rewritten to fit its cap lands on the ceiling with no room for the next paragraph, so the writer that arrives next is the one refused. Clamped to `ZRB_LLM_MEMORY_DIARY_MAX_CHARS` | `24000` |
| `ZRB_LLM_MEMORY_HANDOVER_MAX_CHARS` | Characters of a diary entry's handover: the state of play for the next session, replaced rather than appended. It is read back on a conversation's first turn, inside the `## Recent` cap, so it is a context budget as well as a page | `700` |
| `ZRB_LLM_MEMORY_RECENT_MAX_CHARS` | Characters of the `## Recent` block injected beside the core: the year/week notes, the newest handover, today's diary claim, the last day written and the last few log lines — in that order, which is also the eviction order, so the log tail is what the cap cuts first. Whole lines only. Each day line ends with the file that holds the day and the size of its body (`[journal/days/2026-11-15.md, body 1240 chars]`), because a body is never injected and the path is what makes it readable | `1600` |
| `ZRB_LLM_MEMORY_RECENT_LOG_LINES` | Log lines `## Recent` carries, today's first and yesterday's when today is short. `0` drops them and keeps the handover | `4` |
| `ZRB_LLM_MEMORY_REVIEWER_ENABLED` | The background reviewer that reads each completed turn and writes what is durable. Its normal answer is "nothing", so it costs one small-model run per `ZRB_LLM_MEMORY_REVIEWER_BATCH_TURNS` turns that recorded nothing. `off` leaves writing to the agent's own `Remember` calls | `on` |
| `ZRB_LLM_MEMORY_REVIEW_REPLAY_SECONDS` | Seconds an interactive chat spends, as it starts, reviewing the turns earlier conversations left queued (a quit does not wait for its review), before its first prompt. What it cannot finish stays queued for the next start. See [Batching the reviewer](../agent/built-in-hooks.md#batching-the-reviewer) | `60` |
| `ZRB_LLM_MEMORY_REVIEWER_BATCH_TURNS` | Completed turns the reviewer reads in one run. A run's prompt, tool rounds and reasoning cost the same whatever the turn held, so three turns read together pay them once. Turns wait on disk until this many are pending, and are also reviewed when the history is compacted, when the chat sits quiet (`ZRB_LLM_IDLE_COMPACTION_DELAY_MINUTES`) and when the chat quits (the web chat does both per conversation); a killed process leaves them queued for the next one. `1` reviews every turn on its own. See [Batching the reviewer](../agent/built-in-hooks.md#batching-the-reviewer) | `3` |
| `ZRB_LLM_MEMORY_GIT_ENABLED` | Commit every memory write, so git is the audit log and the undo button. A commit that fails never fails the write | `on` |
| `ZRB_LLM_MEMORY_LOG_RETENTION_DAYS` | Days of `log/` kept. `0` keeps every log day; a positive value deletes a day's log once it is older than that, which is the one destructive operation memory has. Facts and diary entries are never pruned | `0` |
| `ZRB_LLM_MEMORY_RECEIPT_RETENTION_DAYS` | Days of `journal/sessions/` kept. `3` keeps the last three days of consolidated session receipts; `0` keeps every receipt. Only a `status: consolidated` receipt is deleted — one whose turns still wait for a review is never pruned, however old | `3` |
| `ZRB_LLM_MEMORY_LOCK_TIMEOUT` | Seconds a memory write waits for another writer before failing. The lock is taken before the file is read, so two writers on one subject cannot drop each other's revision | `30` |
| `ZRB_LLM_MEMORY_SCOPE` | Explicit hierarchical memory scope for this session (e.g. `work/acme/payments` or `*` for global only). Empty auto-resolves from `.zrb-scope`, `ZRB_LLM_MEMORY_WORKSPACE_ROOTS`, git remote, or directory basename | empty |
| `ZRB_LLM_MEMORY_WORKSPACE_ROOTS` | Comma-separated workspace root directories used to infer hierarchical memory scopes from relative paths (e.g. `~/workspace,~/work`) | empty |
| `ZRB_LLM_MEMORY_TOOL_GUARD_ENABLED` | One-time `PreToolUse` soft-gate (`memory-cue-guard`) for mutating tools (`Edit`, `Write`, `RM`, `MV`, `Shell`, etc.). When on, a mutating call touching an unshown `closed_set` cue pauses once so the model sees the constraint before changing state, marks the claim shown, and lets an immediate retry proceed | `on` |
| `ZRB_LLM_FINISH_NUDGE_ENABLED` | Built-in finish-nudge Stop hook. A judge continues the turn's last request on the turn's model, reading the conversation from the provider's cache with every tool result whole, and extends the turn once when the job is not finished. It reads no phrases, so the language the turn was written in does not change what it catches. Three verdicts: `done` and `not-mine` leave the turn alone, `unfinished` blocks it once, naming the missing step. Before the judge, free checks name an unread finished background command, an open todo, or a claim of verification with no tool call behind it, and block the turn once on their own. A turn takes at most one nudge from the checks and one from the judge, and a sub-agent's run is skipped. On by default: a turn that announces the work instead of doing it is the failure the prompt alone does not prevent. Costs one judge run per turn | `on` |
| `ZRB_LLM_FINISH_NUDGE_TIMEOUT` | Seconds the judge may take. On timeout the judge (and its model request) is cancelled and the turn ends unjudged rather than waiting | `45` |
| `ZRB_LLM_FINISH_NUDGE_MAX_TRACKED_TURNS` | Turns whose nudge the gate remembers at once. A turn that ends mid-continuation never clears its own entry, so the oldest past this are dropped, and a dropped turn that comes back can be nudged again | `64` |
| `ZRB_LLM_HISTORY_DIR` | Conversation history directory | `~/.zrb/llm-history/` |
| `ZRB_LLM_HISTORY_RETENTION` | How long a conversation with a generated name (like `bold-arch-1234`, or `bold-arch-1234-greetings` once auto-named) is kept after its last save, backups included (`30d`, `2w`, …; `0` = keep all). A conversation you named — with `/save` or your own session name — is never pruned, unless the name you typed itself starts with a generated name such as `bold-arch-1234-`, which retention reads as an auto-named one. Pruned on the first save of each session | `30d` |
| `ZRB_LLM_AUTO_NAME_ENABLED` | Rename a conversation that still has its generated name, after its first message, to `<generated-name>-<topic>` (e.g. `bold-arch-1234-greetings`) using the small model. A name you chose is never renamed. Sub-agent transcripts and live sessions keep the generated name as their key, and each new sub-agent gets a topic title in the picker | `on` |
| `ZRB_LLM_AUTO_NAME_MODEL` | Model that names a conversation. Empty uses the small model (`ZRB_LLM_SMALL_MODEL`, else the main model) | empty |
| `ZRB_LLM_HISTORY_BACKUP_RETAIN` | Number of timestamped history backups to keep per conversation (`-1` = keep all, `0` = disable) | `3` |
| `ZRB_LLM_ARCHIVE_LOCK_TIMEOUT` | Seconds a verbatim archive append waits for another writer, so a rollback truncates only its own bytes. On timeout nothing is written and the summary carries no pointer (`0` = fail at once) | `30` |
| `ZRB_LLM_AGENT_MESSAGE_LIMIT` | Max messages the main agent and one delegated sub-agent may send each other (both directions together) before `SendMessageToSubagent` / `SendMessageToParent` refuse, so two agents cannot answer each other forever. Human messages do not count | `20` |
| `ZRB_LLM_SUBAGENT_HISTORY_RETAIN` | Max sub-agent transcripts kept across all agent types (`-1` = keep all); oldest pruned on each new delegation. Transcripts live under `ZRB_LLM_HISTORY_DIR/subagent/<agent-type>/` | `50` |
| `ZRB_LLM_USAGE_DIR` | Directory of the local usage log behind `/usage`: `usage-YYYY-MM.jsonl`, one line per completed run and one per compaction (token, request and tool-call counts, duration, the component that spent them and, for a hook, which hook, and cost where the model is priced), and beside it `request-YYYY-MM.jsonl`, one line per model request (its own tokens, why it was sent, a digest of the messages it sent, and where its prompt stopped repeating the previous request: a message index and part kinds, whether the instructions changed, and tool names). Numbers, names and that digest only — a tool's name, a hook's name — and never prompt text, tool arguments, file paths or file content. `/usage` reads the first file; the two join on the turn id both carry | `~/.zrb/llm-usage/` |
| `ZRB_LLM_TRACE_ENABLED` | Write the turn trace, `trace-YYYY-MM.jsonl`, beside the usage log: one line per hidden stage of a turn. Off writes and measures nothing. See [Turn Trace](#turn-trace) | `off` |
| `ZRB_LLM_SESSION_MESSAGE_DIR` | Directory where chat sessions leave messages for each other (`inbox/<conversation>/`, one file per message) and where each running terminal chat keeps its presence record (`presence/<conversation>/<pid>.json`), and where `/save` leaves a forward from the conversation it left to the saved one (`forward/<conversation>.json`), so messages to the old name reach the new session. Sessions reach each other only if they share it. See [ADR-0183](../adr/adr-0183.md), [ADR-0188](../adr/adr-0188.md) | `~/.zrb/llm-session-message/` |
| `ZRB_LLM_PREVIOUS_MESSAGE_HISTORY_DIR` | Directory of the cross-session history of submitted messages that `↑`/`↓` recall in the chat input box | `~/.zrb/llm-previous-message-history/` |
| `ZRB_LLM_PREVIOUS_MESSAGE_HISTORY_MAX_ENTRIES` | Most messages that history keeps; oldest dropped first (`0` = keep all) | `1000` |

## Turn Trace

A turn does more than the answer shows: the model name passes through a getter chain, hooks fire unseen, a failed request is retried on a rewritten history, a tool result is pruned, a compaction replaces the history. `ZRB_LLM_TRACE_ENABLED=on` writes one JSON line per such stage to `trace-YYYY-MM.jsonl` in `ZRB_LLM_USAGE_DIR`, the month file convention of the usage and request logs. Off (the default) nothing is written and nothing is measured; a trace that cannot be written is dropped and never fails the turn.

Every line has `timestamp`, `session`, `turn`, `component` and `stage`, then the stage's own fields. `turn` is the id the turn's rows in `request-YYYY-MM.jsonl` carry, so the two join on it. Lines hold names, counts and durations only: no prompt text, tool arguments or error messages.

| Stage | Fields beyond the common ones |
| --- | --- |
| `model_resolve` | `requested`, `getter`, `after_getter`, `renderer`, `resolved`: the model name before and after the `model_resolver` getter and renderer, and which callables they were. A task resolves its model while it builds the agent, before the run starts, and the turn's id is already set then, so the line joins to the turn's `turn_start`. Resolution outside any turn (a `/model` command) has an empty `turn`; a `/compress` runs inside its turn and carries its id |
| `turn_start` | `model`, `history_messages` |
| `round` | `reason` (`opening`, `retry`, `resume`, `continue`), `first_request`, `requests`, `model`: the request rows the round filed. Tokens and cache reads are on those rows, by `index` (`first_request` and up), not repeated here |
| `hook` | `event`, `hook`, `type`, `priority`, `duration_ms`, `outcome` (`none`, `context`, `blocked`, `stopped`, `denied`, `error`). A `blocked` Stop is a nudge |
| `retry` | `strategy` (`transient`, `unreachable`, `with_pruned_history`, `without_thinking_parts`, `with_tool_call_correction`, `with_text_only_history`, `without_stale_deferred_results`, `empty_completion`, `none`), `error`, `status`, `will_retry`, `history_before`, `history_after` |
| `history_rewrite` | `rule` (`tool_result_pruner`), `tokens_before`, `tokens_after`, `threshold`, `spilled` |
| `compaction` | `reason` (`token`, `message`, `token and message`, `forced`, `idle`), `compacted`, `messages_before`, `messages_after`, `tokens_before`, `tokens_after`, `summarizer_requests`, `duration_ms` |
| `turn_end` | `outcome` (`finished`, `cancelled`, `failed`), `duration_ms`, `requests` |

Not traced: where a hook was registered from (a built-in, a plugin and a file register the same way, so `type` and `priority` are what tell them apart), the finish-nudge judge's reasons for staying quiet, memory-review batching decisions, and the verbatim archive write.

Read it with `jq`, for one turn in order:

```bash
jq -c 'select(.turn == "<turn id>")' ~/.zrb/llm-usage/trace-$(date +%Y-%m).jsonl
```

## Rewind & Snapshots

Before each AI turn, Zrb snapshots your working directory so `/rewind` can restore any earlier state mid-session.

**How it works:** each snapshot is a commit in a private git store under `ZRB_LLM_SNAPSHOT_DIR` whose work tree is your directory, so nothing is copied and your own repositories' history, index and objects are never touched. Every repository under the directory is snapshotted by its own `.gitignore` (nested clones and submodules included); files outside any repository are taken as they are, minus common cache directories (`node_modules/`, `.venv/`, `__pycache__/`, …). Each conversation keeps its own rewind history: `/load` switches to the loaded conversation's history, and `/save` copies the current one to the new name.

**Limits and guarantees:**

- Files a repository's `.gitignore` excludes (even ones excluded only after a snapshot) are neither snapshotted nor restored — an edit to a gitignored `.env` is not rewound. A `.gitignore` outside any repository has no effect, as in git.
- Outside every repository, a directory may hold at most 5,000 files or 200 MB (`ZRB_LLM_SNAPSHOT_LOOSE_MAX_FILES`, `ZRB_LLM_SNAPSHOT_LOOSE_MAX_MB`). Past that (e.g. a chat started in `~`), or when `ZRB_LLM_SNAPSHOT_DIR` is the working directory itself, rewind turns off for the session and says why at startup and on `/rewind`.
- Rewind restores files, nested repositories' included, but never moves a repository's `HEAD` or branches, and leaves a repository created since the snapshot (a worktree or clone) alone.
- It removes a file only if the snapshot would have held it (never one that was ignored or unreadable then), and never overwrites a file it cannot read now.
- If a file cannot be written (held open, or read-only folder), the rest are still restored, `/rewind` names what was left behind, and re-running the same `/rewind` finishes the job.
- A file larger than 50 MB (`ZRB_LLM_SNAPSHOT_FILE_MAX_MB`) is left out, as if ignored: rewind neither restores nor removes it.
- Without git on `PATH`, rewind is off; startup says nothing, `/rewind` says why.
- A conversation's rewind history is dropped once its newest snapshot is older than `ZRB_LLM_SNAPSHOT_RETENTION` (never the current conversation's), and `git gc --auto` then packs the repository and prunes what no history holds.

| Variable | Description | Default |
|----------|-------------|---------|
| `ZRB_LLM_REWIND_ENABLED` | Enable filesystem snapshots and `/rewind` command | `on` |
| `ZRB_LLM_SNAPSHOT_DIR` | Directory holding one snapshot git repository per working directory. Must not be the working directory itself | `~/.zrb/llm-snapshots/` |
| `ZRB_LLM_SNAPSHOT_FILE_MAX_MB` | A file larger than this is left out of every snapshot, as if ignored | `50` |
| `ZRB_LLM_SNAPSHOT_LOOSE_MAX_FILES` | Most files taken from outside every git repository; past it, rewind is off for the session | `5000` |
| `ZRB_LLM_SNAPSHOT_LOOSE_MAX_MB` | Most MB taken from outside every git repository; past it, the same | `200` |
| `ZRB_LLM_SNAPSHOT_COMMAND_TIMEOUT` | Seconds one snapshot git command may take before it is killed | `30` |
| `ZRB_LLM_SNAPSHOT_OPERATION_TIMEOUT` | Seconds one rewind snapshot or restore may take as a whole, once it holds the store; running out turns rewind off for the session | `120` |
| `ZRB_LLM_SNAPSHOT_LOCK_TIMEOUT` | Seconds a rewind operation waits for another session's operation on the same directory before that one operation fails | `60` |
| `ZRB_LLM_SNAPSHOT_RETENTION` | How long a conversation's rewind history is kept after its newest snapshot (`30d`, `2w`, …; `0` = keep all). Checked when a session starts in the same directory | `30d` |

### Python API

```python
from zrb import LLMChatTask

task = LLMChatTask(
    name="chat",
    enable_rewind=True,           # None → falls back to ZRB_LLM_REWIND_ENABLED
    snapshot_dir="/tmp/my-snaps", # None → falls back to ZRB_LLM_SNAPSHOT_DIR
)
```

### `/rewind` commands

| Input | Effect |
|-------|--------|
| `/rewind` | List the current conversation's snapshots (newest first) with index, short SHA, timestamp, and user message |
| `/rewind <n>` | Restore snapshot number `n` from the list (1-based) |
| `/rewind <sha>` | Restore by full or partial SHA |

Restoring rewinds **both** files and conversation history, so the AI's context matches the restored files.

## Related

- [Context and Memory](../agent/context-and-memory.md): how a conversation's context is kept, summarized and remembered
- [History & Compaction](../architecture/3-peripheral-flow/history-and-compaction.md): the design behind summarization
- [LLM Memory spec](../technical-specs/llm-memory.md): the exact memory store format and recall rules
- [LLM Context spec](../technical-specs/llm-context.md): the context blocks a turn receives
- [LLM History Sanitization](../technical-specs/llm-history-sanitization.md): how history is cleaned before a model call
- [LLM Configuration](llm-config.md): the other LLM settings pages

---

🔖 [Documentation Home](../README.md) > [Configuration](README.md) > [LLM Configuration](llm-config.md) > Context
