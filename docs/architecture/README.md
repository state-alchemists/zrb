🔖 [Documentation Home](../README.md) > Architecture

# Architecture

The design of zrb: the context it lives in, the forces that shaped it, and then one page per part, from the whole system down to a single feature. Written for a new maintainer, or an extender who wants to know why a seam sits where it does.

The design is the source. The [ADRs](../adr/README.md) record each decision in detail and the code carries the decisions out; these pages connect the two.

## Table of Contents

- [Context](#context)
  - [What zrb is for](#what-zrb-is-for)
  - [Who uses it](#who-uses-it)
  - [The system in its surroundings](#the-system-in-its-surroundings)
  - [Quality goals and constraints](#quality-goals-and-constraints)
  - [The forces behind the design](#the-forces-behind-the-design)
  - [The shape in one breath](#the-shape-in-one-breath)
- [Where to start](#where-to-start)
- [How each page reads](#how-each-page-reads)
- [The four tiers](#the-four-tiers)
- [Reading paths](#reading-paths)
- [Editing these pages](#editing-these-pages)
- [Where the rest lives](#where-the-rest-lives)
- [Related](#related)

## Context

### What zrb is for

Zrb (Zaruba) is a Python framework for automation, with a coding agent built on top of it. You describe work as tasks in plain Python, wire them into a graph, and run that graph from a terminal, a browser or a CI job. One of the tasks is a chat with an LLM agent that can read, edit and run things on your machine.

The two halves share one engine on purpose. A deploy pipeline and an agent loop both wait on processes, services and streams, and both need inputs, environment, retries and a UI. Building them on one task model means the agent is a task you can put in a pipeline, and a pipeline is something the agent can run.

### Who uses it

Each role reaches zrb through a different door, and each door is a different part of the docs:

| Role | What they do | Start at |
| --- | --- | --- |
| **Task author** | Writes `zrb_init.py` with tasks, inputs and groups | [Tasks](../tasks/README.md) |
| **Agent user** | Talks to `zrb llm chat` in a terminal or browser | [Agent](../agent/README.md) |
| **Extender** | Adds a tool, hook, skill, UI, provider setting or plugin without forking zrb | [Extending zrb](../extending-zrb.md) |
| **Operator** | Serves the web UI, runs zrb in CI, white-labels it | [Operations](../operations/README.md) |
| **Maintainer** | Changes zrb itself | [Contributing](../contributing/README.md), then the tiers below |

### The system in its surroundings

Zrb sits between the people and jobs that start it and the systems it drives. Everything outside the `zrb` box is something zrb talks to but does not own.

```mermaid
flowchart LR
    Shell([Shell user]) --> Zrb
    Browser([Browser user]) --> Zrb
    CI([CI job]) --> Zrb
    Zrb[zrb] --> LLM([LLM providers])
    Zrb --> MCP([MCP servers])
    Zrb --> LSP([LSP servers])
    Zrb --> FS([Filesystem and git])
    Zrb --> HW([Audio and camera])
```

| Outside the box | What zrb does with it | Where the boundary is explained |
| --- | --- | --- |
| **Shell user** | Starts a task or the chat from a terminal | [Task Execution](1-spine/task-execution.md), [UI](2-extension-surface/ui.md) |
| **Browser user** | Runs tasks and chats through the web server | [Web Requests](3-peripheral-flow/web-requests.md) |
| **CI job** | Runs a task non-interactively, with no UI and no prompts | [CI/CD](../operations/ci-cd.md) |
| **LLM providers** | Receive prompts and return streamed replies; zrb is vendor-neutral | [The LLM Turn](1-spine/llm-turn.md), [Config](2-extension-surface/config.md) |
| **MCP servers** | Supply extra tools over the Model Context Protocol | [MCP & LSP Servers](3-peripheral-flow/mcp-and-lsp.md) |
| **LSP servers** | Supply code intelligence (definitions, diagnostics) to tools | [MCP & LSP Servers](3-peripheral-flow/mcp-and-lsp.md) |
| **Filesystem and git** | The agent's workspace: files it reads and edits, repositories it snapshots. Guarded by permissions and a sandbox | [Sandbox Enforcement](3-peripheral-flow/sandbox-enforcement.md), [Tool Call & Approval](3-peripheral-flow/tool-call-approval.md) |
| **Audio and camera** | Microphone, speakers and camera for voice chat and photos | [Dictation & Barge-in](3-peripheral-flow/dictation-barge-in.md), [Voice on Pipecat](3-peripheral-flow/voice-on-pipecat.md) |

### Quality goals and constraints

What the design optimises for, in rough order of how often it wins an argument:

| Goal | What it means in practice | Held by |
| --- | --- | --- |
| **Pure Python, no DSL** | A task is a Python object; no YAML, no template language for logic | [ADR-0001](../adr/adr-0001.md) |
| **Async by default** | One `asyncio` engine; concurrency and cancellation are native | [ADR-0003](../adr/adr-0003.md) |
| **Fast start-up** | `zrb --help` loads no agent framework or audio stack; heavy imports are lazy and each says why | [ADR-0042](../adr/adr-0042.md), [Bootstrap](0-system/bootstrap.md) |
| **Provider-agnostic** | No feature depends on one vendor's API; zrb keeps its own model-capability registry | [ADR-0061](../adr/adr-0061.md), [ADR-0064](../adr/adr-0064.md) |
| **Safe on a real machine** | Every tool call passes permission rules and an optional sandbox, and a person can veto it | [ADR-0147](../adr/adr-0147.md), [ADR-0159](../adr/adr-0159.md) |
| **Stable public surface** | `zrb.__all__` and the plugin facade are pinned by snapshots; breaking them is a deliberate, announced act | [ADR-0203](../adr/adr-0203.md), [ADR-0204](../adr/adr-0204.md), [Coding Conventions → Public API](../contributing/coding-conventions.md#public-api) |
| **Extensible without forking** | Tools, hooks, skills, UIs and prompts plug in through registries and contracts | [ADR-0197](../adr/adr-0197.md), [ADR-0002](../adr/adr-0002.md) |
| **Easy to change** | One job per module, layers that only point down, tests that guard the shape | [ADR-0047](../adr/adr-0047.md), [ADR-0056](../adr/adr-0056.md) |

Constraints that are not negotiable:

- **Python only.** Everything is plain Python; provider SDKs, voice and the browser tools are optional extras, so a bare install stays small.
- **One distribution.** A single Poetry-managed package, not a set of plugins glued at install time ([ADR-0041](../adr/adr-0041.md)).
- **Configuration from the environment.** Settings come from environment variables through one `CFG` object, so the same task behaves the same in a shell, a container and a CI job ([ADR-0023](../adr/adr-0023.md)).
- **Loopback by default.** The web server does not listen beyond the local machine unless it is secured ([ADR-0034](../adr/adr-0034.md), [ADR-0035](../adr/adr-0035.md)).

### The forces behind the design

Each force below pulled the design in one direction. The ADR holds the decision, the alternatives rejected and the files that carry it out.

**Authoring**
- **People want real programming constructs.** Loops, conditionals and libraries beat a YAML pipeline that reinvents them badly, so tasks are Python and dependencies read as `a >> b` ([ADR-0001](../adr/adr-0001.md), [ADR-0007](../adr/adr-0007.md)).
- **Attributes must stay lazy.** A value such as an environment default is only known at run time, so attributes are deferred and rendering is opt-in through `Tpl` ([ADR-0006](../adr/adr-0006.md)).
- **Context is needed everywhere.** Threading the session, UI and policy through every signature clutters the API, so ambient state travels in `ContextVar`s, and a sub-agent inherits it ([ADR-0004](../adr/adr-0004.md)).
- **Data access should read well.** `ctx.env.MY_VAR` beats `ctx.env.get("MY_VAR")`, so `ctx.env`, `ctx.input` and `ctx.xcom` are `DotDict`s ([ADR-0022](../adr/adr-0022.md)).

**Structure**
- **Callers must not care about implementations.** Code is written against `Any*` contracts, each kept in `any_<thing>.py` beside the package that owns the concept. That makes mocking easy and lets power users swap an implementation ([ADR-0002](../adr/adr-0002.md)).
- **Big classes rot.** Large classes are composed from parts with explicit collaborators instead of stacked mixins ([ADR-0044](../adr/adr-0044.md)).
- **The LLM stack is large.** It is cut into five layers that only point down, with small contracts and seams so a lower layer never imports a higher one ([ADR-0047](../adr/adr-0047.md)).
- **Start-up time is a feature.** Heavy dependencies load on first use ([ADR-0041](../adr/adr-0041.md)).

**Running**
- **One definition, several ways to start it.** The CLI and the web server resolve a path in the same group tree and call the same run method ([ADR-0032](../adr/adr-0032.md)).
- **Failures must point at the user's code.** A task remembers where it was declared, and cancellation is re-raised after cleanup, never swallowed ([ADR-0018](../adr/adr-0018.md), [ADR-0019](../adr/adr-0019.md)).
- **A run needs state with clear owners.** Shared data, the session and a per-task context each have one owner and one lifetime ([ADR-0020](../adr/adr-0020.md)).

**The agent**
- **The agent acts on a real machine.** Permission rules, approval and a two-layer sandbox sit on every tool call ([ADR-0147](../adr/adr-0147.md), [ADR-0159](../adr/adr-0159.md)).
- **Long conversations outgrow the window.** zrb owns the history and compacts it in two tiers ([ADR-0077](../adr/adr-0077.md)).
- **The provider's cache is money.** The system prompt prefix is kept byte-stable so prefix caching works ([ADR-0103](../adr/adr-0103.md)).
- **Users already have a Claude setup.** Skills, agents and hooks follow the Claude-compatible layout ([ADR-0112](../adr/adr-0112.md), [ADR-0189](../adr/adr-0189.md)).
- **Everyone extends the chat differently.** Registries, managers and three configuration channels cover the cases without a fork ([ADR-0197](../adr/adr-0197.md), [ADR-0205](../adr/adr-0205.md)).

### The shape in one breath

Six boxes. A shell command or a web request resolves a task; the task runs; one kind of task is a chat; the chat builds an agent; the agent reaches tools, the UI, prompts and hooks. There is one task engine. Everything else is either a way to start a task or something a task can reach into.

The LLM side has five layers, and an arrow only ever points down:

- **Presentation** is what a person sees and hears.
- **Orchestration** is where one message becomes a run.
- **Engine** is one agent turn, plus the compaction that keeps a long history inside the window.
- **Capabilities** are the parts a turn plugs into: tools, prompts, hooks, permissions, approval, sandbox.
- **Floor** (contracts) is the vocabulary everything speaks: the shared module, the `Any*` contracts, config and memory. It is the only place a lower layer may stand.

Hold those two paragraphs and one rule, *one direction, talk to contracts*, and any file name can be placed in the map. [The System](0-system/system.md) draws it.

## Where to start

Read [The System](0-system/system.md) first: one page, one map, and the rules that hold everywhere. Then read the spine: [The Task Model](1-spine/task-model.md), [Task Execution](1-spine/task-execution.md) and [The LLM Turn](1-spine/llm-turn.md). That is under an hour, and everything else in this section builds on it.

## How each page reads

Every tier page opens with one line naming the single idea to take away, then has two halves, so you can stop after the first. The shape is checked by a test, so you can rely on it.

**Design: why it is shaped this way.** This half changes rarely.

- **The problem**: the forces that make this part hard.
- **Principles**: the three to five decisions that answer those forces, each linked to the ADR that records it.
- **Invariants**: what must stay true, what breaks if it does not, and the test that guards it.

**Realization: where it is in the code.** This half changes often.

- **The parts**: a map, then a table of the classes and functions involved.
- **How it runs**: the common path, with a diagram or two.
- **Variations**: the cases that take a different route. A page with more to say may add one section of its own here, and only here, before *Change it here*.
- **Change it here**: what you want to do, which file to open, and which test to run. Always the last subsection of Realization, and every row names a test.

Read Design to understand a part. Read Realization when you are about to change it. Every page then closes with *See Also*, the two or three pages to read next.

## The four tiers

The pages go from general to specific. Each tier is a directory, numbered so a listing reads in order.

| Tier | The question it answers | Pages |
| --- | --- | --- |
| **0 · System** `0-system/` | What are the parts, and what must never break? | [The System](0-system/system.md), [Bootstrap](0-system/bootstrap.md) |
| **1 · Spine** `1-spine/` | How does work flow, end to end? | [The Task Model](1-spine/task-model.md), [Task Execution](1-spine/task-execution.md), [The LLM Turn](1-spine/llm-turn.md) |
| **2 · Extension surface** `2-extension-surface/` | How do I add or change behaviour? | [Tools](2-extension-surface/tools.md), [UI](2-extension-surface/ui.md), [Prompts](2-extension-surface/prompts.md), [Hooks](2-extension-surface/hooks.md), [Config](2-extension-surface/config.md), [Sub-agents](2-extension-surface/sub-agents.md), [Skills & Commands](2-extension-surface/skills-and-commands.md) |
| **3 · Peripheral flow** `3-peripheral-flow/` | How does this one feature work? | [Web Requests](3-peripheral-flow/web-requests.md), [Tool Call & Approval](3-peripheral-flow/tool-call-approval.md), [Sandbox Enforcement](3-peripheral-flow/sandbox-enforcement.md), [History & Compaction](3-peripheral-flow/history-and-compaction.md), [MCP & LSP Servers](3-peripheral-flow/mcp-and-lsp.md), [Dictation & Barge-in](3-peripheral-flow/dictation-barge-in.md), [Voice on Pipecat](3-peripheral-flow/voice-on-pipecat.md) |

Two navigation pages sit beside the tiers: the [Change Map](change-map.md) (symptom or intent to file) and the [Chat Request Tour](chat-request-tour.md) (one chat message, call by call).

Tier 2 holds the parts that change most often. If you have one hour, spend it there.

## Reading paths

| If you are… | Read |
| --- | --- |
| New, with ten minutes | [The System](0-system/system.md), then the one Tier 2 page for the thing you are touching |
| New, with an hour | [The System](0-system/system.md), then [The Task Model](1-spine/task-model.md), [Task Execution](1-spine/task-execution.md), [The LLM Turn](1-spine/llm-turn.md) |
| Asking what runs at import, or in what order `zrb llm chat` starts | [Bootstrap](0-system/bootstrap.md), a startup timeline with every import-time registration |
| Following one `zrb llm chat` message through the code | [Chat Request Tour](chat-request-tour.md), a code tour that complements the design in [The LLM Turn](1-spine/llm-turn.md) |
| Chasing a bug | [Change Map](change-map.md), which goes from a symptom to the file that causes it |
| About to own an area | That area's page: Design first, then the code its Realization names |
| Reviewing a design change | The page's Principles, then the ADRs they link |
| Extending zrb, not changing it | [Extending zrb](../extending-zrb.md), then the guide it points to |

## Editing these pages

A new page goes in the directory of its tier and gets a row in the tier table above. It then follows a fixed skeleton, which the shape guard checks: the header line, one line naming the single idea, the two halves, and the `See Also` section that closes the page.

- **The header line** repeats the tier and adds what the page covers (`Code:`, one or more backticked repository paths, each checked to resolve) and what to read first (`Read first:`, a relative link, or the sentence saying there is nothing before it on the first page), separated by `·`. Without them, a reader who arrived from the Change Map holds a file and no page that explains it.
- **Design** uses words that would survive a refactor and names no private symbols. Every principle links its ADR, and every invariant names its test or is marked **unpinned**.
- **Realization** names real symbols, so it changes along with the code. Every backticked path and identifier is checked against `src/` and `test/`; rename something a page mentions and the build fails until the page follows.
- **Change it here** closes Realization, and every row names the test to run. Only `See Also` follows the half.

When a principle changes, update its ADR first, then the page. The general house style (breadcrumbs, headings, bullets versus prose) is in [Writing Docs](../contributing/writing-docs.md).

Three guards keep this section honest, each with a docstring explaining why its rules exist:

- `test/architecture/test_architecture_docs.py` holds the shape and the diagram limits (at most 120 columns, at most four participants).
- `test/architecture/test_architecture_doc_symbols.py` holds the truth check: every path, identifier and lifeline a page names still exists under `src/` or `test/`.
- `test/architecture/test_doc_code_references.py` holds the paths and links every live doc cites.

## Where the rest lives

| Question | Look at |
| --- | --- |
| Why was this specific decision made? | `docs/adr/`, in the record that owns it |
| What rules must my code follow? | [Framework Conventions](../contributing/framework-conventions.md) (R1–R13), then [Coding Conventions](../contributing/coding-conventions.md) |
| What are the exact tables and edge cases? | [Technical Specs](../technical-specs/README.md) |
| Where does the code live? | [Code Map](../contributing/code-map.md) |
| Which file do I open for this symptom? | [Change Map](change-map.md) |
| What happens, call by call, when one chat message runs? | [Chat Request Tour](chat-request-tour.md) |
| How do I branch, open a PR and get it green? | [Agent Workflow](../contributing/agent-workflow.md) |
| How do I use or extend this feature? | The guides in [Tasks](../tasks/README.md), [Agent](../agent/README.md) and [Operations](../operations/README.md), and the [Extending zrb](../extending-zrb.md) hub |

## Related

- [Code Map](../contributing/code-map.md): where code lives, by directory
- [Change Map](change-map.md): from a symptom or intent to the file
- [Technical Specs](../technical-specs/README.md): the exact internals behind these pages
- [ADR index](../adr/README.md): the decision behind each principle
- [Coding Conventions](../contributing/coding-conventions.md): the rules the design imposes on new code
- [Extending zrb](../extending-zrb.md): the user-facing side of the extension surface
- [Glossary](../contributing/glossary.md): what the terms used here mean
- [Maintainer Guide](../contributing/maintainer-guide.md): setup, the gate and the doc guards

---

🔖 [Documentation Home](../README.md) > Architecture
