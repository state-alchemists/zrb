🔖 [Documentation Home](../README.md) > [Operations](README.md) > Upgrading

# Upgrading

What to change in an existing setup when you move to a newer zrb 4.x release. Only releases that need action are listed; anything not mentioned is source-compatible. Read the sections between your version and the one you are moving to.

Coming from 1.x, 2.x or 3.x? The older migration tables are in [Upgrading History](upgrading-history.md).

## Table of Contents

- [Upgrading to 4.18.0](#upgrading-to-4180)
- [Upgrading to 4.14.0](#upgrading-to-4140)
- [Upgrading to 4.13.0](#upgrading-to-4130)
- [Upgrading to 4.3.0](#upgrading-to-430)
- [Upgrading to 4.2.0](#upgrading-to-420)
- [Upgrading to 4.0.0](#upgrading-to-400)
- [Related](#related)

---

## Upgrading to 4.18.0

Three finish-nudge settings are retired, and startup reports them if they are set:

- `ZRB_LLM_FINISH_NUDGE_MODEL`
- `ZRB_LLM_HOOK_FINISH_NUDGE_MODEL`
- `ZRB_LLM_HOOK_FINISH_NUDGE_THINKING`

**Action:** unset them. The finish-nudge judge now forks the turn's cached request on the turn's own model and settings, so separate model and thinking overrides no longer apply.

---

## Upgrading to 4.14.0

Constructors and factory methods were normalized from `build_` to `create_` (ADR-0034):

| Before | After |
|---|---|
| `HookLoading.build_hook_configs` | `HookLoading.create_hook_configs` |
| `HookLoading.build_claude_format_configs` | `HookLoading.create_claude_format_configs` |
| `BaseTask.build_context` | `BaseTask.create_context` |
| `PartialRun.build_summary` | `PartialRun.create_summary` |
| `start_background_run(..., build_coro=...)` | `start_background_run(..., create_coro=...)` |

**Action:** if a custom `BaseTask` subclass overrode `build_context`, rename the override to `create_context`, or it is never called.

---

## Upgrading to 4.13.0

Three internal package paths changed for custom UIs and extensions:

| Before | After |
|---|---|
| `zrb.llm.presentation.ui.any_ui_display` / `_session` / `_tools` | `zrb.llm.presentation.ui.any_ui.display` / `.session` / `.tools` (or `zrb.llm.presentation.ui.any_ui`) |
| `zrb.llm.capabilities.tool.web.tools` | `zrb.llm.capabilities.tool.web.search_tool` / `.open_page` (or `zrb.llm.capabilities.tool.web`) |
| `KIND_DIARY`, `STATUS_ACTIVE`, `STATUS_RETIRED`, `split_document` from `zrb.llm.contracts.memory.store` | Import from `zrb.llm.contracts.memory.model` |

---

## Upgrading to 4.3.0

The minimum supported Python version is now **3.11.5** (up from 3.11.0, following `soupsieve` 4.1.4).

**Action:** upgrade any Python 3.11.0 to 3.11.4 interpreter before installing.

---

## Upgrading to 4.2.0

- **`PreToolUse` `updatedInput` replaces arguments instead of merging them.** Keys omitted from `updatedInput` are removed from the tool call. Return `{}` for no arguments, or omit `updatedInput` (`None`) to leave arguments untouched.
- **Self-review settings became finish-nudge settings.** Replace `ZRB_LLM_SELF_REVIEW_ENABLED`, `_TIMEOUT`, and `_MAX_TRACKED_TURNS` with `ZRB_LLM_FINISH_NUDGE_ENABLED`, `ZRB_LLM_FINISH_NUDGE_TIMEOUT`, and `ZRB_LLM_FINISH_NUDGE_MAX_TRACKED_TURNS`. `ZRB_LLM_SELF_REVIEW_MODEL` and `ZRB_LLM_SELF_REVIEW_MAX_ROUNDS` are retired.
- **Remote face page transport.** `ZRB_LLM_FACE_SERVER_URL` / `ZRB_LLM_FACE_SERVER_TOKEN` (and `AnyPageTransport` / `use_page_transport()`) configure a remote page's voice and text transport.

---

## Upgrading to 4.0.0

Two changes: the import paths, and the old setting names. Nothing behaves differently; the modules are the same modules at new paths.

### Paths

`zrb.llm` is sorted into five directories, one per layer, in layer order: `contracts/` (L0), `capabilities/` (L1), `engine/` (L2), `orchestration/` (L3), `presentation/` (L4). A module's layer is its first path segment, so there is no table to consult and no filename convention that grants a rank.

**There is no shim.** A compatibility package answering to `zrb.llm.ui` would have to import the package above it, which is the upward edge the move exists to remove. The old paths are deleted, and an import that names one raises `ModuleNotFoundError` at load, which is the clearest failure available.

| Before | After |
|---|---|
| `zrb.llm.config`, `zrb.llm.memory`, `zrb.llm.shared`, `zrb.llm.util` | `zrb.llm.contracts.<same>` |
| `zrb.llm.tool`, `.tool_call`, `.prompt`, `.hook`, `.permission`, `.approval`, `.sandbox`, `.history_manager`, `.skill`, `.lsp`, `.snapshot` | `zrb.llm.capabilities.<same>` |
| `zrb.llm.agent`, `zrb.llm.summarizer` | `zrb.llm.engine.<same>` |
| `zrb.llm.task`, `.subagent`, `.custom_command` | `zrb.llm.orchestration.<same>` |
| `zrb.llm.common_tools`, `zrb.llm.resumed_session` | `zrb.llm.orchestration.common_tools`, `zrb.llm.orchestration.resumed_session` |
| `zrb.llm.ui` | `zrb.llm.presentation.ui` |
| `zrb.llm.camera`, `.dictation`, `.emotion`, `.screenshot`, `.speech`, `.voice` | `zrb.llm.presentation.<same>` |

Two moves are what a custom UI or a plugin most often imported:

- **`from zrb.llm.ui import UIConfig`** is now `from zrb.llm.presentation.ui import UIConfig`. The object itself moved to `zrb.llm.contracts.config.ui_config` in 3.41.4; the re-export most code used travels with the UI package.
- **`zrb.llm.ui.any_ui`** is now `zrb.llm.presentation.ui.any_ui`. The `AnyUI*` protocols stayed beside the implementations that answer them, because moved down to `contracts/` they would import `presentation/` back at it.

`zrb`'s own public surface is unchanged: `from zrb import ...` names the same objects, and the lazy export map in `src/zrb/__init__.py` was repointed in the same change.

**Action for a plugin or a `zrb_init.py`:** search for `zrb.llm.` and check every hit against the table. Two shapes are easy to miss:

- A path built from parts, such as `"zrb", "llm", "task"` in a list or `"llm" / "ui"` in a `pathlib` expression. It never appears as a dotted name, so no search for `zrb.llm.task` finds it.
- A file that walks the source tree, such as `Path(__file__).parents[2] / "llm" / "ui"`. Test files of zrb's own needed one more level for each directory the move added.

### Retired speech settings

Three speech settings are retired and reported at startup with what replaced them:

| Retired | Replacement |
|---|---|
| `ZRB_LLM_SPEECH_SUMMARIZE_ABOVE_CHARS` | None. A reply is read whole, and a long one is no longer compressed |
| `ZRB_LLM_SPEECH_SUMMARY_MODEL` | `ZRB_LLM_SPEECH_REPAIR_MODEL` |
| `ZRB_LLM_SPEECH_SUMMARY_TIMEOUT` | `ZRB_LLM_SPEECH_REPAIR_TIMEOUT` |

The repair settings bound the one model call speech still makes. A reply's one breath is its `<spoken>` block. A reply that opened none is repaired at the end of the turn, and nothing else shortens what is read aloud.

### `SpeechConfig` takes keywords only

`SpeechConfig` used to accept its fields by position too. Retiring the three summary settings broke the premise of that rule, because they sat among the middle fields: `progress_interval`, `events`, `openai_model` and every field after them moved up three places. A call written against 4.0.0b1 would have set `progress_interval` from the `600` it meant for `summarize_above_chars`, and `openai_base_url` from what it meant for `progress_interval`.

Nothing in zrb builds one that way, and every example in these docs was already keyword. The constructor now refuses a positional argument outright, so no later field can be added or retired into a caller's argument by accident.

**Action:** if a `zrb_init.py` built `SpeechConfig` by position, name every field.

### The old setting names are gone

Release 3.35.0 renamed every on/off switch to `<x>_ENABLED` and kept the old spelling as a deprecated alias. Those aliases are gone in 4.0.0, and so are the `CFG.<old> = ...` assignments they carried. `ZRB_LLM_ENABLE_REWIND` is not read at all now, and startup says which name to use instead:

```text
ZRB_LLM_ENABLE_REWIND is no longer read and is ignored. Set ZRB_LLM_REWIND_ENABLED instead.
```

Every row of the [3.35.0 table](upgrading-history.md#upgrading-to-3350) is affected. The new names are the ones that release gave them, so the fix is a rename, not a rewrite. Thirty spellings were retired this way, including the two `ENABLE_*` names that never carried the `LLM_` prefix and `WEB_ENABLE_SECURE_COOKIES`.

## Related

- [Upgrading History](upgrading-history.md) — migration tables for 1.x, 2.x and 3.x
- [Changelog](../changelog/README.md) — everything that changed per release, including what needs no action
- [Installation → Upgrade](../get-started/installation.md#upgrade) — the commands that move the version
- [CI/CD → Which image tag should I use?](ci-cd.md#which-image-tag-should-i-use) — move a pinned tag on purpose
- [Environment Variables](../configuration/env-vars.md) — the current name of every setting

---

🔖 [Documentation Home](../README.md) > [Operations](README.md) > Upgrading
