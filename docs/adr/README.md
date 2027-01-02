🔖 [Documentation Home](../README.md)

# Architecture Decision Records

This directory records **why** zrb is built the way it is. Every record describes a decision **that is currently in force**, with the alternatives that were rejected and why.

**You are not expected to read this log.** It is a lookup table: find the record for the thing you are changing, read that one, and follow its "Where it lives" into the code.

New here? [Which pattern do I reach for?](../contributing/which-pattern.md) is a one-page lookup table that answers most "which ADR applies to what I'm adding" questions without reading the log; [Framework Conventions](../contributing/framework-conventions.md) lists the enforced R1–R13 rules.

## How to read an entry

Every ADR has the same shape:

- **Status** — normally `Accepted`.
- **Context** — the forces and the problem.
- **Decision** — what was chosen, concretely.
- **Consequences** — what it gains and what it costs.
- **Alternatives rejected** — each with the reason. An approach that was tried and dropped is listed here, with the evidence against it. This section is the point of the record; a decision without its discarded options is just documentation.
- **Where it lives** — the files and the doc pages that carry the decision out.
- **Related** — the records a reader of this one also needs, linked both ways.

## How to add one

Record a decision as an ADR when it is **non-trivial** (a reasonable developer could pick differently), **consequential** (it affects other parts of the system or how users interact with it), and **persistent** (meant to last, not a quick hack). One decision per record: if the title needs "and", or a part could be reversed without the rest, it is two records. Create `docs/adr/adr-NNNN.md` with the next free number, and add a row to the index below under the relevant theme.

**When a decision changes, rewrite the record that owns it.** This log is maintained as a description of the system as it stands, not as an append-only history — a chain of "refines ADR-X, narrows ADR-Y, superseded by ADR-Z" makes a reader reconstruct the current state from four documents. The superseded approach belongs in the surviving record's Context or Alternatives, where it still explains the decision. Rewrite it as if it were decided today: no "revised", "amended" or "phase" notes, and no dates. Git history and the changelog hold the chronology.

Delete a record when its decision no longer applies anywhere — do not leave a tombstone.

**A record describes the system, not the people around it.** The evidence belongs — a measurement, an incident, a published figure — but the person behind it does not: no names, handles, personal details, or attributed quotations. "The maintainer reported X" and "a user reported X" carry what a later reader needs; a name carries nothing they can use, and a quotation outlives the conversation it came from. Cite the note or the ADR that holds the evidence instead.

## Index

Records are numbered in reading order: foundations first, then the task engine, then the agent from its runtime outward. Themes:

[Foundations](#foundations) · [Task model](#task-model) · [State and data flow](#state-and-data-flow) · [Configuration](#configuration) · [Runners and platform](#runners-and-platform) · [Code structure and imports](#code-structure-and-imports) · [Testing](#testing) · [LLM runtime](#llm-runtime) · [Conversation history](#conversation-history) · [Usage and telemetry](#usage-and-telemetry) · [Prompt](#prompt) · [Skills, agents and memory](#skills-agents-and-memory) · [Tools](#tools) · [Permissions and approval](#permissions-and-approval) · [Delegation and concurrency](#delegation-and-concurrency) · [Extending the chat](#extending-the-chat) · [Chat UI and rendering](#chat-ui-and-rendering) · [Voice and media](#voice-and-media) · [Fleet administration](#fleet-administration)

### Foundations

- **ADR-0001** — [Tasks are defined in Python, with no YAML or DSL](adr-0001.md)
- **ADR-0002** — [The engine is programmed against `Any*` interfaces, not concrete types](adr-0002.md)
- **ADR-0003** — [The execution engine is async-first](adr-0003.md)
- **ADR-0004** — [Ambient state travels in scoped `ContextVar`s, not through every signature](adr-0004.md)
- **ADR-0005** — [What an agent run carries is one frozen `RunScope`](adr-0005.md)
- **ADR-0006** — [Task attributes are literal by default, and `Tpl` opts in to rendering](adr-0006.md)

### Task model

- **ADR-0007** — [Dependencies form a DAG declared with `>>` and `<<`](adr-0007.md)
- **ADR-0008** — [A shared `BaseTask` lifecycle with specialized task classes](adr-0008.md)
- **ADR-0009** — [`@make_task` is offered alongside direct instantiation](adr-0009.md)
- **ADR-0010** — [Inputs and envs are typed, first-class objects](adr-0010.md)
- **ADR-0011** — [Inputs and envs are inherited through one stateless, upstream-first walk](adr-0011.md)
- **ADR-0012** — [`zrb_init.py` files are discovered up the directory tree, and tasks are registered explicitly](adr-0012.md)
- **ADR-0013** — [Retry, fallback and successor are tasks, not exception handlers](adr-0013.md)
- **ADR-0014** — [Readiness is decided by concurrent, task-based probes](adr-0014.md)
- **ADR-0015** — [`execute_condition` skips a task instead of branching or raising](adr-0015.md)
- **ADR-0016** — [Triggers and the Scheduler are long-running daemon tasks](adr-0016.md)
- **ADR-0017** — [A task's life is an explicit state machine](adr-0017.md)
- **ADR-0018** — [A task remembers where it was declared, so errors name that line](adr-0018.md)
- **ADR-0019** — [Cancellation is re-raised after cleanup, never swallowed](adr-0019.md)

### State and data flow

- **ADR-0020** — [A run has three context tiers: `SharedContext`, `Session` and `Context`](adr-0020.md)
- **ADR-0021** — [Tasks exchange data through XCom, a per-task FIFO queue with callbacks](adr-0021.md)
- **ADR-0022** — [`ctx.env`, `ctx.input` and `ctx.xcom` are `DotDict`s](adr-0022.md)

### Configuration

- **ADR-0023** — [`CFG` is one flat singleton composed from domain mixins](adr-0023.md)
- **ADR-0024** — [Every env-backed setting is one `EnvField` with a fixed resolution order](adr-0024.md)
- **ADR-0025** — [`CFG` reads the process environment only; `.env` loading belongs to `EnvFile`](adr-0025.md)
- **ADR-0026** — [White-labeling is done through `_ZRB_ENV_PREFIX` and `ROOT_GROUP_NAME`](adr-0026.md)
- **ADR-0027** — [Every boolean config switch is named `<THING>_ENABLED`](adr-0027.md)
- **ADR-0028** — [Renaming a released config key keeps the old key readable as an alias](adr-0028.md)
- **ADR-0029** — [Retired and mistyped config keys are named at startup](adr-0029.md)
- **ADR-0030** — [CLI colours are named by meaning, and every meaning is overridable](adr-0030.md)
- **ADR-0031** — [One `ZRB_THEME` selects a named palette that supplies every style default](adr-0031.md)

### Runners and platform

- **ADR-0032** — [One task definition runs under multiple runners](adr-0032.md)
- **ADR-0033** — [The web runner uses FastAPI and Uvicorn, imported lazily](adr-0033.md)
- **ADR-0034** — [The web server binds to loopback by default](adr-0034.md)
- **ADR-0035** — [A non-loopback web bind fails closed unless it is actually secured](adr-0035.md)
- **ADR-0036** — [Tasks live in nested CLI groups: `zrb <group> <task>`](adr-0036.md)
- **ADR-0037** — [Builtin tasks ship in the core package behind one toggle](adr-0037.md)
- **ADR-0038** — [`Scaffolder` is a task that generates files from a template tree](adr-0038.md)
- **ADR-0039** — [On Windows, the default shell is a real POSIX shell when one exists](adr-0039.md)
- **ADR-0040** — [Shell settings are compared by name, never by raw string](adr-0040.md)

### Code structure and imports

- **ADR-0041** — [zrb ships as one Poetry-managed distribution with optional extras](adr-0041.md)
- **ADR-0042** — [Heavy imports are deferred, and each deferral states its reason](adr-0042.md)
- **ADR-0043** — [Customizing a lazy task registers a callback with `LazyTask.on_resolve`](adr-0043.md)
- **ADR-0044** — [Large classes are composed from parts, not built with multiple inheritance](adr-0044.md)
- **ADR-0045** — [A part reaches its owner and siblings only through public names](adr-0045.md)
- **ADR-0046** — [A part that outside code needs is a public attribute, and a delegator is for the owner's own contract](adr-0046.md)
- **ADR-0047** — [`zrb.llm` has five directory layers, and a module's path is its rank](adr-0047.md)
- **ADR-0048** — [Shared leaves and cross-layer seams live in `contracts/shared/`](adr-0048.md)
- **ADR-0049** — [The hook manager builds agent hooks through a registered builder](adr-0049.md)
- **ADR-0050** — [The `engine/agent` package resolves its exports lazily](adr-0050.md)
- **ADR-0051** — [Every module must import on its own, checked one module per subprocess](adr-0051.md)
- **ADR-0052** — [One verb per meaning, from a closed list](adr-0052.md)
- **ADR-0053** — [A function annotated `-> bool` is named as a question](adr-0053.md)
- **ADR-0054** — [A new name follows A/HC/LC and S-I-D, and keeps `ctx` and `CFG`](adr-0054.md)

### Testing

- **ADR-0055** — [The gate requires at least 95% test coverage](adr-0055.md)
- **ADR-0056** — [Tests exercise the public API only](adr-0056.md)
- **ADR-0057** — [Static gates are flake8 `F` rules and a growing pyright `strict` list](adr-0057.md)
- **ADR-0058** — [Every test has a 60-second timeout that acts as a deadlock detector](adr-0058.md)
- **ADR-0059** — [Test strength is held by a per-package mutation kill-rate ratchet](adr-0059.md)

### LLM runtime

- **ADR-0060** — [pydantic-ai is the agent framework](adr-0060.md)
- **ADR-0061** — [Model, base URL and API key are configuration, and vendor SDKs are optional extras](adr-0061.md)
- **ADR-0062** — [`LLM_API_KEY` belongs to the vendor it names](adr-0062.md)
- **ADR-0063** — [An OpenAI-compatible fallback never hands `OPENAI_API_KEY` to another vendor](adr-0063.md)
- **ADR-0064** — [zrb owns a conservative model capability registry](adr-0064.md)
- **ADR-0065** — [Parallel tool calls use a deny-list, and the prompt states the default](adr-0065.md)
- **ADR-0066** — [Stream errors are classified by pydantic-ai's typed taxonomy first, heuristics second](adr-0066.md)
- **ADR-0067** — [Each error class gets one bounded, surgical fix](adr-0067.md)
- **ADR-0068** — [Retries are recorded as `RetryFeedbackPart` or a retried `ToolReturnPart`](adr-0068.md)
- **ADR-0069** — [Provider SDK floors are pinned and checked against pydantic-ai's extras](adr-0069.md)
- **ADR-0070** — [A deferred-tool resume carries its history forward and never re-runs the summarizer](adr-0070.md)
- **ADR-0071** — [The empty-turn placeholder is injected only when a response has no text and no tool calls](adr-0071.md)
- **ADR-0072** — [An empty completion is rejected and regenerated](adr-0072.md)
- **ADR-0073** — [A tool result reaches the model once, through `ToolReturn.return_value`](adr-0073.md)
- **ADR-0074** — [A side agent forks the turn's last request](adr-0074.md)
- **ADR-0075** — [A forked side agent is guarded by its own tool set, not by `tool_choice`](adr-0075.md)
- **ADR-0076** — [Only side agents whose cost is the conversation fork it](adr-0076.md)

### Conversation history

- **ADR-0077** — [Compaction runs once per turn, before the first model request, on context-aware thresholds](adr-0077.md)
- **ADR-0078** — [Conversational compaction forks the conversation's own last request](adr-0078.md)
- **ADR-0079** — [The compaction summary is a fenced, capped briefing with a fixed schema](adr-0079.md)
- **ADR-0080** — [The kept tail is split by tokens and handed over as plain text](adr-0080.md)
- **ADR-0081** — [Replaced messages are archived verbatim on disk](adr-0081.md)
- **ADR-0082** — [Active skill bodies are re-attached after compaction](adr-0082.md)
- **ADR-0083** — [Compaction's own turns are registered by provenance, not recognised by their text](adr-0083.md)
- **ADR-0084** — [Each prompt keeps the time it was typed](adr-0084.md)
- **ADR-0085** — [Old tool results are masked when the provider's cache has lapsed](adr-0085.md)
- **ADR-0086** — [A quiet chat near its trigger is compacted before the provider's cache lapses](adr-0086.md)
- **ADR-0087** — [A conversation has a stable key; its topic is only a display suffix](adr-0087.md)
- **ADR-0088** — [A conversation is named from its first message by the small model](adr-0088.md)
- **ADR-0089** — [A delegated sub-agent run is titled from its task, in memory only](adr-0089.md)
- **ADR-0090** — [`/load` restores the conversation's sub-agent sessions](adr-0090.md)
- **ADR-0091** — [A rewind snapshot is a git tree in a private bare store that uses the working directory as its work tree](adr-0091.md)
- **ADR-0092** — [zrb lists the files to snapshot, and git hashes them](adr-0092.md)
- **ADR-0093** — [Outside a repository a budget bounds the snapshot, and rewind is on everywhere else](adr-0093.md)
- **ADR-0094** — [Restore rewrites the directory to a snapshot and never destroys what no snapshot holds](adr-0094.md)
- **ADR-0095** — [Rewind keeps one store per working directory and one ref per conversation](adr-0095.md)
- **ADR-0096** — [`/save` copies a conversation's rewind history along with its chat history](adr-0096.md)
- **ADR-0097** — [Rewind operations take turns across processes, each on its own index](adr-0097.md)
- **ADR-0098** — [Every rewind git command is bounded and cancellable](adr-0098.md)

### Usage and telemetry

- **ADR-0099** — [Usage is recorded in a local, numbers-only JSONL log per month](adr-0099.md)
- **ADR-0100** — [Every model call is attributed to a component, hook and agent](adr-0100.md)
- **ADR-0101** — [Each model request is logged with a prompt digest and its prefix change](adr-0101.md)
- **ADR-0102** — [`/usage` reads the logs offline](adr-0102.md)

### Prompt

- **ADR-0103** — [Volatile facts travel in `<live-context>` so the system prompt stays byte-stable](adr-0103.md)
- **ADR-0104** — [The system prompt is seven fixed sections in one default order](adr-0104.md)
- **ADR-0105** — [`project_context` separates project documentation from user-level guidance](adr-0105.md)
- **ADR-0106** — [The live context states what the sandbox holds, in every state](adr-0106.md)
- **ADR-0107** — [Each instruction lives at the layer that can enforce it](adr-0107.md)
- **ADR-0108** — [Tool results are untrusted data, framed with the payload](adr-0108.md)
- **ADR-0109** — [Web claims are claims, not proof](adr-0109.md)
- **ADR-0110** — [Three named operating profiles adjust the final prompt section](adr-0110.md)
- **ADR-0111** — [`auto` picks the profile from the model id and never guesses](adr-0111.md)

### Skills, agents and memory

- **ADR-0112** — [Skills and agents are Claude-compatible and discovered from directories in fixed precedence](adr-0112.md)
- **ADR-0113** — [Built-in skills and agents split into always-on core and toggleable extras](adr-0113.md)
- **ADR-0114** — [The skill catalogue renders into the workflow rules and is capped](adr-0114.md)
- **ADR-0115** — [A skill declares its dependencies with `preload`](adr-0115.md)
- **ADR-0116** — [A fact is a file identified by its subject](adr-0116.md)
- **ADR-0117** — [A day is a file identified by its date; weeks and years summarise it](adr-0117.md)
- **ADR-0118** — [The memory core is projected from the store and its cap refuses writes](adr-0118.md)
- **ADR-0119** — [Retrieval is search, recall and cue pointers over the store](adr-0119.md)
- **ADR-0120** — [Memory is written with two verbs, and every write is a git commit](adr-0120.md)
- **ADR-0121** — [A background reviewer writes most of the memory](adr-0121.md)
- **ADR-0122** — [Memory reaches the conversation as injected blocks, never in the system prompt](adr-0122.md)
- **ADR-0123** — [Sub-agents get no memory block](adr-0123.md)

### Tools

- **ADR-0124** — [Built-in tools are plain functions named for the model](adr-0124.md)
- **ADR-0125** — [Every tool carries a capability tag, and untagged means unknown](adr-0125.md)
- **ADR-0126** — [A tool exception becomes text the model can act on](adr-0126.md)
- **ADR-0127** — [Tool-definition weight is managed by tool count, not by prose](adr-0127.md)
- **ADR-0128** — [A docstring passage that guards a hazard is pinned by a test](adr-0128.md)
- **ADR-0129** — [Tool output is capped at the source, cut where the signal is](adr-0129.md)
- **ADR-0130** — [An oversized tool result spills losslessly to a queryable store](adr-0130.md)
- **ADR-0131** — [`Shell` is the only shell tool, and background is a flag](adr-0131.md)
- **ADR-0132** — [A command that outruns its timeout is moved to the background, not killed](adr-0132.md)
- **ADR-0133** — [A background poll returns only the output that is new](adr-0133.md)
- **ADR-0134** — [Background handles stay visible in the live context](adr-0134.md)
- **ADR-0135** — [A finished background command wakes an idle session](adr-0135.md)
- **ADR-0136** — [MCP servers are first-class tool sources](adr-0136.md)
- **ADR-0137** — [An MCP config is loaded only if this process already saw its content](adr-0137.md)
- **ADR-0138** — [Overwriting a file needs proof this run has seen its current content](adr-0138.md)
- **ADR-0139** — [LS, Glob and AnalyzeCode hide gitignored files by default](adr-0139.md)
- **ADR-0140** — [The browser is one session per process, on a thread of its own](adr-0140.md)
- **ADR-0141** — [The browser keeps a persistent profile and is visible by default](adr-0141.md)
- **ADR-0142** — [The browser context is zrb's own and carries the request guard, with no attach mode](adr-0142.md)
- **ADR-0143** — [The browser tools are off until one switch turns them on, then ship visible](adr-0143.md)
- **ADR-0144** — [Browser capabilities split reading from acting](adr-0144.md)
- **ADR-0145** — [Browser elements are addressed by snapshot refs](adr-0145.md)

### Permissions and approval

- **ADR-0146** — [Permission rules are an ordered ruleset, and the first match wins](adr-0146.md)
- **ADR-0147** — [Approval is one flat cascade, shared by every runner](adr-0147.md)
- **ADR-0148** — [Tools are auto-approved at two strengths, in registries every runner shares](adr-0148.md)
- **ADR-0149** — [A hard ASK cannot be auto-approved, and an unattended run denies it](adr-0149.md)
- **ADR-0150** — [Writing an MCP config file is a hard ASK](adr-0150.md)
- **ADR-0151** — [A deferred call's capability is looked up by name in a per-run map](adr-0151.md)
- **ADR-0152** — [An opt-in shell judge annotates prompts and can skip safe ones](adr-0152.md)
- **ADR-0153** — [Headless agent hooks opt in to auto-approve](adr-0153.md)
- **ADR-0154** — [An edited tool call tells the model what actually ran](adr-0154.md)
- **ADR-0155** — [A running turn reads the sandbox from its run, and the permission policy from the ambient state](adr-0155.md)
- **ADR-0156** — [Plan mode is a permission preset](adr-0156.md)
- **ADR-0157** — [One key cycles normal, accept-edits and plan, and the mode is derived](adr-0157.md)
- **ADR-0158** — [Shift+Tab is the mode key, and plain Tab on Termux](adr-0158.md)
- **ADR-0159** — [One sandbox policy, on by default, drives two enforcement layers](adr-0159.md)
- **ADR-0160** — [A Python filesystem gate checks every file tool call](adr-0160.md)
- **ADR-0161** — [An OS wrapper contains subprocesses, on any argv](adr-0161.md)
- **ADR-0162** — [Without an OS mechanism the policy warns or denies, and the escape hatch is shell-only](adr-0162.md)

### Delegation and concurrency

- **ADR-0163** — [A delegation sends a structured envelope that clamps the scope](adr-0163.md)
- **ADR-0164** — [Delegation criteria are stated in terms of separable units](adr-0164.md)
- **ADR-0165** — [Fan-out is a parameter of `DelegateToAgent`, not a separate tool](adr-0165.md)
- **ADR-0166** — [Fan-out concurrency is bounded, and the count is not](adr-0166.md)
- **ADR-0167** — [Worktree isolation is opt-in per fan-out task](adr-0167.md)
- **ADR-0168** — [The delegate roster shows only agents the policy allows, and is capped](adr-0168.md)
- **ADR-0169** — [Background work is started by a flag and collected by handle](adr-0169.md)
- **ADR-0170** — [A background agent inherits its parent's authority and asks the parent's user](adr-0170.md)
- **ADR-0171** — [A wait on a handle is bounded and never cancels the work](adr-0171.md)
- **ADR-0172** — [A delegation that continues after its scope ended gets its authority by snapshot](adr-0172.md)
- **ADR-0173** — [Concurrent sub-agents share one terminal through `BufferedUI` and a confirmation queue](adr-0173.md)
- **ADR-0174** — [A delegated session is named after its parent, and the name is the only index](adr-0174.md)
- **ADR-0175** — [Every delegation's transcript is saved, and the oldest are pruned](adr-0175.md)
- **ADR-0176** — [The web runner resumes a delegated session as that sub-agent](adr-0176.md)
- **ADR-0177** — [In the CLI, `/load` swaps the persona in place](adr-0177.md)
- **ADR-0178** — [The agent activity registry is keyed by session](adr-0178.md)
- **ADR-0179** — [A cancelled-then-continued sub-agent reports its last reply to the main agent](adr-0179.md)
- **ADR-0180** — [The main agent and its sub-agents message each other through two tools](adr-0180.md)
- **ADR-0181** — [An agent-to-agent message carries a header naming its sender](adr-0181.md)
- **ADR-0182** — [Agent-to-agent messages are capped per delegation](adr-0182.md)
- **ADR-0183** — [Separate chat sessions message each other through a file inbox](adr-0183.md)
- **ADR-0184** — [Session presence is a heartbeat, not a process check](adr-0184.md)
- **ADR-0185** — [A message from another session is a peer's, never the user's](adr-0185.md)
- **ADR-0186** — [Peer messages over the unattended cap are held, not dropped](adr-0186.md)
- **ADR-0187** — [The main agent reaches peers through `ListSessions` and `SendMessageToSession`](adr-0187.md)
- **ADR-0188** — [`/save` forwards the old conversation's inbox to the new name](adr-0188.md)

### Extending the chat

- **ADR-0189** — [Hooks speak Claude Code's events, handler types and config files](adr-0189.md)
- **ADR-0190** — [Hooks steer a run through Claude's control fields](adr-0190.md)
- **ADR-0191** — [Every tool call passes one chokepoint, and `PreToolUse` fires once](adr-0191.md)
- **ADR-0192** — [`Stop` ends a turn and `SessionEnd` ends a session](adr-0192.md)
- **ADR-0193** — [Async command hooks run on the persistent loop under a concurrency bound](adr-0193.md)
- **ADR-0194** — [`PermissionRequest` and `PermissionResolved` bracket an interactive approval wait](adr-0194.md)
- **ADR-0195** — [`LLMTask` and `LLMChatTask` register hooks with one verb, `append_hook_factory`](adr-0195.md)
- **ADR-0196** — [`permissions`, `sandbox` and history settings are arguments and properties on both task classes](adr-0196.md)
- **ADR-0197** — [A registry holds the canonical collection, and a manager resolves it per use](adr-0197.md)
- **ADR-0198** — [A layer falls back to the layer below, replays its deltas over it, and `set_*` replaces it](adr-0198.md)
- **ADR-0199** — [Registry values may be callables, evaluated only when they are used](adr-0199.md)
- **ADR-0200** — [Mutation verbs follow the collection's shape: ordered or name-keyed](adr-0200.md)
- **ADR-0201** — [A registry's `CFG` twin is a name allowlist over its default layer](adr-0201.md)
- **ADR-0202** — [Environment variables name things, and `zrb_init.py` builds or replaces them](adr-0202.md)
- **ADR-0203** — [Plugins import a `zrb.plugin` facade, not zrb's internals](adr-0203.md)
- **ADR-0204** — [The plugin API has its own version, pinned by a snapshot](adr-0204.md)
- **ADR-0205** — [Optional chat features install as `enable_*` functions on `LLMChatTask` extension points](adr-0205.md)
- **ADR-0206** — [Feature config is read when a session starts, and every behavior is a knob](adr-0206.md)
- **ADR-0207** — [A feature backend is a name or an `Any<Feature>Backend` object](adr-0207.md)
- **ADR-0208** — [Commands and triggers reach the UI through generic seams](adr-0208.md)
- **ADR-0209** — [A feature's state belongs to the chat session and closes where the session ends](adr-0209.md)
- **ADR-0210** — [Enabling a feature again replaces it](adr-0210.md)
- **ADR-0211** — [A task holds an ordered collection of stream observers](adr-0211.md)
- **ADR-0212** — [A built-in `Stop` hook, `finish-nudge`, judges turns that ended early](adr-0212.md)
- **ADR-0213** — [The `finish-nudge` judge continues the turn's last request on the turn's own model](adr-0213.md)
- **ADR-0214** — [The `finish-nudge` gate yields to work in flight](adr-0214.md)
- **ADR-0215** — [An open goal blocks a `Stop` ahead of the judge, on its own budget](adr-0215.md)
- **ADR-0216** — [Free deterministic checks run before the `finish-nudge` judge](adr-0216.md)

### Chat UI and rendering

- **ADR-0217** — [The UI contract is five focused role ABCs and one small aggregate, `AnyUI`](adr-0217.md)
- **ADR-0218** — [A structured question is asked through `AnyUIPicker`, with a numbered-text fallback](adr-0218.md)
- **ADR-0219** — [Interactive TUI panels dock into height-bounded layout slots, not overlays](adr-0219.md)
- **ADR-0220** — [A panel that cannot paint a row falls back to the transcript](adr-0220.md)
- **ADR-0221** — [The `/btw` panel takes focus and forwards typed text to the input draft](adr-0221.md)
- **ADR-0222** — [A slash command is always offered, and an unavailable one explains itself](adr-0222.md)
- **ADR-0223** — [A side question runs without tools, and its prompt says so](adr-0223.md)
- **ADR-0224** — [Todo progress reaches the user through a UI side channel](adr-0224.md)
- **ADR-0225** — [`/goal` and `/todo` open on-demand panels](adr-0225.md)
- **ADR-0226** — [A goal shows as a one-row badge projected from the store](adr-0226.md)
- **ADR-0227** — [A goal follows its session's identity](adr-0227.md)
- **ADR-0228** — [The message queue holds editable `QueuedMessage` entries](adr-0228.md)
- **ADR-0229** — [Up and Down recall queued messages, and Enter replaces them](adr-0229.md)
- **ADR-0230** — [Editing or dropping a queued message rewrites the echoed line in every transcript](adr-0230.md)
- **ADR-0231** — [Every mid-turn message queues first, and checkpoints deliver the ready ones](adr-0231.md)
- **ADR-0232** — [One delivery ladder serves checkpoints, speech and `Ctrl+G`](adr-0232.md)
- **ADR-0233** — [A per-run cut signal moves blocking shells and delegations to the background](adr-0233.md)
- **ADR-0234** — [A queued message ends passive background waits](adr-0234.md)
- **ADR-0235** — [Terminal markdown converts LaTeX math to Unicode in a pre-pass before Rich](adr-0235.md)
- **ADR-0236** — [A `latex` or `tex` fence is converted like block math](adr-0236.md)
- **ADR-0237** — [Mermaid fences render as Unicode diagram art in the terminal, through `termaid`](adr-0237.md)
- **ADR-0238** — [Mermaid authoring rules live in the `core-diagram` skill, not in the always-on prompt](adr-0238.md)
- **ADR-0239** — [PlantUML is not rendered in the terminal](adr-0239.md)
- **ADR-0240** — [The non-interactive loop finalizes its answer like the CLI does](adr-0240.md)
- **ADR-0241** — [Web chat renders markdown, math and diagrams in the browser](adr-0241.md)
- **ADR-0242** — [Web chat sanitizes rendered markdown with DOMPurify](adr-0242.md)
- **ADR-0294** — [A reader scrolled away from the transcript's tail is told, by a pill, that output is waiting](adr-0294.md)

### Voice and media

- **ADR-0243** — [Push-to-talk is a command, not a key](adr-0243.md)
- **ADR-0244** — [Hands-free keeps the microphone open and cuts it into utterances by loudness](adr-0244.md)
- **ADR-0245** — [Hands-free answers the approval or question that was on screen when the user spoke](adr-0245.md)
- **ADR-0246** — [A spoken answer cannot approve by accident](adr-0246.md)
- **ADR-0247** — [A backend that can stream transcribes while the user speaks](adr-0247.md)
- **ADR-0248** — [Transcription backends are pluggable, with local `vosk` as the default](adr-0248.md)
- **ADR-0249** — [zrb's own voice is ignored by the microphone unless barge-in is on, and then it is guarded](adr-0249.md)
- **ADR-0250** — [A barge-in pauses zrb's voice at once, then stops or resumes it](adr-0250.md)
- **ADR-0251** — [What a barge-in said is classified as stop, hush, redirect or ask](adr-0251.md)
- **ADR-0252** — [Hands-free audio passes three layered guards before it reaches the model](adr-0252.md)
- **ADR-0253** — [Echo is cancelled by the platform, not by zrb](adr-0253.md)
- **ADR-0254** — [Speech hooks and observers only queue; a `Speaker` makes and plays the audio on its own threads](adr-0254.md)
- **ADR-0255** — [The `events` setting chooses what is spoken: reply, approval, question and progress](adr-0255.md)
- **ADR-0256** — [A reply is cleaned and never cut by length: spoken sentence by sentence as it streams, or whole at `Stop`](adr-0256.md)
- **ADR-0257** — [zrb's voice goes quiet when the user moves on: talking, typing or answering](adr-0257.md)
- **ADR-0258** — [Speech sessions take turns through a lock file](adr-0258.md)
- **ADR-0259** — [Speech backends are local first, with cloud voices over plain HTTP and a local fallback](adr-0259.md)
- **ADR-0260** — [`LLM_SPEECH_ENABLED` is the starting state, and `/speech` switches it during a session](adr-0260.md)
- **ADR-0261** — [Speech volume is a percentage applied to the samples zrb plays](adr-0261.md)
- **ADR-0262** — [`/volume` takes a level or a run of signs, and is honest when zrb is not the player](adr-0262.md)
- **ADR-0263** — [Voice turns answer through a structured `SpokenReply`, and text chat stays plain](adr-0263.md)
- **ADR-0264** — [The `final_result` call is stored as returned, and every history reader renders it](adr-0264.md)
- **ADR-0265** — [Where a model cannot be forced to call the output tool, a voice turn may answer in text](adr-0265.md)
- **ADR-0266** — [A prose reply with no spoken line is repaired for the ear only, and history is left untouched](adr-0266.md)
- **ADR-0267** — [Voice models run as Pipecat services, and the meaning of what is heard stays in zrb](adr-0267.md)
- **ADR-0268** — [zrb keeps cutting, playback and `vosk` outside Pipecat](adr-0268.md)
- **ADR-0269** — [A Pipecat pipeline's lifetime belongs to zrb, and idle is its normal state](adr-0269.md)
- **ADR-0270** — [Voice services are registered by name through registries and managers](adr-0270.md)
- **ADR-0271** — [Audio device changes are found by polling, and a lost device is recovered from](adr-0271.md)
- **ADR-0272** — [Audio callbacks only count glitches, and playback buffering is sized for a loaded machine](adr-0272.md)
- **ADR-0273** — [Speech threads ask the OS for elevated priority, with no setting](adr-0273.md)
- **ADR-0274** — [The microphone waits for the transcriber alone, and the emotion model loads beside it](adr-0274.md)
- **ADR-0275** — [One heavy model loads at a time](adr-0275.md)
- **ADR-0276** — [The emotion model can load in a child process that the OS kills first](adr-0276.md)
- **ADR-0277** — [Speech warms up once per backend set](adr-0277.md)
- **ADR-0278** — [Emotion is state, never text the user reads](adr-0278.md)
- **ADR-0279** — [Emotion names are VRM 1.0's preset expressions](adr-0279.md)
- **ADR-0280** — [Emotion leaves zrb as an observe-only `Emotion` hook event](adr-0280.md)
- **ADR-0281** — [The voice follows a reply's emotion by choosing a voice per emotion](adr-0281.md)
- **ADR-0282** — [Dictation detects the user's tone with emotion2vec+, beside the transcriber](adr-0282.md)
- **ADR-0283** — [The page's voice and text box are one registered transport](adr-0283.md)
- **ADR-0284** — [A page's routes and audio payload are not settings](adr-0284.md)
- **ADR-0285** — [`/photo` is a one-shot command that attaches to the next message](adr-0285.md)
- **ADR-0286** — [Camera capture shells out to external programs through pluggable backends](adr-0286.md)
- **ADR-0287** — [One deadline bounds a whole capture, across every attempt](adr-0287.md)
- **ADR-0288** — [`/screenshot` and the `TakeScreenshot` tool are separate switches, and the tool is off by default](adr-0288.md)
- **ADR-0289** — [The `TakeScreenshot` tool always asks for approval](adr-0289.md)
- **ADR-0290** — [Screenshot capture shells out per platform in a fixed chain, and failures explain themselves](adr-0290.md)

### Fleet administration

- **ADR-0291** — [Fleet hosts and targets live in name-keyed inventories and are chosen by label](adr-0291.md)
- **ADR-0292** — [Fleet runs are two built-in tasks, not a new task class](adr-0292.md)
- **ADR-0293** — [Reachability is probed from each host, in one POSIX `sh` session per host](adr-0293.md)

🔖 [Documentation Home](../README.md)
