# Command Task Example

Docs: [Python and Shell Tasks](../../docs/tasks/python-and-shell-tasks.md)

Shows how to run shell commands with `CmdTask`.

## Basic Usage

```python
from zrb import CmdTask, cli

cli.add_task(CmdTask(name="hello", cmd="echo 'Hello!'"))
```

Run with: `zrb hello`

## Input Variables

Wrap the command in `Tpl` to interpolate inputs with `{ctx.input.name}`. A bare string is a literal, so braces meant for the shell need no escaping:

```python
cmd=Tpl("echo 'Hello, {ctx.input.name}!'")   # rendered
cmd="echo '${HOME}'"                          # literal — passed to the shell as-is
```

## Running

```bash
cd examples/cmd-task

# Basic command
zrb hello

# With input
zrb greet --name "Alice"

# Figlet (requires figlet installed)
zrb figlet --message "HELLO"

# List home directory
zrb ls-home

# Environment variables
zrb env-check

# Retry example (always fails, to show 4 attempts)
zrb flaky

```

## CmdTask Options

| Option | Description |
|--------|-------------|
| `cmd` | Command to run |
| `cwd` | Working directory (no `~` expansion; use `os.path.expanduser`) |
| `env` | Environment variables |
| `retries` | Number of retries on failure |
| `retry_period` | Seconds between retries |

## Example: Git Status

```python
git_status = CmdTask(
    name="git-status",
    cmd="git status",
    cwd="/path/to/repo",
)
```

## Example: Python Script

```python
from zrb import CmdTask, Env, Tpl, cli

run_script = CmdTask(
    name="run",
    cmd=Tpl("python script.py --input {ctx.input.file}"),
    cwd="./scripts",
    env=[Env("PYTHONPATH", "./lib")],
)
```
