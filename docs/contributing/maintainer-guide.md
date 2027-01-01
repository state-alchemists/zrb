🔖 [Documentation Home](../README.md) > [Contributing](./) > Maintainer Guide

# Maintainer Guide

For developers who contribute to or maintain Zrb itself: environment, tests, doc style and the conventions that keep the gate green. Changelog and publishing are in [Releasing](releasing.md); import and profile measurement is in [Performance](performance.md); agent quality is in [Evaluating the Agent](evaluating-the-agent.md). Deep internals (context propagation, history sanitization) live in the technical specs linked below.

---

## Table of Contents

- [Getting Started](#getting-started)
  - [Environment Setup](#environment-setup)
  - [Running Tests](#running-tests)
  - [Submitting a Change](#submitting-a-change)
- [Writing Docs](#writing-docs)
- [Testing Strategies](#testing-strategies)
  - [Process-wide state and pytest-xdist](#process-wide-state-and-pytest-xdist)
  - [Fast and non-flaky tests](#fast-and-non-flaky-tests)
- [Architecture & Philosophy](#architecture--philosophy)
- [Context Propagation Internals](#context-propagation-internals)
- [LLM History Sanitization Layer](#llm-history-sanitization-layer)
- [Where the rest lives](#where-the-rest-lives)

> 💡 **First time tracing a chat request?** Start with [LLM Chat Request Lifecycle](../llm/llm-chat-lifecycle.md), which walks `zrb llm chat "..."` from CLI to UI streaming with file paths at each step. This guide goes deeper on individual internals.

---

## Getting Started

### Environment Setup

First time only:

```bash
python -m venv .venv
source .venv/bin/activate && poetry install
```

Every later session: `source .venv/bin/activate`.

Run `poetry lock` only after editing dependencies in `pyproject.toml`; it re-resolves and rewrites `poetry.lock`.

Poetry **2.2 or newer** is what installs this project. Its name, version, description and authors are declared in `[project]` (PEP 621), and `[tool.poetry]` holds only the exclusions; Poetry 1.x does not read `[project]`, so it reports those four fields as missing and installs nothing. `source ./project.sh` checks the version after activating the venv and installs a 2 there when it finds anything else.

### Running Tests

Activate the virtual environment first (`source .venv/bin/activate`); every command below assumes it.

```bash
./zrb-test.sh [path]
```

Pass nothing for the full suite, or a file / directory / `file::test_function` path to scope a run. Scoped file or directory runs skip whole-repo lint, pyright and coverage tracing (and run single files or `file::test` nodeids in-process with `-n 0` instead of spawning four xdist workers) so iterating on one test stays fast. CI runs the same script (`poetry run bash zrb-test.sh`), but more widely than one local run: Ubuntu on Python 3.11, 3.12, 3.13 and 3.14, plus Windows and macOS on 3.13 (`.github/workflows/test.yml`). The Windows and macOS jobs pass `test` as the path, so they keep the whole-tree lint checks while skipping pyright and coverage. A green local run on one Python version does not guarantee a green CI run; version- and OS-specific failures only show up there.

The loop to use while changing code is `./zrb-test.sh ratchet`: a name for `test/architecture`, running `flake8`, the format check and every fitness test without pyright or coverage. A convention you are about to break is reported there long before the full suite finishes.

`./zrb-test.sh eval` is the other side of that coin: 16 fixture repositories, each one a real `zrb llm chat` turn judged by behavior — does the module import, does the suite pass, did an out-of-scope file change. It is opt-in (it spends money and minutes) and it is the only suite here that measures the agent's *results* rather than its components. Use it before and after a prompt, tool, or loop change; `LLM_EVAL_MODEL=deepseek:deepseek-chat` picks the model it runs. Details: [`test/eval/README.md`](../../test/eval/README.md) and [Evaluating the Agent](evaluating-the-agent.md).

`zrb-test.sh` runs these steps, in this order:

| Step | What it checks | If it fails |
|------|-----------------|-------------|
| `flake8 src/zrb --select=F` (full, `test`, and `ratchet` runs) | Unused imports/vars, redefinitions (`src/` only) | Remove the dead import/var, or add the required `# lazy: <reason>` comment (see [Coding Conventions → Imports and lazy loading](coding-conventions.md#imports-and-lazy-loading)) |
| `isort . --check-only` and `black --check .` (full, `test`, and `ratchet` runs) | The house format, the same flags `zrb code format` runs | Run `zrb code format` |
| `pyright src/zrb` (full run only) | Static types: `standard` for the tree, `strict` for the packages listed in `pyrightconfig.json` | Fix the reported type error |
| `pytest ...` (`--cov=zrb --cov-fail-under=95` on a full run only; `-n 0` for single-file/nodeid runs) | The suite, including every architecture fitness test under `test/architecture/`, and ≥95% coverage | Fix the test, or add a test for the uncovered branch |

The architecture tests are ordinary pytest files; each one's docstring states the rule, the current numbers and the fix. The ones that fail most often on new code:

| Test (under `test/architecture/`) | What it checks | Usual fix |
|------|-----------------|-------------|
| `test_complexity_ratchet.py` | Per-function complexity (mccabe and radon) may not exceed the worst in the repo | Simplify the function. A registration or keybinding table inflated only by nested handlers may take `# noqa: C901` with a one-line reason (the test checks it has a nested `def` and a low radon score) |
| `test_private_test_access_ratchet.py` | References from `test/` into another object's `_private` attributes may only go down | Expose a public accessor (see [Coding Conventions → Tests](coding-conventions.md#tests)) |
| `test_bool_naming_ratchet.py`, `test_broad_except_ratchet.py`, `test_any_annotation_ratchet.py` | Non-question `-> bool` names, non-re-raising `except Exception:`, and `Any` in annotations may only go down | Rename as a question, catch the specific exception, or give the annotation a real type (see [Coding Conventions → Naming](coding-conventions.md#naming)) |
| `test_source_file_size_ratchet.py` | No source file exceeds 600 lines; a file in its `OVERSIZED` list may only shrink, and leaves the list once under 600 | Split the module by concern (see [Coding Conventions → Code in the small](coding-conventions.md#code-in-the-small)); after a split, lower or delete its `OVERSIZED` entry |
| `test_test_file_size_ratchet.py` | No test file exceeds 500 lines | Split the file by feature group (see [Coding Conventions → Tests](coding-conventions.md#tests)) |
| `test_sys_modules_patch_allowlist.py` | Every module shadowed by `patch.dict("sys.modules", ...)` is on a reviewed allowlist | `patch.dict` restores `sys.modules` by clear-and-update, which *deletes* anything first imported inside the block — unrecoverably for a C extension. Warm the module in `test/conftest.py`, then list it (see the test's docstring) |
| `test_mutation_surface.py`, `test_boundaries.py`, `test_deferred_config_reads.py` | The enforced framework rules | See [Framework Conventions (R1–R13)](framework-conventions.md) |
| `test_doc_code_references.py`, `test_architecture_docs.py`, `test_architecture_doc_symbols.py`, `test_doc_indices.py`, `test_recipes_run.py` | Docs name real code and real files, every ADR and changelog file is listed in its index, and the recipes run | Fix the doc |
| `test_config_docs_cover_every_knob.py` | Every user-settable `CFG` knob is named on a live doc page | Add the knob to the page that owns it, usually under `docs/configuration/` |

**Not a gate, but bites often:** a new test file sharing a basename with another (e.g. two `test_manager.py`) fails pytest *collection*. Add an empty `__init__.py` to the new test directory (see [Coding Conventions → Tests](coding-conventions.md#tests)).

### Submitting a Change

- **Branches:** `feat/<short-name>` for features, `fix/<short-name>` for bug fixes, and `docs/`, `refactor/`, `chore/` when those say it better. Work in a branch and, when work runs in parallel, a worktree — see [Agent Workflow](agent-workflow.md).
- **Commits:** imperative subject (`Add X`, `Fix Y`), one logical change per commit. Don't bump `pyproject.toml`'s version — that's a maintainer-only commit tied to [publishing](releasing.md#publishing-zrb).
- **Changelog:** the entry is not written in the pull request; it is cut at release from the merged pull requests, together with the version — see [Changelog](releasing.md#changelog).
- **ADRs:** a non-trivial, consequential, and persistent design decision needs an Architecture Decision Record — see [`docs/adr/README.md`](../adr/README.md).
- **Code conventions** (naming, testing, imports, error handling) are in [Coding Conventions](coding-conventions.md); the test-enforced rules are [Framework Conventions (R1–R13)](framework-conventions.md).

---

## Writing Docs

Prose is one line per paragraph, with no wrapping at a fixed column. Markdown renders both forms identically, so this costs nothing at read time, and it makes an edit visible: a one-word change is a one-line diff instead of a re-wrapped ten-line block.

- Write a paragraph, and a list item, as a single line; let the editor scroll.
- Leave anything whose layout carries meaning exactly as it is: fenced blocks (diagrams, code, tables drawn in characters), markdown tables, headings, blockquotes, frontmatter, and a line ending in two spaces, which is a hard break the author asked for.
- Review such a change with `git diff -w`, which shows text only. Reflowing joins nothing but whitespace between words, so the word sequence, the blank lines and every fenced block stay identical — that is the property to check, not the line count.

Nothing enforces this. There is no reflow script and no CI gate, because a correct one is a Markdown block parser and the failures that come with getting it wrong are worse than a wrapped paragraph; the guard is a review comment. `docs/` was reflowed once so the tree starts from a consistent baseline.

Two places stay out of scope, deliberately. `src/zrb/llm/contracts/shared/markdown/` is model-facing prompt text: its wording is pinned by ADR-0050 and its bytes are part of the cached prefix (ADR-0042), so a reformat there is a behaviour change, not a formatting one. Skill bodies and their companions under `src/zrb/llm_plugin/` are the same kind of text.

---

## Testing Strategies

Tests use `pytest` fixtures and `unittest.mock.patch` (decorator or context manager); see `test/` for examples and [Coding Conventions → Tests](coding-conventions.md#tests) for the rules.

### Process-wide state and `pytest-xdist`

`zrb-test.sh` runs `pytest -n auto`, whose default `--dist load` hands out tests **individually**, so which tests share a worker, and in what order, varies per run. State a test leaves in the process is read by an unpredictable set of later tests, surfacing as an intermittent failure in a test that never touched it. Every flake found in this suite so far has been this shape.

`test/conftest.py`'s autouse fixtures neutralize the known carriers: `os.environ`, the unscoped ambient `ContextVar`s, the memoized environment probes in `zrb.llm.capabilities.prompt`, `current_agent_mode`'s shared mutable default, and filesystem hook discovery. A test that mutates something process-wide must restore it or add it there.

- **The suite writes inside temp only.** `test/conftest.py` redirects `HOME` and `USERPROFILE` to a per-run temp directory (so `~`, `CFG.SESSION_LOG_DIR`, and every `expanduser` default stay in temp), and `test/write_guard.py` installs an audit hook that raises `PermissionError` on any Python write, deletion, or move touching the real home or repository (except bytecode, coverage data, and caches).
  - Always use `tmp_path` for test files. Relative paths resolve against `cwd` or their `dir_fd` (untraceable descriptors on Windows are refused).
  - Because `tempfile.gettempdir()` and `/tmp` remain writable under the sandbox, use the `outside_root` fixture to evaluate a path outside writable roots, or a directory under `/var/tmp` when testing a real blocked write.
  - Known blind spots: subprocesses inherit redirected `HOME` without the Python audit hook, and `open` audit events lack `dir_fd` for relative `os.open(name, dir_fd=fd)`. To read the real home (rare), read `PYTEST_ZRB_REAL_HOME` (never write there).
- **Clear on the way *out*, not just in.** Clearing a shared registry before each test protects *your* tests while leaking yours into whoever runs next.
- **An `lru_cache` keyed more narrowly than its inputs is poisoned by a mock.** If the function consults something outside its key (`$PATH`, an env var, a global), an answer computed under a `patch` sticks for the rest of the worker. Fix the key to cover everything the answer depends on, so the mock yields a different key instead of a wrong answer. Prefer driving a real input (a `tmp_path` CWD, a throwaway `$PATH`) over stubbing a stdlib global. Don't add a public `reset_*` seam just so a test can clear a cache.
- **`patch.dict("sys.modules", ...)` deletes real imports.** See the `test_sys_modules_patch_allowlist.py` row in the [gate table](#running-tests).

To reproduce a suspected order dependence, run the two tests together in one process (`pytest a::test_x b::test_y`) rather than through a full parallel run.

### Fast and non-flaky tests

Tests run across four xdist workers locally and on busy shared CI runners (Ubuntu, macOS, Windows), where subprocess launches, file locks and `asyncio.to_thread` calls regularly pause for hundreds of milliseconds. Write every new test so it finishes quickly when healthy and stays deterministic under load:

- **Synchronize on events or bounded polling, never fixed sleeps.** Use `asyncio.Event` / `threading.Event`, an existing blocking primitive (`registry.collect(handle, wait=10)`), or a short-interval polling loop with a generous deadline instead of `time.sleep(2)` / `asyncio.sleep(2)`. Fixed sleeps both waste wall-clock time on fast machines and flake on slow runners when work finishes just after the sleep.
- **Override long production wait defaults.** Tools and lifecycle helpers carry production defaults measured in seconds or minutes (e.g. `MonitorProcess(..., wait=0)`, `BACKEND_RELEASE_WAIT_SECONDS`, `drain_timeout`). Unless the test is specifically exercising that default, pass `wait=0` or patch the timeout constant to a small value so the test does not sit idle for 5–120 seconds.
- **Keep short timeouts scoped to timeout tests.** Never install a `0.1s`–`0.2s` timeout in a shared fixture or helper used by non-timeout tests; keep a generous timeout (e.g. `5s`) by default and pass the short timeout only in the test that expects a timeout.
- **Separate fast paths from regressions with generous CI headroom.** When asserting an upper bound on elapsed time, give the slow/regression path a multi-second duration and assert well above normal scheduling jitter (e.g. a 3 s background sleep with `elapsed < 2.0`, rather than a 1 s sleep with `elapsed < 0.8`).
- **Stub clocks locally rather than sleeping or mutating stdlib `time`.** When testing retention or expiry windows, replace the target module's `time` attribute with a local `SimpleNamespace(monotonic=time.monotonic, time=lambda: future)` instead of calling `time.sleep(...)` or patching `time.time` process-wide (which would shift the clock for unrelated background threads in the same worker).
- **Pin terminal environment when asserting styling.** Any test asserting ANSI escape codes or Rich theme differences must set `TERM=xterm-256color` and clear `NO_COLOR` via `monkeypatch`, so it passes under headless or `TERM=dumb` shells.
- **Cache repo-wide scans in architecture tests.** When multiple tests or patterns walk `src/zrb` with `ast.parse`, memoize parsed results keyed by root path (so `tmp_path` overrides in unit tests never hit the real-tree cache) and compute parent/enclosing-function context in a single linear traversal.

---

## Where the rest lives

| I want to… | Read |
| --- | --- |
| Write a changelog entry, compact a version line, publish | [Releasing](releasing.md) |
| Measure imports or profile the CLI | [Performance](performance.md) |
| Judge the agent's results, or run a one-on-one session | [Evaluating the Agent](evaluating-the-agent.md) |
| Know which pattern my code should follow | [Which pattern do I reach for?](which-pattern.md) |
| Read the coding rules | [Coding Conventions](coding-conventions.md) |
| Read core philosophy (`asyncio`, `Any*`, data flow) | [Architecture, Philosophy, & Conventions](./architecture.md) |
| Understand a subsystem's design | [Architecture](../architecture/README.md) |
| Read `ContextVar` and history-sanitization specs | [Context Propagation](../technical-specs/context-propagation.md), [LLM History Sanitization](../technical-specs/llm-history-sanitization.md) |
| Find a file, or start from a symptom | [Code Map](code-map.md), [Change Map](../architecture/change-map.md) |

---

🔖 [Documentation Home](../README.md) > [Contributing](./) > Maintainer Guide
