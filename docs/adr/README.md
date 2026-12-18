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
- **ADR-0026** — [FastAPI and Uvicorn for the web runner](adr-0026.md)
- **ADR-0027** — [Nested CLI groups: `zrb <group> <task>`](adr-0027.md)
- **ADR-0028** — [Batteries-included builtin tasks, behind one toggle](adr-0028.md)
- **ADR-0029** — [`Scaffolder` for template-based generation](adr-0029.md)
- **ADR-0080** — [Web server binds to loopback by default; a non-loopback bind must be secured or the server refuses to start](adr-0080.md)
- **ADR-0085** — [On Windows, a real POSIX shell is preferred, and shells are compared by name](adr-0085.md)

### Code structure and imports

- **ADR-0030** — [One Poetry-managed distribution with disciplined lazy imports](adr-0030.md)
- **ADR-0032** — [Compose large classes from parts via explicit collaborators, not multiple inheritance](adr-0032.md)
- **ADR-0079** — [Agent-type hooks register through a leaf seam, the agent barrel resolves lazily, and import safety is asserted per module](adr-0079.md)
- **ADR-0081** — [`zrb.llm` is five directory layers, with shared leaves and contracts in L0](adr-0081.md)
- **ADR-0087** — [A fixed action vocabulary, and boolean names that read as questions](adr-0087.md)
- **ADR-0108** — [A lazy registration holds the configuration it was given until it loads](adr-0108.md)

### Testing

- **ADR-0031** — [Test discipline: ≥95% coverage, public API only, F-only lint, pyright gate](adr-0031.md)
- **ADR-0086** — [Test integrity is ratcheted on kill rate, not coverage](adr-0086.md)

### LLM runtime and history

- **ADR-0033** — [pydantic-ai as the agent framework](adr-0033.md)
- **ADR-0034** — [Provider-agnostic, multi-vendor LLM support](adr-0034.md)
- **ADR-0035** — [zrb owns a conservative model capability registry; parallel tool calls use a deny-list and prompt default](adr-0035.md)
- **ADR-0036** — [Stream errors check pydantic-ai's typed taxonomy first, fall back to heuristics, and apply one-shot surgical fixes](adr-0036.md)
- **ADR-0037** — [Run-loop guards against corrupted history and degenerate output](adr-0037.md)
- **ADR-0038** — [zrb owns conversation history with two-tier compaction, briefing handover, verbatim archive and skill re-attachment](adr-0038.md)
- **ADR-0039** — [Keep the cached prefix byte-stable: volatile state and mutable snapshots live in the conversation](adr-0039.md)
- **ADR-0040** — [A tool result reaches the model once, through `ToolReturn.return_value`](adr-0040.md)
- **ADR-0084** — [`LLM_API_KEY` reaches only the provider it was configured for](adr-0084.md)
- **ADR-0089** — [Working-directory snapshots are git trees in a private store, listed repository by repository](adr-0089.md)
- **ADR-0106** — [Local usage and per-request telemetry track tokens, cost, component, hook and prompt digests for `/usage`](adr-0106.md)
- **ADR-0116** — [A side agent forks the turn's last request, so it reads the conversation from cache](adr-0116.md)

### Prompt

- **ADR-0041** — [Seven fixed prompt sections](adr-0041.md)
- **ADR-0042** — [Put each instruction at the layer that can enforce it](adr-0042.md)
- **ADR-0043** — [Prompt files are plain markdown](adr-0043.md)
- **ADR-0044** — [Home-level `AGENTS.md` and `CLAUDE.md` are listed as user guidance, not project rules](adr-0044.md)
- **ADR-0045** — [Untrusted-data framing travels with tool results, refusal has a non-interactive branch, and web claims require attribution](adr-0045.md)
- **ADR-0046** — [Three explicit profiles, one optional auto ladder](adr-0046.md)
- **ADR-0047** — [The prompt states the risky runtime state, never its absence](adr-0047.md)

### Skills, agents and memory

- **ADR-0048** — [Skills and agents are discovered from directories with fixed precedence, and built-ins split core from toggleable extras](adr-0048.md)
- **ADR-0049** — [Claude-compatible skills load on demand from a live-scanned capped catalogue and support declarative preloading](adr-0049.md)
- **ADR-0109** — [Memory is one claim per file, two verbs, and a cap that refuses](adr-0109.md)

### Tools

- **ADR-0050** — [Tools are plain functions whose `__name__` is reassigned to PascalCase](adr-0050.md)
- **ADR-0051** — [A tool exception becomes text, optionally with a `[SYSTEM SUGGESTION]`](adr-0051.md)
- **ADR-0052** — [Tool-definition weight is managed by tool count, not by prose](adr-0052.md)
- **ADR-0053** — [Tool output is capped at the source with retrieval-aware cuts, while global overflow spills losslessly to a queryable store](adr-0053.md)
- **ADR-0054** — [Tools carry a capability tag](adr-0054.md)
- **ADR-0059** — [`Shell` is the only shell tool, and background is a flag](adr-0059.md)
- **ADR-0060** — [MCP servers are first-class tool sources](adr-0060.md)
- **ADR-0077** — [`write_file(mode="w")` refuses to overwrite a file this run hasn't observed](adr-0077.md)
- **ADR-0104** — [LS, Glob and AnalyzeCode agree about `.gitignore`, and the default is to hide](adr-0104.md)
- **ADR-0105** — [Background shells: timeout adoption, live-context visibility, completion wake-ups, and delta reads](adr-0105.md)
- **ADR-0115** — [The browser tools drive one session per process, in a context zrb owns](adr-0115.md)

### Permissions and approval

- **ADR-0055** — [Ordered permission ruleset, unified approval cascade, and default-approved shipped tools](adr-0055.md)
- **ADR-0056** — [Plan mode is a permission preset, not a separate execution path](adr-0056.md)
- **ADR-0057** — [A tool's advertised options are filtered by the active permission policy](adr-0057.md)
- **ADR-0058** — [Opt-in two-layer filesystem sandbox](adr-0058.md)
- **ADR-0078** — [An edited tool call tells the model what actually ran](adr-0078.md)
- **ADR-0111** — [A shell judge annotates the approval prompt, and may skip it only where no rule already answered](adr-0111.md)
- **ADR-0113** — [MCP configuration writes require hard approval, and the loader honors only vouched configs](adr-0113.md)

### Delegation and concurrency

- **ADR-0061** — [Delegation: a scope-clamp envelope, context-shaped criteria, fan-out as a parameter, and opt-in worktree isolation](adr-0061.md)
- **ADR-0062** — [Background work inherits permissions, interrupts to ask, and can be waited on with a bound](adr-0062.md)
- **ADR-0063** — [`BufferedUI` plus a confirmation queue for concurrent agents](adr-0063.md)
- **ADR-0076** — [Delegated sub-agent sessions: persisted, listed, resumable, and swappable in place](adr-0076.md)

### Extending the chat

- **ADR-0064** — [Claude-compatible lifecycle hooks, control protocol, and `PermissionResolved`](adr-0064.md)
- **ADR-0065** — [`LLMTask` and `LLMChatTask` expose the same first-class knobs](adr-0065.md)
- **ADR-0082** — [Registries, managers, a layered resolution, and three configuration channels](adr-0082.md)
- **ADR-0088** — [The finish-nudge Stop gate judges unfinished turns and yields to work in flight](adr-0088.md)
- **ADR-0090** — [Optional chat features install through `LLMChatTask`'s extension points, configured when a session starts](adr-0090.md)
- **ADR-0092** — [Stream observers see an agent run's events beside the UI](adr-0092.md)
- **ADR-0096** — [The main agent and a delegated sub-agent message each other through the live-session registry, and every message names its sender](adr-0096.md)
- **ADR-0097** — [A conversation is renamed from its first message but keeps a stable key, and loading it restores its sub-agent sessions](adr-0097.md)

### Chat UI and rendering

- **ADR-0066** — [Todo and goal state surface via a UI side channel, on-demand panels, and a zero-row goal badge](adr-0066.md)
- **ADR-0067** — [`ask_user_choice` is an optional protocol method with a text fallback](adr-0067.md)
- **ADR-0068** — [Shift+Tab cycles the interaction mode, with a Termux-detected Tab fallback](adr-0068.md)
- **ADR-0070** — [Queued messages are editable entries, edited in place from the input field](adr-0070.md)
- **ADR-0071** — [Mid-turn messages queue first, deliver at checkpoints, and move blocking work aside on send-now](adr-0071.md)
- **ADR-0072** — [LaTeX math renders as Unicode via masked pre-parse, not a Rich `Markdown` subclass](adr-0072.md)
- **ADR-0073** — [Mermaid renders as Unicode diagram art via `termaid`; PlantUML stays deferred](adr-0073.md)
- **ADR-0074** — [Web chat renders markdown/math/diagrams client-side; the non-interactive loop finalizes its output](adr-0074.md)
- **ADR-0083** — [A slash command is always offered; an unavailable one explains itself](adr-0083.md)
- **ADR-0094** — [A side question runs without tools, and its prompt says so](adr-0094.md)
- **ADR-0103** — [Interactive TUI panels dock into bounded layout slots, and `/btw` holds focus while forwarding typed text](adr-0103.md)
- **ADR-0110** — [The UI contract is five roles, and a UI composes them](adr-0110.md)

### Voice and media

- **ADR-0069** — [Dictation is push-to-talk by command, plus a hands-free mode that answers approvals and can be talked over](adr-0069.md)
- **ADR-0075** — [Photo capture is a one-shot command with a pluggable backend, and carries no enable gate](adr-0075.md)
- **ADR-0091** — [Speech reads a reply aloud as it streams or at the end, and stops when talked over, written to, or answered](adr-0091.md)
- **ADR-0093** — [Barge-in pairs loudness and transcript guards with platform echo cancellation instead of an in-process canceller](adr-0093.md)
- **ADR-0095** — [Voice runs on Pipecat's pipeline, and the meaning stays zrb's](adr-0095.md)
- **ADR-0099** — [Emotion travels as an emoji in the text and leaves zrb as the `Emotion` hook](adr-0099.md)
- **ADR-0100** — [Screen capture is a one-shot command plus an opt-in tool that always asks, through each platform's own capture program](adr-0100.md)
- **ADR-0101** — [Audio device hotplug watching, playback prebuffering, and speech thread priority](adr-0101.md)
- **ADR-0102** — [The microphone opens before the tone loads, and a heavy model's load spike lands outside the chat](adr-0102.md)
- **ADR-0107** — [Speech volume is a gain zrb applies to the samples it plays, named as a percentage or moved by a count of `+` and `-`](adr-0107.md)
- **ADR-0112** — [Voice turns use a structured `SpokenReply` call, with ear-only repair for blockless prose](adr-0112.md)
- **ADR-0114** — [The page's voice and text box are one registered transport, and its routes are not settings](adr-0114.md)

### Fleet administration

- **ADR-0098** — [Fleet tasks run through a label-selected `Host`/`Target` inventory, not a new task class](adr-0098.md)

🔖 [Documentation Home](../README.md)
