🔖 [Documentation Home](../README.md) > [Operations](README.md) > White-labeling

# White-labeling: Your Own CLI

Package your tasks into a Python library and ship a branded command on the zrb engine, so users type `acme` instead of `zrb`. This is how a company distributes internal tooling. Read this page when you want your own command name, banner and environment prefix.

## Table of Contents

- [What do I change, and how?](#what-do-i-change-and-how)
- [Step 1: create the package](#step-1-create-the-package)
- [Step 2: define your tasks](#step-2-define-your-tasks)
- [Step 3: write the entry point](#step-3-write-the-entry-point)
- [Step 4: link the command](#step-4-link-the-command)
- [Step 5: install and run](#step-5-install-and-run)
- [Reference: the branding variables](#reference-the-branding-variables)
- [Related](#related)

## What do I change, and how?

| You want to change | Use |
| --- | --- |
| The command name, description and banner | `<PREFIX>_ROOT_GROUP_NAME`, `<PREFIX>_ROOT_GROUP_DESCRIPTION`, `<PREFIX>_BANNER` |
| The prefix of every zrb variable (`ZRB_*` becomes `ACME_*`) | `_ZRB_ENV_PREFIX` |
| Which built-in tasks show up | `<PREFIX>_BUILTIN_TASKS_ENABLED` |
| The tasks your users get | Import your task modules before calling `serve_cli()` |

All of it is set in the process environment before `serve_cli()` runs, from your package's entry point.

## Step 1: create the package

```bash
poetry new acme-cli
cd acme-cli
poetry add zrb
```

## Step 2: define your tasks

Register tasks on `cli`, exactly as in a `zrb_init.py`:

```python
# acme_cli/tasks.py
from zrb import CmdTask
from zrb.runner.cli import cli

deploy_prod = cli.add_task(
    CmdTask(
        name="deploy-prod",
        cmd="echo 'Deploying to Acme Corp Production!'",
    )
)
```

## Step 3: write the entry point

`__main__.py` sets the branding variables, loads your tasks so they register, and then starts zrb's runner.

```python
# acme_cli/__main__.py
import os

from zrb.runner.cli import cli

# Import your tasks so they register with the `cli` object
import acme_cli.tasks


def run_acme_cli():
    # The prefix: ZRB_LOGGING_LEVEL becomes ACME_LOGGING_LEVEL
    os.environ["_ZRB_ENV_PREFIX"] = "ACME"

    # The root command
    os.environ["ACME_ROOT_GROUP_NAME"] = "acme"
    os.environ["ACME_ROOT_GROUP_DESCRIPTION"] = "Acme Corp Internal Tools"

    # The banner
    os.environ["ACME_BANNER"] = """
      ___
     / _ \\
    / /_\\ \\ ___ _ __ ___   ___
    |  _  |/ __| '_ ` _ \\ / _ \\
    | | | | (__| | | | | |  __/
    \\_| |_/\\___|_| |_| |_|\\___|
    Acme Corp Automation v1.0
    """

    # Your own ACME_* variables that sit close to a real setting's name
    # (ACME_LLM_PROXY_BASE_URL beside ACME_LLM_BASE_URL). Comma-separated,
    # without the prefix, exact or with a '*' glob. This keeps the startup
    # mistyped-variable warning from calling them typos of a setting.
    os.environ["ACME_PROJECT_ENV_KEYS"] = "LLM_PROXY_*,LLM_PLUGIN_DIR"

    # Start the zrb engine
    from zrb.__main__ import serve_cli

    serve_cli()


if __name__ == "__main__":
    run_acme_cli()
```

## Step 4: link the command

With Poetry, point a script name at the entry point in `pyproject.toml`:

```toml
[tool.poetry.scripts]
acme = "acme_cli.__main__:run_acme_cli"
```

## Step 5: install and run

```bash
poetry install
acme deploy-prod
```

- **Bare `acme`** shows the group info screen with your banner.
- **`acme deploy-prod`** goes straight to the task and prints no banner.
- **Help menus** say `acme`, not `zrb`.

## Reference: the branding variables

| Variable | Meaning |
| --- | --- |
| `_ZRB_ENV_PREFIX` | The prefix for every variable, such as `ACME` |
| `<PREFIX>_ROOT_GROUP_NAME` | The command name |
| `<PREFIX>_ROOT_GROUP_DESCRIPTION` | The command description |
| `<PREFIX>_BANNER` | The ASCII banner |
| `<PREFIX>_BUILTIN_TASKS_ENABLED` | `on` by default, so your CLI still lists every zrb builtin group (`llm`, `git`, `util`, ...). Set `off` to show only your tasks |
| `<PREFIX>_PROJECT_ENV_KEYS` | Your own variables close to a real setting's name, so the mistyped-variable warning leaves them alone. Comma-separated, without the prefix: exact (`LLM_PLUGIN_DIR`) or a `*` glob (`LLM_PROXY_*`). It silences the warning only; a name listed here never becomes a suggestion for another variable |

The unprefixed versions (`ZRB_ROOT_GROUP_NAME`, `ZRB_BANNER`, `ZRB_PROJECT_ENV_KEYS`) are in [Core Configuration](../configuration/env-vars.md#core-configuration).

## Related

- [Operations](README.md) — the other pages on running zrb for a team
- [Core Configuration](../configuration/env-vars.md#core-configuration) — the settings the prefix applies to
- [CLI and Groups](../tasks/cli-and-groups.md) — the `cli` object and how tasks attach to it
- [Defining Tasks](../tasks/defining-tasks.md) — write the tasks you ship
- [Web UI](web-ui.md) — rebrand the browser interface too
- [Extending zrb](../extending-zrb.md) — other ways to change zrb without forking it
- [Choosing a harness](../agent/harness-comparison.md) — when zrb fits, compared with other agent harnesses
- [Configuration](../configuration/README.md) — how settings are read, and which page has each one

---

🔖 [Documentation Home](../README.md) > [Operations](README.md) > White-labeling
