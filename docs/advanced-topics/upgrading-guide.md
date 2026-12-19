🔖 [Documentation Home](../README.md) > [Advanced Topics](./) > Upgrading Guide

# Upgrading Guide

What to change in an existing setup when moving to a newer Zrb 4.x release. Only the releases that need action are listed — anything not mentioned here is source-compatible.

Upgrading from 1.x, 2.x, or 3.x? Pre-4.0 migration tables are archived in [Upgrading History (1.x–3.x)](upgrading-history.md).

## Table of Contents

- [Upgrading to 4.18.0](#upgrading-to-4180)
- [Upgrading to 4.14.0](#upgrading-to-4140)
- [Upgrading to 4.13.0](#upgrading-to-4130)
- [Upgrading to 4.3.0](#upgrading-to-430)
- [Upgrading to 4.2.0](#upgrading-to-420)
- [Upgrading to 4.0.0](#upgrading-to-400)
- [Pre-4.0 Releases (1.x–3.x)](upgrading-history.md)

---

## Upgrading to 4.18.0

Three finish-nudge settings are retired and reported at startup: `ZRB_LLM_FINISH_NUDGE_MODEL`, `ZRB_LLM_HOOK_FINISH_NUDGE_MODEL`, and `ZRB_LLM_HOOK_FINISH_NUDGE_THINKING`. The finish-nudge judge now forks the turn's cached request on the turn's own model and settings, so separate model/thinking overrides no longer apply. Unset those variables from your environment.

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

If a custom `BaseTask` subclass overrode `build_context`, rename the override to `create_context` so it is still called.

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

The minimum supported Python version is now **3.11.5** (up from 3.11.0, following `soupsieve` 4.1.4). Upgrade Python 3.11.0–3.11.4 interpreters before installing.

---

## Upgrading to 4.2.0

- **`PreToolUse` `updatedInput` replaces arguments instead of merging them.** Keys omitted from `updatedInput` are removed from the tool call. Return `{}` for no arguments, or omit `updatedInput` (`None`) to leave arguments untouched.
- **Self-review settings became finish-nudge settings.** Replace `ZRB_LLM_SELF_REVIEW_ENABLED`, `_TIMEOUT`, and `_MAX_TRACKED_TURNS` with `ZRB_LLM_FINISH_NUDGE_ENABLED`, `ZRB_LLM_FINISH_NUDGE_TIMEOUT`, and `ZRB_LLM_FINISH_NUDGE_MAX_TRACKED_TURNS`. `ZRB_LLM_SELF_REVIEW_MODEL` and `ZRB_LLM_SELF_REVIEW_MAX_ROUNDS` are retired.
- **Remote face page transport.** `ZRB_LLM_FACE_SERVER_URL` / `ZRB_LLM_FACE_SERVER_TOKEN` (and `AnyPageTransport` / `use_page_transport()`) configure a remote page's voice and text transport.

---

## Upgrading to 4.0.0

Two changes: the import paths, and the old setting names. `zrb.llm` is sorted into five directories, one per layer, and every unit that used to sit at the top of the package has moved into one of them. Nothing behaves differently; the modules are the same modules at new paths.

**The five directories**, in layer order: `contracts/` (L0), `capabilities/` (L1), `engine/` (L2), `orchestration/` (L3), `presentation/` (L4). A module's layer is now its first path segment, so there is no table to consult and no filename convention that grants a rank.

**There is no shim.** A compatibility package answering to `zrb.llm.ui` would have to import the package above it, which is the upward edge the move exists to remove, so the old paths are deleted rather than aliased. An import that names one of them raises `ModuleNotFoundError` — immediately, at load, which is the clearest failure available.

### Paths

| Before | After |
|---|---|
| `zrb.llm.config`, `zrb.llm.memory`, `zrb.llm.shared`, `zrb.llm.util` | `zrb.llm.contracts.<same>` |
| `zrb.llm.tool`, `.tool_call`, `.prompt`, `.hook`, `.permission`, `.approval`, `.sandbox`, `.history_manager`, `.skill`, `.lsp`, `.snapshot` | `zrb.llm.capabilities.<same>` |
| `zrb.llm.agent`, `zrb.llm.summarizer` | `zrb.llm.engine.<same>` |
| `zrb.llm.task`, `.subagent`, `.custom_command` | `zrb.llm.orchestration.<same>` |
| `zrb.llm.common_tools`, `zrb.llm.resumed_session` | `zrb.llm.orchestration.common_tools`, `zrb.llm.orchestration.resumed_session` |
| `zrb.llm.ui` | `zrb.llm.presentation.ui` |
| `zrb.llm.camera`, `.dictation`, `.emotion`, `.screenshot`, `.speech`, `.voice` | `zrb.llm.presentation.<same>` |

Two of those are worth spelling out because they are what a custom UI or a plugin most often imported:

- **`from zrb.llm.ui import UIConfig` is `from zrb.llm.presentation.ui import UIConfig`.** The object itself moved to `zrb.llm.contracts.config.ui_config` in 3.41.4; the re-export that most code used travels with the UI package.
- **`zrb.llm.ui.any_ui` is `zrb.llm.presentation.ui.any_ui`.** The `AnyUI*` protocols stayed beside the implementations that answer them, rather than moving to `contracts/`, because sent down they would import `presentation/` back at it.

`zrb`'s own public surface is unchanged: `from zrb import ...` names the same objects, and the lazy export map inside `src/zrb/__init__.py` was repointed in the same change.

### The tables below

Each section after this one records the layout **at the release it describes** — an "After" column from 3.12 says where a path went at 3.12, and rewriting it would claim that release shipped a path that did not exist until 4.0. They are history and are left as they were written. This table is the one to follow when upgrading now.

### For a plugin or a `zrb_init.py`

Search for `zrb.llm.` and check every hit against the table above. The two shapes that are easy to miss:

- A path built from parts — `"zrb", "llm", "task"` in a list, or `"llm" / "ui"` in a `pathlib` expression — never appears as a dotted name, so no search for `zrb.llm.task` will find it.
- A file that walks the source tree, e.g. `Path(__file__).parents[2] / "llm" / "ui"`. Test files of zrb's own needed one more level for each directory the move added.

### Settings

Three speech settings are retired and reported at startup with what replaced them: `ZRB_LLM_SPEECH_SUMMARIZE_ABOVE_CHARS` (nothing — a reply is read whole, and a long one is no longer compressed), and `ZRB_LLM_SPEECH_SUMMARY_MODEL` / `ZRB_LLM_SPEECH_SUMMARY_TIMEOUT`, which are now `ZRB_LLM_SPEECH_REPAIR_MODEL` / `ZRB_LLM_SPEECH_REPAIR_TIMEOUT` and bound the one model call speech still makes. A reply's one breath is its `<spoken>` block; a reply that opened none is repaired at the end of the turn, and nothing else shortens what is read aloud.

**`SpeechConfig` takes keywords only.** It used to accept its fields by position as well, on the rule that a new field goes at the end so the ones before it keep their meaning. Retiring the three summary settings broke that rule's premise, because they sat among the middle fields: `progress_interval`, `events`, `openai_model` and every field after them moved up three places, so a call written against 4.0.0b1 would have set `progress_interval` from the `600` it meant for `summarize_above_chars`, and `openai_base_url` from what it meant for `progress_interval`. Nothing in zrb builds one that way and every example in these docs was already keyword, but a `zrb_init.py` that did has to be changed: name every field, and the values land where you meant. The constructor now refuses a positional argument outright, so no later field can ever be added or retired into a caller's argument by accident.

### The old setting names are gone

3.35.0 renamed every on/off switch to `<x>_ENABLED` and kept the old spelling as a deprecated alias, so nothing broke then. Those aliases are gone in 4.0.0, and so are the `CFG.<old> = ...` assignments they carried: `ZRB_LLM_ENABLE_REWIND` is not read at all now, and startup says which name to use instead.

```
ZRB_LLM_ENABLE_REWIND is no longer read and is ignored. Set ZRB_LLM_REWIND_ENABLED instead.
```

Every row of the [3.35.0 table](upgrading-history.md#upgrading-to-3350) is affected; the new names are the same ones that release gave them, so the fix is a rename, not a rewrite. Thirty spellings retired this way, including the two `ENABLE_*` names that never carried the `LLM_` prefix and `WEB_ENABLE_SECURE_COOKIES`.


---

🔖 [Documentation Home](../README.md) > [Advanced Topics](./) > Upgrading Guide
