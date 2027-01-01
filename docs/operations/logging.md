🔖 [Documentation Home](../README.md) > [Operations](README.md) > Logging

# Logging

Where zrb's diagnostics go, how to make them louder or keep them in a file, and how a task writes its own log lines. Read this page when you debug zrb itself, a task, or the agent.

## Table of Contents

- [What kinds of logging does zrb have?](#what-kinds-of-logging-does-zrb-have)
- [How do I change the verbosity?](#how-do-i-change-the-verbosity)
- [How do I keep the log lines?](#how-do-i-keep-the-log-lines)
- [How do I log from my own code?](#how-do-i-log-from-my-own-code)
- [How does a task log?](#how-does-a-task-log)
- [What does the agent log at DEBUG?](#what-does-the-agent-log-at-debug)
- [Session log directory](#session-log-directory)
- [Related](#related)

## What kinds of logging does zrb have?

Three things are easy to confuse:

| | Python logging | Context logging | Session records |
| --- | --- | --- | --- |
| Mechanism | `logging.Logger`, exposed as `CFG.LOGGER` | `ctx.log_*` methods on the task context | JSON files on disk |
| Purpose | Internal diagnostics: agent runs, approvals, hooks | Feedback while a task runs | What the web UI shows as run history |
| Output | stderr, faint style, `asctime LEVEL: msg` | stderr, colour-coded, `[LEVEL] msg` | `ZRB_SESSION_LOG_DIR` |
| Filtered by | `ZRB_LOGGING_LEVEL` | `ZRB_LOGGING_LEVEL` | retention settings |

## How do I change the verbosity?

Set `ZRB_LOGGING_LEVEL`:

```bash
export ZRB_LOGGING_LEVEL=DEBUG     # most verbose
export ZRB_LOGGING_LEVEL=INFO      # general operational messages
export ZRB_LOGGING_LEVEL=WARNING   # warnings and errors (the default)
export ZRB_LOGGING_LEVEL=ERROR     # errors only
export ZRB_LOGGING_LEVEL=CRITICAL  # critical errors only
```

Valid values are `CRITICAL`, `FATAL`, `ERROR`, `WARN`, `WARNING`, `INFO`, `DEBUG` and `NOTSET`, case-insensitive. Anything else falls back to `WARNING`.

Lines look like this, in the format `%(asctime)s %(levelname)s: %(message)s` with faint ANSI colouring:

```text
2026-06-01 14:30:00 DEBUG: Running agent step 42
2026-06-01 14:30:01 INFO: Tool call approved
2026-06-01 14:30:02 WARNING: Rate limit approaching
```

## How do I keep the log lines?

A terminal is not a record. The chat UI repaints its own screen, so a warning written to stderr is painted over by the next frame and never read again. Point zrb at a file and the same lines are kept:

```bash
export ZRB_LOGGING_FILE=~/.zrb/zrb.log         # off when empty (the default)
export ZRB_LOGGING_FILE_LEVEL=DEBUG            # the file alone; default: ZRB_LOGGING_LEVEL
export ZRB_LOGGING_FILE_MAX_BYTES=10485760     # 10 MiB, then rotate; 0 never rotates
export ZRB_LOGGING_FILE_BACKUP_COUNT=3         # rotated files to keep
```

- **Early:** the handler is installed at CLI startup, before any init source loads, so a warning raised while starting up is kept too.
- **Forgiving:** the directory is created when missing, and a file that cannot be opened is reported rather than fatal. A chat that cannot log still runs.
- **Named:** file lines carry the logger's name, for example `2026-10-25 16:20:14 WARNING zrb.llm.presentation.speech.pcm_player: Speech stuttered: ...`, because a file is read out of context.
- **Once:** installing twice adds nothing, so `CFG.LOGGER` never writes a line to the same file twice.
- **Not everything:** only what goes through `CFG.LOGGER` is kept. A few startup diagnostics print to stderr directly, such as a failing init source or a mistyped variable, and stay on the terminal.

The settings are listed in [Core Configuration](../configuration/env-vars.md#core-configuration).

## How do I log from my own code?

Use the root logger, configured at CLI startup by `serve_cli()` in `src/zrb/__main__.py`. It writes to stderr through a `StreamHandler` with a `FaintFormatter`.

```python
from zrb.config.config import CFG

CFG.LOGGER.debug("Debug message")
CFG.LOGGER.info("Info message")
CFG.LOGGER.warning("Warning message")
CFG.LOGGER.error("Error message")
```

Modules that call `logging.getLogger(__name__)` get a named logger that inherits the root settings. Useful names:

| Logger | Module |
| --- | --- |
| `zrb.util.dir_search` | `src/zrb/util/dir_search.py` |
| `zrb.util.owner_only` | `src/zrb/util/owner_only.py` |
| `zrb.llm.capabilities.hook.*` | The hook system: loader, executor, manager, matcher |
| `zrb.llm.capabilities.snapshot.manager` | Snapshots |
| `zrb.llm.presentation.ui.*` | UI implementations |

## How does a task log?

The task context has its own logging methods, independent of the Python `logging` module. Like `print`, they take any number of values and join them with spaces; there is no `%`-style formatting.

```python
ctx.log_debug("Starting task")
ctx.log_info(f"Processing item {item_id}")
ctx.log_warning("Disk space low")
ctx.log_error("Failed to connect")
ctx.log_critical("Fatal error")
```

| Method | Shown when level is | Style |
| --- | --- | --- |
| `log_debug` | `DEBUG` or lower | `[DEBUG]`, faint |
| `log_info` | `INFO` or lower | `[INFO]`, faint |
| `log_warning` | `WARNING` or lower | `[WARNING]`, bold yellow |
| `log_error` | `ERROR` or lower | `[ERROR]`, bold red |
| `log_critical` | `CRITICAL` or lower | `[CRITICAL]`, bold red |

The gate is `CFG.LOGGING_LEVEL`, or an override on the `SharedContext`. For `ctx.print` and the rest of the context, see [Context and XCom](../tasks/context-and-xcom.md).

## What does the agent log at DEBUG?

The agent runner and the approval channels call `CFG.LOGGER.debug()` freely. With `ZRB_LOGGING_LEVEL=DEBUG` you see:

- tool approval decisions and deferral paths
- the agent run lifecycle: steps and retries
- tool call arguments and results
- history compaction and summarization
- approval channel multiplexing

```bash
export ZRB_LOGGING_LEVEL=DEBUG
export ZRB_LOGGING_FILE=~/.zrb/zrb.log   # keep it, because the chat repaints the terminal
zrb llm chat
```

## Session log directory

zrb writes a JSON record of each task run to disk. The web UI reads them to show a run's progress and history. They are not Python log output.

- **`ZRB_SESSION_LOG_DIR`** (default `~/.zrb/session`) is where they go.
- **`ZRB_SESSION_LOG_RETENTION`** (default `30d`) is how long a session's log is kept: `2w`, `90d`, and so on, with `0` keeping all. Older logs are pruned the first time a session is logged.
- **`ZRB_SESSION_LOG_PRUNE_INTERVAL`** (default `1d`) is how often pruning runs per directory: `6h`, `1w`, and so on, with `0` meaning on every process's first write. Every `zrb` command is its own process, so this keeps each one from walking the whole timeline.

Chat history is separate, under `ZRB_LLM_HISTORY_DIR` (default `~/.zrb/llm-history/`). See [LLM context settings](../configuration/llm-context.md). Defaults for the session settings are in [Directories and Files](../configuration/env-vars.md#directories-and-files).

```bash
export ZRB_SESSION_LOG_DIR=/var/log/zrb-sessions
```

## Related

- [Operations](README.md) — the other pages on running zrb for a team
- [Environment Variables](../configuration/env-vars.md) — every logging and session-log setting with its default
- [Context and XCom](../tasks/context-and-xcom.md) — the `ctx` object that carries the `log_*` methods
- [Web UI](web-ui.md) — reads the session records
- [CI/CD](ci-cd.md) — logs are all you have in a pipeline, and a broken init file shows only there
- [Hooks](../agent/hooks.md) — hook execution logs under `zrb.llm.capabilities.hook.*`

---

🔖 [Documentation Home](../README.md) > [Operations](README.md) > Logging
