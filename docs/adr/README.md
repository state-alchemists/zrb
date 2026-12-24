🔖 [Documentation Home](../README.md)

# Architecture Decision Records

This directory records **why** zrb is built the way it is. Every record describes a decision **that is currently in force**, with the alternatives that were rejected and why.

**You are not expected to read this log.** It is a lookup table: find the record for the thing you are changing, read that one, and follow its "Where it lives" into the code.

New here? [Which pattern do I reach for?](../contributing/which-pattern.md) is a one-page lookup table that answers most "which ADR applies to what I'm adding" questions without reading the log; [Framework Conventions](../contributing/framework-conventions.md) lists the enforced R1–R13 rules.

## How to read an entry

Every ADR has the same shape:

- **Status** — normally `Accepted`.
- **Context** — the forces and the problem. Where a decision replaced an earlier attempt, the attempt and the evidence against it are part of the context, because that is what makes the decision legible.
- **Decision** — what was chosen, concretely.
- **Consequences** — what it buys and what it costs.
- **Alternatives rejected** — each with the reason. This section is the point of the record; a decision without its discarded options is just documentation.
- **Where it lives** — the files that implement it.

## How to add one

Record a decision as an ADR when it is **non-trivial** (a reasonable developer could pick differently), **consequential** (it affects other parts of the system or how users interact with it), and **persistent** (meant to last, not a quick hack). One decision per record. Create `docs/adr/adr-NNNN.md` with the next free number, and add a row to the index below under the relevant theme.

**When a decision changes, rewrite the record that owns it.** This log is maintained as a description of the system as it stands, not as an append-only history — a chain of "refines ADR-X, narrows ADR-Y, superseded by ADR-Z" makes a reader reconstruct the current state from four documents. The superseded approach belongs in the surviving record's Context or Alternatives, where it still explains the decision. Git history and the changelog hold the chronology.

Delete a record when its decision no longer applies anywhere — do not leave a tombstone.

**A record describes the system, not the people around it.** The evidence belongs — a measurement, an incident, a published figure — but the person behind it does not: no names, handles, personal details, or attributed quotations. "The maintainer reported X" and "a user reported X" carry what a later reader needs; a name carries nothing they can use, and a quotation outlives the conversation it came from. Cite the note or the ADR that holds the evidence instead.

## Index

### Foundations

- **ADR-0001** — [Pure-Python task definitions, no YAML or DSL](adr-0001.md)
- **ADR-0002** — [Program against `Any*` interfaces, not concrete types](adr-0002.md)
- **ADR-0003** — [Async-first execution engine](adr-0003.md)
- **ADR-0004** — [Ambient state travels in `ContextVar`s, not through every signature](adr-0004.md)
- **ADR-0005** — [Deferred attributes: rendering is opt-in through `Tpl`](adr-0005.md)

### Task model

- **ADR-0006** — [DAG dependencies declared with `>>` and `<<`](adr-0006.md)
- **ADR-0007** — [Specialized task classes over one generic parameterized task](adr-0007.md)
- **ADR-0008** — [`@make_task` alongside direct instantiation](adr-0008.md)
- **ADR-0009** — [Inputs and Envs are first-class objects inherited via one stateless upstream-first walk](adr-0009.md)
- **ADR-0010** — [Hierarchical `zrb_init.py` discovery with explicit registration](adr-0010.md)
- **ADR-0011** — [Retry, fallback and successor are tasks, not exception handlers](adr-0011.md)
- **ADR-0012** — [Readiness checks are concurrent, task-based probes](adr-0012.md)
- **ADR-0013** — [`execute_condition` skips a task rather than branching or raising](adr-0013.md)
- **ADR-0014** — [Triggers and the Scheduler are long-running daemon tasks](adr-0014.md)
- **ADR-0015** — [An explicit task lifecycle state machine](adr-0015.md)
- **ADR-0016** — [Capture the declaration site for error attribution](adr-0016.md)
- **ADR-0017** — [Cancellation is re-raised after cleanup, never swallowed](adr-0017.md)

### State and data flow

- **ADR-0018** — [Three-tier context: SharedContext, Session, Context](adr-0018.md)
- **ADR-0019** — [XCom is a per-task FIFO queue with push and pop callbacks](adr-0019.md)
- **ADR-0020** — [`DotDict` for attribute-style access to context data](adr-0020.md)

### Configuration

- **ADR-0021** — [`CFG` is a flat, env-only singleton composed from domain mixins and `EnvField` descriptors](adr-0021.md)
- **ADR-0022** — [White-labeling through `_ZRB_ENV_PREFIX` and `ROOT_GROUP_NAME`](adr-0022.md)
- **ADR-0023** — [Boolean config naming: every switch ends in `_ENABLED`, and retired keys warn on startup](adr-0023.md)
- **ADR-0024** — [Semantic style names, and one `ZRB_THEME` that supplies every default](adr-0024.md)

### Runners and platform

- **ADR-0025** — [One task definition, multiple runners](adr-0025.md)
- **ADR-0026** — [FastAPI and Uvicorn web runner, bound to loopback by default and failing closed if exposed unsecured](adr-0026.md)
- **ADR-0027** — [Nested CLI groups: `zrb <group> <task>`](adr-0027.md)
- **ADR-0028** — [Batteries-included builtin tasks, behind one toggle](adr-0028.md)
- **ADR-0029** — [`Scaffolder` for template-based generation](adr-0029.md)
- **ADR-0030** — [On Windows, a real POSIX shell is preferred, and shells are compared by name](adr-0030.md)

### Code structure and imports

- **ADR-0031** — [One Poetry-managed distribution, disciplined lazy imports, and deferred `LazyTask.on_resolve`](adr-0031.md)
- **ADR-0032** — [Compose large classes from parts via explicit collaborators, not multiple inheritance](adr-0032.md)
- **ADR-0033** — [`zrb.llm` five directory layers, L0 leaves/seams, lazy agent barrel, and per-module import safety](adr-0033.md)
- **ADR-0034** — [A fixed action vocabulary, and boolean names that read as questions](adr-0034.md)

### Testing

- **ADR-0035** — [Test discipline and integrity: ≥95% coverage, public API only, F-lint/pyright, 60s timeout, and kill-rate ratchet](adr-0035.md)

### LLM runtime and history

- **ADR-0036** — [pydantic-ai as the agent framework](adr-0036.md)
- **ADR-0037** — [Provider-agnostic multi-vendor LLM support with vendor-scoped `LLM_API_KEY` resolution](adr-0037.md)
- **ADR-0038** — [zrb owns a conservative model capability registry; parallel tool calls use a deny-list and prompt default](adr-0038.md)
- **ADR-0039** — [Stream errors check pydantic-ai's typed taxonomy first, fall back to heuristics, and apply one-shot surgical fixes](adr-0039.md)
- **ADR-0040** — [Run-loop guards against corrupted history and degenerate output](adr-0040.md)
- **ADR-0041** — [zrb owns conversation history with two-tier compaction, briefing handover, verbatim archive and skill re-attachment](adr-0041.md)
- **ADR-0042** — [Prefix caching: byte-stable system prefix with `<live-context>`, and side-agent request forking](adr-0042.md)
- **ADR-0043** — [A tool result reaches the model once, through `ToolReturn.return_value`](adr-0043.md)
- **ADR-0044** — [Working-directory snapshots are git trees in a private store, listed repository by repository](adr-0044.md)
- **ADR-0045** — [A conversation is renamed from its first message but keeps a stable key, and loading it restores its sub-agent sessions](adr-0045.md)
- **ADR-0046** — [Local usage and per-request telemetry track tokens, cost, component, hook and prompt digests for `/usage`](adr-0046.md)
- **ADR-0090** — [A quiet chat near its trigger is compacted before the provider's cache lapses](adr-0090.md)

### Prompt

- **ADR-0047** — [System prompt composition: seven fixed plain-markdown sections, scoped `project_context`, and risk-only `system_context`](adr-0047.md)
- **ADR-0048** — [Put each instruction at the layer that can enforce it](adr-0048.md)
- **ADR-0049** — [Untrusted-data framing travels with tool results, refusal has a non-interactive branch, and web claims require attribution](adr-0049.md)
- **ADR-0050** — [Three explicit profiles, one optional auto ladder](adr-0050.md)

### Skills, agents and memory

- **ADR-0051** — [Claude-compatible skills and agents: directory precedence, core vs extras, capped live catalogue, and declarative preloading](adr-0051.md)
- **ADR-0052** — [Memory is one claim per file, two verbs, and a cap that refuses](adr-0052.md)
- **ADR-0092** — [The ledger records what was surfaced, and counts cited as a floor of used](adr-0092.md)

### Tools

- **ADR-0053** — [Tools are plain functions renamed to PascalCase and tagged centrally with `zrb_capability`](adr-0053.md)
- **ADR-0054** — [A tool exception becomes text, optionally with a `[SYSTEM SUGGESTION]`](adr-0054.md)
- **ADR-0055** — [Tool-definition weight is managed by tool count, not by prose](adr-0055.md)
- **ADR-0056** — [Tool output is capped at the source with retrieval-aware cuts, while global overflow spills losslessly to a queryable store](adr-0056.md)
- **ADR-0057** — [`Shell` is the only shell tool: `background=True`, timeout adoption, delta reads, live-context visibility, and completion wake-ups](adr-0057.md)
- **ADR-0058** — [MCP servers as first-class tool sources, with hard-ASK config writes and SHA-256 load provenance](adr-0058.md)
- **ADR-0059** — [`write_file(mode="w")` refuses to overwrite a file this run hasn't observed](adr-0059.md)
- **ADR-0060** — [LS, Glob and AnalyzeCode agree about `.gitignore`, and the default is to hide](adr-0060.md)
- **ADR-0061** — [The browser tools drive one session per process, in a context zrb owns](adr-0061.md)

### Permissions and approval

- **ADR-0062** — [Ordered permission ruleset, policy-filtered tool rosters, unified approval cascade, default-approved tools, and opt-in shell judge](adr-0062.md)
- **ADR-0063** — [Plan mode is a permission preset, and Shift+Tab (Termux Tab) cycles interaction modes](adr-0063.md)
- **ADR-0064** — [Opt-in two-layer filesystem sandbox](adr-0064.md)
- **ADR-0065** — [An edited tool call tells the model what actually ran](adr-0065.md)

### Delegation and concurrency

- **ADR-0066** — [Delegation: a scope-clamp envelope, context-shaped criteria, fan-out as a parameter, and opt-in worktree isolation](adr-0066.md)
- **ADR-0067** — [Background work inherits permissions, buffers output via `BufferedUI` + confirmation queue, and supports bounded waits](adr-0067.md)
- **ADR-0068** — [Delegated sub-agent sessions: persisted, listed, resumable, swappable in place, and bidirectional agent messaging](adr-0068.md)
- **ADR-0091** — [Separate chat sessions message each other through a file inbox, as peers](adr-0091.md)

### Extending the chat

- **ADR-0069** — [Claude-compatible lifecycle hooks, control protocol, and `PermissionResolved`](adr-0069.md)
- **ADR-0070** — [`LLMTask` and `LLMChatTask` expose the same first-class knobs](adr-0070.md)
- **ADR-0071** — [Registries, managers, a layered resolution, and three configuration channels](adr-0071.md)
- **ADR-0072** — [The finish-nudge Stop gate judges unfinished turns and yields to work in flight](adr-0072.md)
- **ADR-0073** — [Optional chat features install through `LLMChatTask` extension points (including stream observers), configured at session start](adr-0073.md)

### Chat UI and rendering

- **ADR-0074** — [Five-role UI contract (`AnyUIDisplay`, `AnyUISession`, `AnyUIInput`, `AnyUITools`, `AnyUIPicker`) with `ChoiceSpec` text fallback](adr-0074.md)
- **ADR-0075** — [Todo and goal state surface via a UI side channel, on-demand panels, and a zero-row goal badge](adr-0075.md)
- **ADR-0076** — [Mid-turn message queue: editable `QueuedMessage` entries, checkpoint delivery, and send-now cut to background](adr-0076.md)
- **ADR-0077** — [Terminal markdown pre-passes: Unicode LaTeX math (`pylatexenc`) and Mermaid diagram art (`termaid`); PlantUML deferred](adr-0077.md)
- **ADR-0078** — [Web chat renders markdown/math/diagrams client-side; the non-interactive loop finalizes its output](adr-0078.md)
- **ADR-0079** — [A slash command is always offered; an unavailable one explains itself](adr-0079.md)
- **ADR-0080** — [A side question runs without tools, and its prompt says so](adr-0080.md)
- **ADR-0081** — [Interactive TUI panels dock into bounded layout slots, and `/btw` holds focus while forwarding typed text](adr-0081.md)

### Voice and media

- **ADR-0082** — [Dictation and barge-in: push-to-talk, hands-free approvals, loudness/transcript/intent guards, and macOS echo cancellation](adr-0082.md)
- **ADR-0083** — [Speech output: streaming and structured `SpokenReply` turns, ear-only repair, interruption, and PCM sample volume gain](adr-0083.md)
- **ADR-0084** — [Voice runs on Pipecat's pipeline, and the meaning stays zrb's](adr-0084.md)
- **ADR-0085** — [Audio and voice model runtime reliability: device hotplug, prebuffering, thread priority, warm-up dedupe, and isolated heavy loads](adr-0085.md)
- **ADR-0086** — [Emotion travels as an emoji in the text and leaves zrb as the `Emotion` hook](adr-0086.md)
- **ADR-0087** — [The page's voice and text box are one registered transport, and its routes are not settings](adr-0087.md)
- **ADR-0088** — [Media capture (photo and screen): one-shot commands, opt-in asking tool, and pluggable platform capture programs](adr-0088.md)

### Fleet administration

- **ADR-0089** — [Fleet tasks run through a label-selected `Host`/`Target` inventory, not a new task class](adr-0089.md)

🔖 [Documentation Home](../README.md)
