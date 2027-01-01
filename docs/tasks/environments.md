🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Environments

# Environments

`Env` objects configure your tasks: they hold secrets, ports and switches, and adapt a workflow to each machine. A task reads them through `ctx.env`. This page is about the variables your tasks read. For zrb's own knobs (log level, default editor, LLM provider), see [Environment variables](../configuration/env-vars.md).

## Table of Contents

- [How do I declare an environment variable?](#how-do-i-declare-an-environment-variable)
- [How does an `Env` read the OS environment?](#how-does-an-env-read-the-os-environment)
- [How do I define many variables at once?](#how-do-i-define-many-variables-at-once)
- [How do I load variables from another source?](#how-do-i-load-variables-from-another-source)
- [Quick reference](#quick-reference)
- [Related](#related)

## How do I declare an environment variable?

Pass `env=` a single `Env` or a list. The variable exists when the task runs and is readable as `ctx.env.<name>`. A `CmdTask` also injects it into the subprocess environment.

```python
from zrb import cli, CmdTask, Env, Tpl

cli.add_task(
  CmdTask(
    name="hello",
    env=[
      Env(name="USER", default="nobody"),
      Env(name="SHELL", default="sh"),
    ],
    cmd=Tpl("echo 'Hello {ctx.env.USER}, your shell is {ctx.env.SHELL}'"),
  )
)
```

Envs are inherited transitively, like inputs. If task B depends on task A, B gets every `Env` A declares. If both declare the same variable, B wins: a task always overrides the envs it inherits.

## How does an `Env` read the OS environment?

`link_to_os` defaults to `True` on `Env`, `EnvMap` and `EnvFile`. So `USER` and `SHELL` above pick up your real OS values on almost any machine, and the `default` applies only when the OS variable is missing. Pass `link_to_os=False` to make the `default` always win.

```python
Env(
    name="API_KEY",       # read as ctx.env.API_KEY
    default="",           # used when not found
    link_to_os=True,      # look in the OS environment
    os_name="MY_API_KEY"  # optional: a different name in the OS environment
)
```

| Parameter | Meaning |
| --- | --- |
| `name` | The variable name used in `ctx.env` |
| `default` | Fallback if the variable is not found |
| `link_to_os` | Read from the OS environment |
| `os_name` | An alternative OS variable name |

Unlike an [input](inputs.md), an `Env` never prompts for a missing value.

## How do I define many variables at once?

**`EnvMap`** takes a dictionary. `os_prefix` namespaces the OS lookup.

```python
from zrb import Task, EnvMap, cli

task = cli.add_task(
    Task(
        name="env-map-example",
        env=EnvMap(
            vars={
                "API_KEY": "default-key",
                "DEBUG": "false",
                "PORT": "8080",
            },
            link_to_os=True,   # look in the OS environment
            os_prefix="APP",   # looks for APP_API_KEY, APP_DEBUG, ...
        ),
        action=lambda ctx: ctx.print(f"API Key: {ctx.env.API_KEY}, Port: {ctx.env.PORT}"),
    )
)
```

**`EnvFile`** loads a `.env` file.

```python
from zrb import Task, EnvFile, cli

# Assumes .env contains: DB_PASSWORD=supersecret

task = cli.add_task(
    Task(
        name="db-connect",
        env=EnvFile(
            path=".env",      # the .env file
            link_to_os=True,  # the OS environment takes precedence over the file
        ),
        action=lambda ctx: ctx.print(f"Connecting with {ctx.env.DB_PASSWORD}"),
    )
)
```

## How do I load variables from another source?

To read from a secrets manager or a JSON file, subclass `AnyEnv` (`from zrb import AnyEnv`) and implement `update_context(shared_ctx)`. Write each variable onto `shared_ctx.env`. Envs are applied in order, so a later env wins on a name collision.

```python
import json

from zrb import AnyEnv


class JsonEnv(AnyEnv):
    def __init__(self, path: str):
        self._path = path

    def update_context(self, shared_ctx):
        with open(self._path) as f:
            for key, value in json.load(f).items():
                shared_ctx.env[key] = str(value)
```

Use it like the built-in ones: `env=JsonEnv("secrets.json")`.

## Quick reference

| Class | Use it for | Example |
| --- | --- | --- |
| `Env` | One variable | `Env(name="PORT", default="8080")` |
| `EnvMap` | Several variables, optionally prefixed | `EnvMap(vars={...}, os_prefix="APP")` |
| `EnvFile` | A `.env` file | `EnvFile(path=".env")` |
| `AnyEnv` subclass | Any other source | `JsonEnv("secrets.json")` |

## Related

- [Inputs](inputs.md) — per-run values, which prompt, unlike envs
- [Defining tasks](defining-tasks.md) — the `env` parameter among the others
- [Context and XCom](context-and-xcom.md) — `ctx.env` next to `ctx.input` and `ctx.xcom`
- [Python and shell tasks](python-and-shell-tasks.md) — how `CmdTask` injects envs into the subprocess
- [Environment variables (configuration)](../configuration/env-vars.md) — zrb's own settings, a different topic
- [Examples: cmd-task](../../examples/cmd-task/README.md) — envs and inputs in shell commands
- [Configuration](../configuration/README.md) — how settings are read, and which page has each one

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Environments
