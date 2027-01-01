🔖 [Documentation Home](../README.md) > [Operations](README.md) > Logging

# Logging in Zrb

Zrb has two independent logging systems:

1. **Python logging module** — structured logs for internal diagnostics (agent runs, approvals, hook execution)
2. **Task-level context logging** — per-task output visible during `zrb` CLI execution

---

## Table of Contents

- [Python Logging](#python-logging)
- [Task-Level Context Logging](#task-level-context-logging)
- [Session Log Directory](#session-log-directory)
- [Quick Reference](#quick-reference)

---

## Python Logging

Zrb uses Python's built-in `logging` module for internal diagnostics. The root logger is exposed as `CFG.LOGGER` and configured at CLI startup.

### Controlling Verbosity: `ZRB_LOGGING_LEVEL`

Set the environment variable to control log verbosity:

```bash
export ZRB_LOGGING_LEVEL=DEBUG   # Most verbose
export ZRB_LOGGING_LEVEL=INFO    # General operational messages
export ZRB_LOGGING_LEVEL=WARNING # Only warnings and errors (default)
export ZRB_LOGGING_LEVEL=ERROR   # Only errors
export ZRB_LOGGING_LEVEL=CRITICAL # Only critical errors
```

Valid values: `CRITICAL`, `FATAL`, `ERROR`, `WARN`, `WARNING`, `INFO`, `DEBUG`, `NOTSET` (case-insensitive; anything else falls back to `WARNING`).

### Log Output Format

```
2026-06-01 14:30:00 DEBUG: Running agent step 42
2026-06-01 14:30:01 INFO: Tool call approved
2026-06-01 14:30:02 WARNING: Rate limit approaching
```

Format: `%(asctime)s %(levelname)s: %(message)s` (ISO-8601 date, styled with faint ANSI coloring).

### Keeping the lines: `ZRB_LOGGING_FILE`

A terminal is not a record. The chat UI repaints its own screen, so a warning written to stderr is painted over by the next frame and never read again — which is how a fault that only appears while the machine is busy stays undiagnosable. Point zrb at a file and the same lines are kept:

```bash
export ZRB_LOGGING_FILE=~/.zrb/zrb.log         # off when empty (the default)
export ZRB_LOGGING_FILE_LEVEL=DEBUG            # the file alone; default: ZRB_LOGGING_LEVEL
export ZRB_LOGGING_FILE_MAX_BYTES=10485760     # 10 MiB, then rotate; 0 never rotates
export ZRB_LOGGING_FILE_BACKUP_COUNT=3         # how many rotated files to keep
```

The handler is installed at CLI startup, before any init source loads, so a warning raised while starting up is kept too. Its directory is created when missing, and a file that cannot be opened is reported rather than fatal: a chat that cannot log still runs. File lines also carry the logger's name — `2026-10-25 16:20:14 WARNING zrb.llm.presentation.speech.pcm_player: Speech stuttered: …` — because a file is read out of context.

Installing twice adds nothing, so `CFG.LOGGER` never writes one line to the same file twice.

Only what goes through `CFG.LOGGER` is kept. A few startup diagnostics print to stderr directly — a failing init source, a mistyped variable — and stay on the terminal.

### Root Logger (`CFG.LOGGER`)

Access the configured root logger from any module:

```python
from zrb.config.config import CFG

CFG.LOGGER.debug("Debug message")
CFG.LOGGER.info("Info message")
CFG.LOGGER.warning("Warning message")
CFG.LOGGER.error("Error message")
```

This is the same logger configured by `serve_cli()` in `zrb/__main__.py`. Output goes to stderr with a `StreamHandler` and `FaintFormatter`.

### Named Loggers

Some modules create their own named loggers via `logging.getLogger(__name__)`. These inherit the root logger's settings:

| Logger Name | Module |
|---|---|
| `zrb.util.dir_search` | `src/zrb/util/dir_search.py` |
| `zrb.util.owner_only` | `src/zrb/util/owner_only.py` |
| `zrb.llm.capabilities.hook.*` | Hook system (loader, executor, manager, matcher) |
| `zrb.llm.capabilities.snapshot.manager` | Snapshot system |
| `zrb.llm.presentation.ui.*` | UI implementations |

### Common Debugging Usage

The agent runner and approval channels use `CFG.LOGGER.debug()` extensively. Set `ZRB_LOGGING_LEVEL=DEBUG` to see:

- Tool approval decisions and deferral paths
- Agent run lifecycle (step execution, retries)
- Tool call arguments and results
- History compaction and summarization
- Approval channel multiplexing

---

## Task-Level Context Logging

Zrb tasks have built-in logging methods on the `Context` object, independent of the Python logging module. These print formatted messages to stderr during task execution. Like `print`, they take any number of values and join them with spaces (no `%`-style formatting):

```python
ctx.log_debug("Starting task")
ctx.log_info(f"Processing item {item_id}")
ctx.log_warning("Disk space low")
ctx.log_error("Failed to connect")
ctx.log_critical("Fatal error")
```

| Method | Level Gate | Output Style |
|---|---|---|
| `log_debug(msg)` | `<= DEBUG` | `[DEBUG]` in faint style |
| `log_info(msg)` | `<= INFO` | `[INFO]` in faint style |
| `log_warning(msg)` | `<= WARNING` | `[WARNING]` in bold yellow |
| `log_error(msg)` | `<= ERROR` | `[ERROR]` in bold red |
| `log_critical(msg)` | `<= CRITICAL` | `[CRITICAL]` in bold red |

The level gate is controlled by `CFG.LOGGING_LEVEL` (or an override on the `SharedContext`).

### Task vs Python Logging

| Aspect | Python Logging | Context Logging |
|---|---|---|
| Mechanism | `logging.Logger` | `Context` methods |
| Output | stderr, faint-styled | stderr, color-coded |
| Purpose | Internal diagnostics | Task execution feedback |
| Format | `asctime LEVEL: msg` | `[LEVEL] msg` |
| Filtering | `ZRB_LOGGING_LEVEL` | `ZRB_LOGGING_LEVEL` |

---

## Session Log Directory

Zrb persists session state (task execution records) to disk. LLM chat history is stored separately, under `ZRB_LLM_HISTORY_DIR` (default `~/.zrb/llm-history/`; see [LLM configuration](../configuration/llm-config.md)).

| Variable | Default | Description |
|---|---|---|
| `ZRB_SESSION_LOG_DIR` | `~/.zrb/session` | Directory for session logs and execution history |
| `ZRB_SESSION_LOG_RETENTION` | `30d` | How long a session's log is kept (`2w`, `90d`, …; `0` = keep all). Older logs are pruned at most once per `ZRB_SESSION_LOG_PRUNE_INTERVAL`, the first time a session is logged |
| `ZRB_SESSION_LOG_PRUNE_INTERVAL` | `1d` | How often that retention is enforced per directory (`6h`, `1w`, …; `0` = on every process's first write). Every `zrb` command is its own process, so this keeps each from walking the whole timeline |

These are JSON records of task runs, not Python log output. The web UI reads them to show a run's progress and its history.

---

## Quick Reference

```bash
# Full debug output (agent decisions, tool calls, approvals)
export ZRB_LOGGING_LEVEL=DEBUG
zrb llm chat

# Quiet mode (only warnings and errors)
export ZRB_LOGGING_LEVEL=WARNING
zrb llm chat

# Custom session log directory
export ZRB_SESSION_LOG_DIR=/var/log/zrb-sessions
```

🔖 [Documentation Home](../README.md) > [Operations](README.md) > Logging
