🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Python and Shell Tasks

# Python and Shell Tasks

The two task types you will use most: `Task` runs Python code, `CmdTask` runs shell commands. This page covers what each is for and the knobs of `CmdTask`.

## Table of Contents

- [Which one do I use?](#which-one-do-i-use)
- [How do I run Python code?](#how-do-i-run-python-code)
- [How do I keep a blocking action from stalling other tasks?](#how-do-i-keep-a-blocking-action-from-stalling-other-tasks)
- [How do I run a shell command?](#how-do-i-run-a-shell-command)
- [How do I run a server that never exits?](#how-do-i-run-a-server-that-never-exits)
- [How do I build a command from pieces?](#how-do-i-build-a-command-from-pieces)
- [How do I run a command on a remote host?](#how-do-i-run-a-command-on-a-remote-host)
- [What else can I tune on `CmdTask`?](#what-else-can-i-tune-on-cmdtask)
- [Related](#related)

## Which one do I use?

| | `Task` | `CmdTask` |
| --- | --- | --- |
| **For** | Python code: calculations, data handling, API calls through `requests` or `httpx` | External programs: `docker`, `kubectl`, `git`, `make`, one-liners |
| **Written as** | `action=lambda ctx: ...` or `@make_task` | `cmd="shell command"` |
| **Templating** | Python f-strings, or `ctx.render(...)` | `Tpl("... {ctx.input.x} ...")`: single braces, evaluated with a restricted set of builtins |
| **Pushes to XCom** | What the action returns | A `CmdResult`: `.output` (stdout), `.error` (stderr), and it renders as stdout in templates |
| **Environment** | `ctx.env` | Injected into the shell, and on `ctx.env` |

`Task` is a plain subclass of `BaseTask` that adds nothing, so the two names are interchangeable. Parameters shared by every task are in [Defining tasks](defining-tasks.md#what-parameters-does-a-task-take).

## How do I run Python code?

Wrap a function with `@make_task`, which registers it and pushes its return value to [XCom](context-and-xcom.md).

```python
from zrb import make_task, cli, IntInput

@make_task(
    name="perimeter",
    group=cli,
    input=[
        IntInput(name="height"),
        IntInput(name="width"),
    ],
)
def calculate_perimeter(ctx):
    result = 2 * (ctx.input.height + ctx.input.width)
    ctx.print(f"Perimeter is {result}")
    return result  # pushed to XCom
```

`Task(name=..., action=...)` is the same task without the decorator. How the three ways to define a task compare is in [Defining tasks](defining-tasks.md#which-way-do-i-define-a-task). The runnable version is [examples/basic-task](../../examples/basic-task/README.md).

## How do I keep a blocking action from stalling other tasks?

An `action` runs on the event loop, so a plain `def` that blocks holds every other task in the pipeline behind it. Nothing fails, and the work finishes correctly, but it stops overlapping. Ten sibling tasks that each wait a second finish in about a second when the action is `async`, and in about ten when it blocks.

```python
import asyncio

from zrb import Task, cli

async def fetch(ctx):
    await asyncio.sleep(1)          # yields: siblings keep running

def fetch_blocking(ctx):
    import requests
    requests.get("https://example.com")   # holds the loop: siblings wait
```

Make the action `async` and `await` your I/O, or hand blocking work to `asyncio.to_thread` so the loop stays free:

```python
import asyncio

def fetch_blocking(ctx):
    import requests
    return requests.get("https://example.com").text

async def fetch(ctx):
    return await asyncio.to_thread(fetch_blocking, ctx)
```

The same applies to `_exec_action` in a `BaseTask` subclass, see [Custom tasks](custom-tasks.md). The runnable version is [examples/async-task](../../examples/async-task/README.md).

## How do I run a shell command?

`CmdTask` passes zrb's context (inputs, envs, XCom) into the shell execution environment.

```python
from zrb import CmdTask, cli

echo_task = cli.add_task(CmdTask(name="echo", cmd="echo 'Hello, World!'"))
```

A multi-line `cmd`, or a list of commands, runs as one shell script. As in any shell script, a failing line does not stop the lines after it, and the task's exit code is the last command's. Start the script with `set -e` to stop at the first failure.

**Inputs in the command.** Wrap the command in `Tpl`, which renders `{ }` expressions against the task context. A bare string is a literal, so braces meant for the shell (`${VAR}`, `awk '{print}'`) need no escaping. A plain-string `cmd` that carries a `{ctx.` placeholder raises `ValueError` when the task is built, since it would reach the shell as those characters.

```python
from zrb import CmdTask, StrInput, Tpl, cli

figlet_task = cli.add_task(
    CmdTask(
        name="figlet",
        input=StrInput("message", description="Message to display", default="Hello"),
        cmd=Tpl("figlet '{ctx.input.message}'"),
    )
)
```

**Envs in the command.** `CmdTask` injects each declared `Env` into the subprocess's OS environment, so the shell sees it as `$API_KEY`.

```python
from zrb import CmdTask, Env, cli

api_call_task = cli.add_task(
    CmdTask(
        name="api-call",
        env=[Env(name="API_KEY", default="")],  # reads $API_KEY from the OS, "" if unset
        cmd='curl -H "Authorization: Bearer $API_KEY" https://api.example.com/data',
    )
)
```

See the runnable [examples/cmd-task](../../examples/cmd-task/README.md).

## How do I run a server that never exits?

Appending `&` does not make a `CmdTask` finish early: the backgrounded process keeps the task's output pipe open, so the task and `zrb` wait for it anyway. Run the server in the foreground and attach a [readiness check](readiness-checks.md). The check marks the task ready, and unblocks downstream tasks, as soon as the server responds, while the server keeps running.

```python
from zrb import CmdTask, HttpCheck

start_server = CmdTask(
    name="start-server",
    cmd="python -m http.server 8000",  # foreground; runs until you stop zrb (Ctrl+C)
    readiness_check=HttpCheck(name="check-server", url="http://localhost:8000"),
)
```

## How do I build a command from pieces?

`cmd` takes any of the following, or a list of them joined as separate lines of one script:

- a string,
- a `Tpl`,
- a callable receiving `ctx`,
- a `Cmd`, which wraps a command for deferred resolution,
- a `CmdPath`, which reads the command from a script file.

```python
from zrb import Cmd, CmdPath, CmdTask, cli

deploy = cli.add_task(
    CmdTask(
        name="deploy",
        cmd=[
            Cmd(lambda ctx: f"echo 'deploying {ctx.input.version}'"),
            CmdPath("scripts/deploy.sh"),  # the file's contents become part of the script
        ],
    )
)
```

`CmdPath`'s path is resolved by Python against the directory `zrb` was started from, not against the task's `cwd`.

## How do I run a command on a remote host?

Set `remote_host` and the command runs over `ssh` instead of locally. Every other `remote_*` value is ignored without it.

```python
from zrb import CmdTask, Tpl, cli

disk_usage = cli.add_task(
    CmdTask(
        name="remote-df",
        remote_host="prod.example.com",
        remote_user="deploy",
        remote_port=2222,                    # default 22
        remote_ssh_key="~/.ssh/id_ed25519",  # recommended
        # remote_password=Tpl("{ctx.env.SSH_PASSWORD}"),  # needs `sshpass`
        cmd="df -h /",
    )
)
```

A password is passed to `sshpass -e` through the `SSHPASS` variable, which only the remote invocation sees. [`RsyncTask`](file-operations.md#how-do-i-sync-files-with-rsync) reuses these parameters. To run one command on many machines, see the `remote` group in [Built-in tasks](builtin-tasks.md#remote-remote).

## What else can I tune on `CmdTask`?

| Parameter | Default | What it does |
| --- | --- | --- |
| `cwd` | Where `zrb` was started | Working directory. Accepts a `Tpl` or callable as well as a string |
| `shell`, `shell_flag` | `ZRB_SHELL`, inferred (`-c`) | The shell binary and the flag that makes it read the script |
| `plain_print` | `False` | Stream output verbatim, without the task-name prefix on each line |
| `warn_unrecommended_command` | `ZRB_SHOW_UNRECOMMENDED_COMMAND_WARNING_ENABLED` | Warn about constructs that are fragile in a non-interactive `bash` or `zsh` script |
| `max_output_line`, `max_error_line` | `1000` | Trailing stdout and stderr lines kept in the `CmdResult`. `0` or less keeps all |
| `execution_timeout` | `3600` | Seconds before the command is killed. `0` disables the limit |
| `is_interactive` | `False` | Attach the command to the terminal so it can prompt. Needs a TTY |

A non-zero exit raises `CmdTaskError` (`from zrb.task.cmd_task import CmdTaskError`), and its `return_code` becomes zrb's exit code. The environment settings are documented in [Environment variables](../configuration/env-vars.md).

## Related

- [Defining tasks](defining-tasks.md) — the parameters both types share, and the three ways to define a task
- [Custom tasks](custom-tasks.md) — when neither fits: subclass `BaseTask`
- [Readiness checks](readiness-checks.md) — pair a long-running `CmdTask` with a check
- [File operations](file-operations.md) — `RsyncTask`, a `CmdTask` that builds its own command
- [Context and XCom](context-and-xcom.md) — `CmdResult` and how return values travel
- [Environments](environments.md) — how `Env` reaches the shell
- [Built-in tasks](builtin-tasks.md) — ready-made tasks, including `remote run`
- [Testing tasks](testing-tasks.md) — test a `Task` with a mock context and a `CmdTask` for real
- [Examples: basic-task](../../examples/basic-task/README.md), [cmd-task](../../examples/cmd-task/README.md), [async-task](../../examples/async-task/README.md)

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Python and Shell Tasks
