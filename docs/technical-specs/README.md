🔖 [Documentation Home](../README.md) > Technical Specs

# Technical Specifications

The exact internals behind the architecture pages: tables, file formats, algorithms and edge cases. Read a spec when you need the precise rule (a field's limits, a refusal's wording, the order of a pipeline). To understand why a part is shaped the way it is, read its [architecture](../architecture/README.md) page first; the specs do not repeat the design.

| Spec | What it pins down | Design page |
| --- | --- | --- |
| [Context Propagation](context-propagation.md) | The five `ContextVar` layers, scoping and inheritance rules, resource ownership, and the asyncio and thread-pool gotchas | [The System](../architecture/0-system/system.md), [Sub-agents](../architecture/2-extension-surface/sub-agents.md) |
| [LLM History Sanitization](llm-history-sanitization.md) | Provider inconsistencies, the three-step `sanitize_history()` pipeline, the retry fallbacks and the empty-completion guard | [History & Compaction](../architecture/3-peripheral-flow/history-and-compaction.md), [The LLM Turn](../architecture/1-spine/llm-turn.md) |
| [LLM Memory](llm-memory.md) | The persistent memory store: file formats, retrieval layers, the write verbs and the reviewer | [Hooks](../architecture/2-extension-surface/hooks.md), [Tools](../architecture/2-extension-surface/tools.md) |
| [LLM Notes Directory](llm-context.md) | The older `~/.zrb/llm-notes` layout, read once into memory by `zrb memory migrate` | [History & Compaction](../architecture/3-peripheral-flow/history-and-compaction.md) |

## Related

- [Architecture](../architecture/README.md): the design each spec is the detail of
- [Configuration](../configuration/README.md): the settings these mechanisms read
- [ADR index](../adr/README.md): the decisions behind them
- [Contributing](../contributing/README.md): how to change the code these specs describe

---

🔖 [Documentation Home](../README.md) > Technical Specs
