🔖 [Documentation Home](../README.md) > Architecture

# Architecture

This section is the design of zrb. It explains what problem each part solves and which principles shape it, then shows where those principles live in the code. It's written for a **new maintainer**: someone who wants to understand zrb well enough to change it.

The design is the source. The [ADRs](../adr/README.md) record each decision in detail, and the code carries the decisions out. These pages connect the two.

Three pages answer three different questions: this section is the *why*, the [Code Map](../contributing/code-map.md) is the *where*, and the [Change Map](change-map.md) is the symptom-to-file lookup.

## Table of Contents

- [In one breath](#in-one-breath)
- [Where to start](#where-to-start)
- [How each page reads](#how-each-page-reads)
- [The four tiers](#the-four-tiers)
- [Reading paths](#reading-paths)
- [Editing these pages](#editing-these-pages)
- [Where the rest lives](#where-the-rest-lives)

## In one breath

Six boxes. A shell command or a web request resolves a task; the task runs; one kind of task is a chat; the chat builds an agent; the agent reaches tools, the UI, prompts and hooks. One task engine — everything else is either a way to start a task or something a task can reach into.

Five layers on the LLM side, and an arrow only ever points down. **Presentation** is what a person sees and hears. **Orchestration** is where one message becomes a run. The **engine** is one agent turn, plus the compaction that keeps a long history inside the window. **Capabilities** are the parts a turn plugs into: tools, prompts, hooks, permissions, approval, sandbox. The **floor** is the vocabulary everything speaks — the shared module and the any-prefixed contracts, config, memory — and it is the only place a lower layer may stand.

Hold those two paragraphs and one rule — one direction, talk to contracts — and any file name can be placed in the map. Everything else in this section is detail hanging under one of them.

## Where to start

Read [The System](0-system/system.md) first. It's one page with one map and the rules that hold everywhere. Then read the spine: [The Task Model](1-spine/task-model.md), [Task Execution](1-spine/task-execution.md) and [The LLM Turn](1-spine/llm-turn.md). That's under an hour, and everything else in this section builds on it.

## How each page reads

Every page opens with one line naming the single idea to take away, then has the same two halves, so you can stop after the first. The shape is checked, so you can rely on it.

**Design: why it is shaped this way.** This half changes rarely.

- *The problem*: the forces that make this part hard.
- *Principles*: the three to five decisions that answer those forces, each linked to the ADR that records it.
- *Invariants*: what must stay true, what breaks if it doesn't, and the test that guards it.

**Realization: where it is in the code.** This half changes often.

- *The parts*: a map, then a table of the classes and functions involved.
- *How it runs*: the common path, with a diagram or two.
- *Variations*: the cases that take a different route. A page with more to say may add one section of its own here, and only here — before *Change it here*, never after it.
- *Change it here*: what you want to do, which file to open, and which test to run. Always the last subsection of Realization, and every row names a test.

Read Design to understand a part. Read Realization when you're about to change it. Every page then closes with *See Also*, the two or three pages to read next — the only section allowed after Realization. Its list of links, and then the breadcrumb, are the last things on the page, so you always know where a page ends.

## The four tiers

The pages go from general to specific. Each tier is useful on its own, and each is a directory, numbered so a listing reads in order.

| Tier | The question it answers | Pages |
| --- | --- | --- |
| **0 · System** `0-system/` | What are the parts, and what must never break? | [The System](0-system/system.md), [Bootstrap](0-system/bootstrap.md) |
| **1 · Spine** `1-spine/` | How does work flow, end to end? | [The Task Model](1-spine/task-model.md), [Task Execution](1-spine/task-execution.md), [The LLM Turn](1-spine/llm-turn.md) |
| **2 · Extension surface** `2-extension-surface/` | How do I add or change behaviour? | [Tools](2-extension-surface/tools.md), [UI](2-extension-surface/ui.md), [Prompts](2-extension-surface/prompts.md), [Hooks](2-extension-surface/hooks.md), [Config](2-extension-surface/config.md), [Sub-agents](2-extension-surface/sub-agents.md), [Skills & Commands](2-extension-surface/skills-and-commands.md) |
| **3 · Peripheral flow** `3-peripheral-flow/` | How does this one feature work? | [Web Requests](3-peripheral-flow/web-requests.md), [Tool Call & Approval](3-peripheral-flow/tool-call-approval.md), [Sandbox Enforcement](3-peripheral-flow/sandbox-enforcement.md), [History & Compaction](3-peripheral-flow/history-and-compaction.md), [MCP & LSP Servers](3-peripheral-flow/mcp-and-lsp.md), [Dictation & Barge-in](3-peripheral-flow/dictation-barge-in.md), [Voice on Pipecat](3-peripheral-flow/voice-on-pipecat.md) |

Tier 2 holds the parts that change most often. If you have one hour, spend it there.

## Reading paths

| If you are… | Read |
| --- | --- |
| New, with ten minutes | [The System](0-system/system.md), then the one Tier 2 page for the thing you are touching |
| Asking what runs at import, or in what order `zrb llm chat` starts | [Bootstrap](0-system/bootstrap.md), a startup timeline with every import-time registration |
| New, with an hour | [The System](0-system/system.md) → [The Task Model](1-spine/task-model.md) → [Task Execution](1-spine/task-execution.md) → [The LLM Turn](1-spine/llm-turn.md) |
| Following one `zrb llm chat` message through the code | [LLM Chat Request Lifecycle](../llm/llm-chat-lifecycle.md), a code tour that complements [The LLM Turn](1-spine/llm-turn.md)'s design |
| Chasing a bug | [Change Map](change-map.md), which goes from a symptom to the file that causes it |
| About to own an area | that area's page: Design first, then the code its Realization names |
| Reviewing a design change | the page's Principles, then the ADRs they link |
| Writing a task or a tool, not changing zrb | the user guides instead: start at [Documentation Home](../README.md) |

## Editing these pages

A new page goes in the directory of its tier and gets a row in the table above. It then follows a fixed skeleton, which the shape guard checks: the header line, one line naming the single idea, the two halves, and the `See Also` section that closes the page.

- **The header line** repeats the tier and adds what the page covers (`Code:` — one or more backticked repository paths, each checked to resolve) and what to read first (`Read first:` — a relative link, or the sentence saying there is nothing before it, on the first page), separated by `·`. Without them, a reader who arrived from the Change Map holds a file and no page that explains it.
- **Design** uses words that would survive a refactor. It names no private symbols. Every principle links its ADR, and every invariant names its test or is marked **unpinned**.
- **Realization** names real symbols, so it changes along with the code. Every backticked path and identifier is checked against `src/` and `test/`. If you rename something a page mentions, the build fails until you update the page.
- **Change it here** closes Realization, and every row names the test to run. Nothing follows it inside the half, and only `See Also` follows the half, which is what lets a page add a section of its own earlier without the reader losing the end.

When a principle changes, update its ADR first, then the page.

Three guards keep this section honest, each with a docstring explaining why its rules exist: `test/architecture/test_architecture_docs.py` holds the shape and the diagram limits (at most 120 columns, at most four participants); `test/architecture/test_architecture_doc_symbols.py` holds the truth check (every path, identifier and lifeline a page names still exists under `src/` or `test/`); `test/architecture/test_doc_code_references.py` holds the paths and links every live doc cites.

## Where the rest lives

| Question | Look at |
| --- | --- |
| Why was this specific decision made? | `docs/adr/`, in the record that owns it |
| What is the philosophy behind the whole shape? | [Architecture, Philosophy & Conventions](../contributing/architecture.md) |
| What rules must my code follow? | [Framework Conventions](../contributing/framework-conventions.md) (R1–R13), then [Coding Conventions](../contributing/coding-conventions.md) |
| What are the exact tables and edge cases? | `docs/technical-specs/` |
| Where does the code live? | [Code Map](../contributing/code-map.md) |
| How do I branch, open a PR and get it green? | [Agent Workflow](../contributing/agent-workflow.md) |
| How do I use this feature? | the guides in `docs/llm/`, `docs/core-concepts/` and `docs/task-types/` |
| What happens, call by call, when one chat message runs? | [LLM Chat Request Lifecycle](../llm/llm-chat-lifecycle.md) — a code tour; these pages are the design it follows |

🔖 [Documentation Home](../README.md) > Architecture
