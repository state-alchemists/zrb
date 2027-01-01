🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Which pattern do I reach for?

# Which pattern do I reach for?

A handful of patterns carry most of zrb. This page is a lookup table, not a tutorial — find the row that matches what you are adding, then read the ADR it names if you need the reasoning. Every row is enforced by a test or an ADR; nothing here is style preference.

| I am adding… | Use | Not | Why / enforced by |
| --- | --- | --- | --- |
| A scalar setting a user may set from the environment or `zrb_init.py` | An `EnvField` on the matching `config/mixins/*.py` mixin, with a `DEFAULT_<NAME>` | a constructor parameter, a module-level constant | ADR-0024 |
| A value that must not be read until run time | An `*Attr` type from `zrb/attr/type.py` plus `get_*_attr`, or a zero-arg callable | reading `CFG.X` in `__init__` or at module scope | ADR-0006, R3 |
| One more item in a collection users already extend (tools, prompts, skills, agents, hooks) | `append_X`/`add_X` on that family's registry | a new registry, a new constructor parameter | ADR-0197, ADR-0200, R5/R6 |
| A whole new family of user-extensible components | A registry + a manager + a `CFG` name-allowlist twin, all three | a bare module-level list | ADR-0197, ADR-0201 |
| Behavior that any unrelated class could mix in, reading only state it sets itself | A `*Mixin` class | a composed part | ADR-0044, R11 |
| Behavior that reads state only one host provides | A composed part, `<Owner><Aspect>` in a file named for the aspect, reached through the owner's **public** accessors | a Mixin, or inheritance | ADR-0044, ADR-0045; `test_boundaries.py` |
| A component a user may replace wholesale | An `Any*` ABC in `any_<thing>.py` **plus** a settable property on the host, typed more specifically than `typing.Any` | a constructor parameter alone | R8, R9 |
| Ambient state that must follow a run without being threaded through every call | A `ContextVar` plus a typed wrapper, re-exported from `zrb/contextvars.py` | a module global, `threading.local` | ADR-0004 |
| A new agent-callable tool | A module under `llm/capabilities/tool/`, **plus** registration in `llm/engine/agent/tool_seed.py` **and** a `tag(fn, Capability.X)` where the tool is defined | the module alone — it silently becomes `Capability.UNKNOWN`, denied in plan mode | `test/llm/orchestration/test_common_tools.py` |
| A new user-executable task | A module under `builtin/`, **plus** an import in `builtin/__init__.py` **and** an `__all__` entry | the module alone — it silently never appears in the CLI | `test/builtin/test_registration_completeness.py` |
| An error the **LLM** must recover from | A `[SYSTEM SUGGESTION]` prefix naming the actionable next step | a plain `ValueError` | ADR-0126, R10 |
| An error a **user** must fix | The setting name, the bad value, and the accepted values | `raise Exception`, or a message under 40 characters | R10 |
| A name for a function, variable or class | An A/HC/LC name — `prefix? + action + high context + low context?` — that is short, intuitive and descriptive, with one verb per meaning | a synonym (`fetch`, `build`), a contraction, a duplicated context, or a boolean that does not read as a question | ADR-0052, ADR-0053, ADR-0054; `test/architecture/test_bool_naming_ratchet.py` |
| An import of a heavy or cyclic dependency | An in-function import with a `# lazy: <reason>` tag matching one of the five categories in [Coding Conventions → Imports and lazy loading](coding-conventions.md#imports-and-lazy-loading) | a module-level import | `test_lazy_import_categories.py` |
| A name a plugin in another repository needs from zrb's LLM internals | A table row in the matching `zrb.plugin` facade (`__init__.py`, `ui.py` or `media.py`), a regenerated `test/plugin_api_snapshot.json` with a minor `PLUGIN_API_VERSION` bump, and a line in [`docs/agent/plugins.md`](../agent/plugins.md) | an import of the deep path in the plugin, or an `import zrb.plugin` anywhere under `src/zrb` | ADR-0203, ADR-0204; `test/test_plugin_api_contract.py`, `test/architecture/test_plugin_api_is_outbound_only.py`, `test_plugin_api_docs.py` |
| A decision a reasonable developer could make differently | An ADR in `docs/adr/`, and a **rewrite** of the record that owns the decision if one exists | a "supersedes ADR-NNNN" record | `docs/adr/README.md` |

## The one hard call: Mixin vs. part

Every row above is a lookup except this one, which is the one genuine judgement call in the codebase: both a `Mixin` and a part are "a class that adds behavior to a host," the rule is subtle, and it is unenforced by any single test on its own — it relies on the boundary tests plus review.

> **Ask: does this class read any attribute it does not itself set?**
>
> **No** — every piece of state it touches, it assigns. Then any class can mix it in, and it is a `*Mixin`. Examples: `BufferedOutputMixin`, the `CFG` mixins.
>
> **Yes** — it reads something only one host provides. Then it is a *part* of that host, and parts are **composed, not inherited**: the owner does `self._aspect = OwnerAspect(self)` and holds it as a named attribute, keeping single inheritance (`BaseTask`, `BaseUI`) only for a genuine is-a. Examples: `LLMTaskBuilding`, `ChatExecution`, `BaseUICommands`.

The rules for a part, in full:

- **Naming.** `<Owner><Aspect>`, in a file named for the aspect (`ChatExecution` in `task/chat/execution.py`). No `_mixin` suffix and no leading underscore on the class: parts are imported across modules, so "module-private" would be a false claim.
- **How a part reaches what it needs**, cheapest first. Plain data → pass it as an argument. One sibling's behavior → hold that sibling. Behavior spread across siblings or the owner, or state the owner may reassign through a public setter → hold the owner, and read it **only** through a public property or method. If the owner has no public accessor for that state, add one; that one line is the point, not a step to skip. The constructor parameter is typed as the real owner or sibling class, so the type checker verifies every access — no `TYPE_CHECKING` host-contract blocks.
- **Never cross a `_` name on another object** — no `self._owner._x`, no `self._part._method()`, no `self._part._sub`. If the thing on the other side needs reaching, expose it (rename it public or add an accessor). This holds in tests too: cross-object private access in `test/` should be zero.
- **A part outside code needs is a public attribute, not a wall of forwarders.** `self.usage = BaseUIUsage()`, and callers write `ui.usage.session_token_usage`. A one-line delegator on the owner is only for when the owner's own surface is the contract: a name `AnyUI` declares, a documented extension hook (`BaseUI.accumulate_usage`, listed in `docs/agent/custom-ui.md`), or a method whose signature the owner adapts. A getter-plus-setter pair that exists only so a sibling part can reach the owner's state is not that — it turns private state into permanent public API; the part is the better name.
- **Inside the owner, call `self._part.method()` directly.** A delegator the owner writes to call its own part is indirection with no reader. If only tests reach a part, make the part public (`self.output`) rather than adding a forwarder.
- **Public or private.** A method the owner calls by name, a sibling declares, a subclass overrides or a test names is public (`LLMTaskHistory.get_conversation_name`, `LLMTaskBuilding.get_model`). A name is private only when nothing outside its own class ever names it.
- **`_base_` prefix.** On a class users subclass (`BaseTask`, `BaseUI`), a part only the owner reaches is stored as `self._base_<aspect>` (`_base_execution`, `_base_commands`). A subclass author will independently reach for the short obvious name, and `super().__init__()` runs first, so their assignment silently wins with no error. Parts outside code needs stay bare and public (`ui.usage`, `ui.confirmation`, `ui.persona`). Plain scalar or resource fields (`_name`, `_model`) need no prefix — only composed part instances.

This section is the canonical statement of the rule; ADR-0044 and ADR-0045 record the decision and [Coding Conventions](coding-conventions.md#the-shape-of-the-code) gives the short form. Do not paraphrase loosely — the no-private-crossing rule is enforced by `test/architecture/test_boundaries.py::test_no_part_reaches_another_objects_private_state`, so getting the wording wrong sends someone into a failing test with no explanation. The `_base_` rule has no test; it is held in review.

## Related

- [Framework Conventions (R1–R13)](framework-conventions.md): the test-enforced rules behind the rows
- [Coding Conventions](coding-conventions.md): naming, imports, layout and tests
- [Code Map](code-map.md): where the module for a new piece of code belongs
- [Extending zrb](../extending-zrb.md): the user-facing extension points, when you are extending rather than changing zrb
- [ADR index](../adr/README.md): the reasoning behind each row
- [Glossary](glossary.md): Mixin, part, registry and seam defined
- [Maintainer Guide](maintainer-guide.md): running the tests that enforce each row
- [Context Propagation](../technical-specs/context-propagation.md): the `ContextVar` layers, when you add ambient state

---

🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Which pattern do I reach for?
