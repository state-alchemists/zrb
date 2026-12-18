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
- **ADR-0004** — [Ambient state travels in `ContextVar`s](adr-0004.md)
- **ADR-0005** — [Deferred attributes: rendering is opt-in through `Tpl`](adr-0005.md)

### Task model

- **ADR-0006** — [DAG dependencies declared with `>>` and `<<`](adr-0006.md)
- **ADR-0007** — [Specialized task classes over one generic type](adr-0007.md)
- **ADR-0008** — [`@make_task` alongside direct instantiation](adr-0008.md)
- **ADR-0009** — [Inputs and Envs are first-class objects](adr-0009.md)
- **ADR-0010** — [Hierarchical `zrb_init.py` discovery, explicit registration](adr-0010.md)
- **ADR-0011** — [Retry, fallback and successor are tasks](adr-0011.md)
- **ADR-0012** — [Readiness checks are concurrent, task-based probes](adr-0012.md)
- **ADR-0013** — [`execute_condition` skips rather than branches](adr-0013.md)
- **ADR-0014** — [Triggers and the Scheduler are daemon tasks](adr-0014.md)
- **ADR-0015** — [An explicit task lifecycle state machine](adr-0015.md)
- **ADR-0016** — [Capture the declaration site for error attribution](adr-0016.md)
- **ADR-0017** — [Cancellation is re-raised after cleanup](adr-0017.md)
- **ADR-0092** — [Env/input inheritance is one stateless walk, upstream-first](adr-0092.md)

### State and data flow

- **ADR-0018** — [Three-tier context: SharedContext, Session, Context](adr-0018.md)
- **ADR-0019** — [XCom is a per-task FIFO queue with callbacks](adr-0019.md)
- **ADR-0020** — [`DotDict` for attribute-style access](adr-0020.md)

### Configuration

- **ADR-0021** — [`CFG` is one singleton from domain mixins, accessed flat](adr-0021.md)
- **ADR-0022** — [`EnvField` descriptor instead of hand-written properties](adr-0022.md)
- **ADR-0023** — [Resolution order: env, `default_factory`, attribute default](adr-0023.md)
- **ADR-0024** — [Config reads `os.environ` only](adr-0024.md)
- **ADR-0025** — [White-labeling through `_ZRB_ENV_PREFIX` and `ROOT_GROUP_NAME`](adr-0025.md)
- **ADR-0026** — [Boolean config naming: verb-first vs `_ENABLED`](adr-0026.md)
- **ADR-0027** — [Semantic style names and one `ZRB_THEME`](adr-0027.md)

### Runners and platform

- **ADR-0028** — [One task definition, multiple runners](adr-0028.md)
- **ADR-0029** — [FastAPI and Uvicorn for the web runner](adr-0029.md)
- **ADR-0030** — [Nested CLI groups](adr-0030.md)
- **ADR-0031** — [Batteries-included builtin tasks, behind one toggle](adr-0031.md)
- **ADR-0032** — [`Scaffolder` for template-based generation](adr-0032.md)
- **ADR-0087** — [Web server binds to loopback by default; a non-loopback bind must be secured or the server refuses to start](adr-0087.md)
- **ADR-0095** — [On Windows, a real POSIX shell is preferred, and shells are compared by name](adr-0095.md)

### Code structure and imports

- **ADR-0033** — [One distribution with disciplined lazy imports](adr-0033.md)
- **ADR-0035** — [Compose large classes from parts via explicit collaborators, not multiple inheritance](adr-0035.md)
- **ADR-0086** — [The agent-type hook builder is installed through a registry, not imported directly](adr-0086.md)
- **ADR-0088** — [A shared leaf module lives outside the package that happens to write it, not nested inside it](adr-0088.md)
- **ADR-0096** — [The agent barrel resolves lazily, and import safety is asserted per module](adr-0096.md)
- **ADR-0098** — [A fixed action vocabulary, and boolean names that read as questions](adr-0098.md)
- **ADR-0129** — [A lazy registration holds the configuration it was given until it loads](adr-0129.md)
- **ADR-0144** — [`zrb.llm` is five directories, and the directory is the layer](adr-0144.md)

### Testing

- **ADR-0034** — [Test discipline: ≥95%, public API only, F-only lint](adr-0034.md)
- **ADR-0097** — [Test integrity is ratcheted on kill rate, not coverage](adr-0097.md)

### LLM runtime and history

- **ADR-0036** — [pydantic-ai as the agent framework](adr-0036.md)
- **ADR-0037** — [Provider-agnostic, multi-vendor LLM support](adr-0037.md)
- **ADR-0038** — [Model capabilities are a deny-list; the prompt states the default](adr-0038.md)
- **ADR-0039** — [Stream errors are classified; each class gets a one-shot fix](adr-0039.md)
- **ADR-0040** — [Run-loop guards for corrupted history and degenerate output](adr-0040.md)
- **ADR-0041** — [zrb owns history, with two-tier summarization](adr-0041.md)
- **ADR-0042** — [Keep the cached prefix byte-stable](adr-0042.md)
- **ADR-0043** — [A tool result reaches the model once, via `return_value`](adr-0043.md)
- **ADR-0094** — [`LLM_API_KEY` reaches only the provider it was configured for](adr-0094.md)
- **ADR-0101** — [Working-directory snapshots are git trees in a private store, listed repository by repository](adr-0101.md)
- **ADR-0119** — [Compaction re-attaches the newest skill bodies, bounded per skill and in total](adr-0119.md)
- **ADR-0125** — [pydantic-ai's typed model errors answer first, and zrb's classifier answers for the rest](adr-0125.md)
- **ADR-0126** — [zrb keeps its own model capability table, because pydantic-ai's profiles assume capability](adr-0126.md)
- **ADR-0127** — [Usage is what pydantic-ai already reports, kept locally and read back as `/usage`](adr-0127.md)
- **ADR-0130** — [Compaction hands over a briefing, and the tail is a handover too](adr-0130.md)
- **ADR-0131** — [Speech's player defaults meet the measured machine, and its threads ask to be scheduled above the work that starved them](adr-0131.md)
- **ADR-0142** — [A usage line names the call that spent it](adr-0142.md)
- **ADR-0143** — [One usage line per request, with its reason and a digest of its prompt](adr-0143.md)
- **ADR-0153** — [A usage line names the hook that spent it](adr-0153.md)
- **ADR-0155** — [A side agent forks the turn's last request, so it reads the conversation from cache](adr-0155.md)

### Prompt

- **ADR-0044** — [Seven fixed prompt sections](adr-0044.md)
- **ADR-0045** — [Put each instruction at the layer that can enforce it](adr-0045.md)
- **ADR-0046** — [Prompt files are plain markdown](adr-0046.md)
- **ADR-0047** — [Home-level docs are user guidance, not project rules](adr-0047.md)
- **ADR-0048** — [Untrusted-data framing travels with the tool result](adr-0048.md)
- **ADR-0049** — [Three explicit profiles, one optional auto ladder](adr-0049.md)
- **ADR-0050** — [The prompt states the risky runtime state, never its absence](adr-0050.md)
- **ADR-0099** — [Factual-claim hardening against generative-engine-optimized content](adr-0099.md)
- **ADR-0122** — [Live context reports the background processes this session owns](adr-0122.md)

### Skills, agents and memory

- **ADR-0052** — [Skills and agents are discovered from directories](adr-0052.md)
- **ADR-0053** — [Claude-compatible skills; catalogue from the live scan](adr-0053.md)
- **ADR-0054** — [Built-in plugin split into core-skills, skills, agents](adr-0054.md)
- **ADR-0055** — [The journal is a markdown graph that only tools write](adr-0055.md) (removed in 3.33.0)
- **ADR-0118** — [A skill declares the skills it preloads, and one activation renders them together](adr-0118.md)
- **ADR-0134** — [Journal usage is measured per prompt and per automatic search, so a retrieval change can be judged](adr-0134.md) (removed in 3.33.0)
- **ADR-0136** — [The injected journal index is ranked, not sliced from the top](adr-0136.md) (removed in 3.33.0)
- **ADR-0138** — [Memory is one claim per file, two verbs, and a cap that refuses](adr-0138.md)

### Tools

- **ADR-0056** — [Tools are plain functions with PascalCase names](adr-0056.md)
- **ADR-0057** — [A tool exception becomes text with `[SYSTEM SUGGESTION]`](adr-0057.md)
- **ADR-0058** — [Tool-definition weight is managed by count, not prose](adr-0058.md)
- **ADR-0059** — [Tool output is capped at the source; global overflow is separate](adr-0059.md)
- **ADR-0060** — [Tools carry a capability tag](adr-0060.md)
- **ADR-0066** — [`Shell` is the only shell tool; background is a flag](adr-0066.md)
- **ADR-0121** — [A command that outruns its timeout moves to the background instead of dying](adr-0121.md)
- **ADR-0151** — [A background handle reads forward, and an unread ending is announced once](adr-0151.md)
- **ADR-0067** — [MCP servers are first-class tool sources](adr-0067.md)
- **ADR-0084** — [`write_file(mode="w")` refuses to overwrite a file this run hasn't observed](adr-0084.md)
- **ADR-0089** — [Oversized tool results spill to a queryable store instead of being truncated](adr-0089.md)
- **ADR-0120** — [LS, Glob and AnalyzeCode agree about `.gitignore`, and the default is to hide](adr-0120.md)
- **ADR-0124** — [The RAG tool is removed, and the `chromadb` extra with it](adr-0124.md)
- **ADR-0150** — [The browser tools drive one session per process, in a context zrb owns](adr-0150.md)

### Permissions and approval

- **ADR-0061** — [Permissions are an ordered ruleset, first match wins](adr-0061.md)
- **ADR-0062** — [One approval chain: tool policy, permission policy, yolo](adr-0062.md)
- **ADR-0063** — [Plan mode is a permission preset](adr-0063.md)
- **ADR-0064** — [Advertised tool options are permission-filtered](adr-0064.md)
- **ADR-0065** — [Opt-in two-layer filesystem sandbox](adr-0065.md)
- **ADR-0085** — [An edited tool call tells the model what actually ran](adr-0085.md)
- **ADR-0135** — [An approval's answer is its own hook event, `PermissionResolved`](adr-0135.md)
- **ADR-0139** — [A shipped tool may be approved by default, but only below the rules](adr-0139.md)
- **ADR-0141** — [A shell judge annotates the approval prompt, and may skip it only where no rule already answered](adr-0141.md)
- **ADR-0146** — [A write to the MCP config is a hard ASK, above yolo](adr-0146.md)
- **ADR-0147** — [The MCP loader honors only a config this process already loaded](adr-0147.md)

### Delegation and concurrency

- **ADR-0068** — [Delegation: envelope, context-shaped criteria, fan-out, opt-in worktree isolation](adr-0068.md)
- **ADR-0069** — [Background work inherits permissions and can be waited on](adr-0069.md)
- **ADR-0070** — [`BufferedUI` and a confirmation queue](adr-0070.md)
- **ADR-0083** — [Delegated sub-agent sessions: persisted, listed, resumable, and swappable in place](adr-0083.md)
- **ADR-0137** — [A background command that ends wakes the session that started it](adr-0137.md)

### Extending the chat

- **ADR-0071** — [Lifecycle hooks, Claude-compatible, control protocol included](adr-0071.md)
- **ADR-0072** — [`LLMTask` and `LLMChatTask` expose the same knobs](adr-0072.md)
- **ADR-0090** — [Registries, managers, layered resolution, three configuration channels](adr-0090.md)
- **ADR-0100** — [A Stop hook judges whether the turn finished its job, and blocks it once when it did not](adr-0100.md)
- **ADR-0102** — [Optional chat features install through `LLMChatTask`'s extension points, configured when a session starts](adr-0102.md)
- **ADR-0104** — [Stream observers see an agent run's events beside the UI](adr-0104.md)
- **ADR-0108** — [The main agent and a delegated sub-agent message each other through the live-session registry, and every message names its sender](adr-0108.md)
- **ADR-0109** — [A conversation is renamed from its first message but keeps a stable key, and loading it restores its sub-agent sessions](adr-0109.md)
- **ADR-0154** — [A turn that ends with work in flight is waiting, not unfinished](adr-0154.md)

### Chat UI and rendering

- **ADR-0073** — [Todo progress reaches the user through a side channel](adr-0073.md)
- **ADR-0074** — [`ask_user_choice` with a text fallback](adr-0074.md)
- **ADR-0075** — [Shift+Tab cycles the mode, with a Termux fallback](adr-0075.md)
- **ADR-0077** — [Queued messages are editable entries, edited in place from the input field](adr-0077.md)
- **ADR-0078** — [Mid-turn messages queue, and Ctrl+G steers them into the live run](adr-0078.md)
- **ADR-0116** — [A send-now action hands the queue to the live run, falling back to cancelling the turn](adr-0116.md)
- **ADR-0123** — [A send-now key moves a running Shell aside, so the message is read in the same turn](adr-0123.md)
- **ADR-0132** — [A send-now key moves a running delegation aside, so the message is read in the same turn](adr-0132.md)
- **ADR-0079** — [LaTeX math renders as Unicode via masked pre-parse, not a Rich `Markdown` subclass](adr-0079.md)
- **ADR-0080** — [Mermaid renders as Unicode diagram art via `termaid`; PlantUML stays deferred](adr-0080.md)
- **ADR-0081** — [Web chat renders markdown/math/diagrams client-side; the non-interactive loop finalizes its output](adr-0081.md)
- **ADR-0093** — [A slash command is always offered; an unavailable one explains itself](adr-0093.md)
- **ADR-0106** — [A side question runs without tools, and its prompt says so](adr-0106.md)
- **ADR-0117** — [The `/btw` panel holds the focus while it is shown, and a typed character still starts a message](adr-0117.md)
- **ADR-0133** — [A panel that has something to say docks into the layout, and takes no rows it cannot paint](adr-0133.md)
- **ADR-0140** — [The UI contract is five roles, and a UI composes them](adr-0140.md)
- **ADR-0152** — [The session's goal and checklist are a panel you ask for, plus one badge](adr-0152.md)

### Voice and media

- **ADR-0076** — [Dictation is push-to-talk by command, plus a hands-free mode that answers approvals and can be talked over](adr-0076.md)
- **ADR-0082** — [Photo capture is a one-shot command with a pluggable backend, and carries no enable gate](adr-0082.md)
- **ADR-0113** — [Screen capture is a one-shot command plus an opt-in tool that always asks, through each platform's own capture program](adr-0113.md)
- **ADR-0114** — [Listening follows a change in the audio devices, and speech prebuffers against its own stutter](adr-0114.md)
- **ADR-0103** — [Speech reads a reply aloud as it streams or at the end, whole or summarized, and stops when talked over, written to, or answered](adr-0103.md)
- **ADR-0105** — [Barge-in guards against zrb's own voice instead of cancelling it](adr-0105.md)
- **ADR-0107** — [Voice runs on Pipecat's pipeline, and the meaning stays zrb's](adr-0107.md)
- **ADR-0128** — [Speech volume is a gain zrb applies to the samples it plays, named as a percentage or moved by a count of `+` and `-`](adr-0128.md)
- **ADR-0111** — [On macOS, dictation captures through the system's voice processing to take zrb's voice out](adr-0111.md)
- **ADR-0112** — [Emotion travels as an emoji in the text and leaves zrb as the `Emotion` hook](adr-0112.md)
- **ADR-0115** — [The microphone opens before the tone loads, and a heavy model's load spike lands outside the chat](adr-0115.md)
- **ADR-0145** — [A reply that forgot its spoken block is repaired at the ear, and the record is left alone](adr-0145.md)
- **ADR-0148** — [The page's voice and text box are one registered transport, and its routes are not settings](adr-0148.md)
- **ADR-0149** — [A voice reply is three fields, kept as the call the model wrote](adr-0149.md)

### Fleet administration

- **ADR-0110** — [Fleet tasks run through a label-selected `Host`/`Target` inventory, not a new task class](adr-0110.md)

🔖 [Documentation Home](../README.md)
