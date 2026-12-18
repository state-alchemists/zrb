🔖 [Documentation Home](../README.md) > Technical Specs

# Technical Specifications

Deep-dive specifications for Zrb's internal mechanisms and storage formats.

| Document | Scope |
|----------|-------|
| [Context Propagation](context-propagation.md) | The five `ContextVar` layers, scoping and inheritance rules, resource ownership, and asyncio/thread-pool gotchas |
| [LLM History Sanitization](llm-history-sanitization.md) | Provider inconsistencies, the three-step `sanitize_history()` pipeline, OpenAI serializer patch, retry fallbacks, and empty-completion guard |
| [LLM Memory](llm-memory.md) | Persistent memory store design (`src/zrb/llm/contracts/memory/`), file formats, retrieval layers, writing verbs, and reviewer mechanics |
| [LLM Notes Directory (Historical)](llm-context.md) | Legacy `~/.zrb/llm-notes` layout kept documented for one-time migration into memory (`zrb memory migrate`) |

---

🔖 [Documentation Home](../README.md) > Technical Specs
