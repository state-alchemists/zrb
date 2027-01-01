🔖 [Documentation Home](../README.md) > Get Started > Your First Pipeline

# Your First Pipeline

A ten-minute tutorial: you write three small tasks in one file, chain them into a pipeline, and run them from the terminal and from a browser. It assumes zrb is [installed](installation.md) and `zrb version` works.

## Table of Contents

- [1. Create `zrb_init.py`](#1-create-zrb_initpy)
- [2. Run the shell task](#2-run-the-shell-task)
- [3. Add a Python task with an input](#3-add-a-python-task-with-an-input)
- [4. Chain tasks into a pipeline](#4-chain-tasks-into-a-pipeline)
- [5. Run it in the web UI](#5-run-it-in-the-web-ui)
- [Where to go next](#where-to-go-next)
- [Related](#related)

## 1. Create `zrb_init.py`

zrb reads a file named `zrb_init.py` from the directory you run it in, and from every parent directory. Every task you register there becomes a command.

Make an empty folder, and create this file in it:

```python
# zrb_init.py
from zrb import CmdTask, cli

hello = cli.add_task(
    CmdTask(
        name="hello",
        description="Print a greeting from the shell",
        cmd="echo 'Hello from zrb'",
    )
)
```

- `cli` is the root of your command tree. `cli.add_task(...)` registers a task under it and returns the task.
- `CmdTask` runs a shell command. `name` is what you type after `zrb`.

## 2. Run the shell task

```bash
zrb            # lists every task, including yours
zrb hello
```

`zrb hello` prints the task's log line on stderr, then its result (`Hello from zrb`) on stdout. Only the result goes down a pipe, so `zrb hello | wc -c` counts just the greeting.

## 3. Add a Python task with an input

Most tasks are Python functions. `@make_task` turns a function into a task, and an input becomes a command-line flag for free. Add this below the first task (and extend the import to `from zrb import CmdTask, StrInput, cli, make_task`):

```python
from zrb import StrInput, cli, make_task


@make_task(
    name="greet",
    description="Build a greeting for someone",
    input=[StrInput(name="name", description="Who to greet", default="World")],
    group=cli,
)
def greet(ctx):
    ctx.print(f"Preparing a greeting for {ctx.input.name}")
    return f"Hello, {ctx.input.name}!"
```

- `ctx` is the task's context. `ctx.input.name` reads the input, `ctx.print` writes a log line, and the returned value is the task's result.
- `group=cli` registers the task, the same job `cli.add_task` did in step 1.

Run it three ways:

```bash
zrb greet --name Ada   # flag
zrb greet Ada          # positional
zrb greet              # zrb prompts you for the name; Enter accepts the default
```

## 4. Chain tasks into a pipeline

A task runs only after its upstream tasks succeed. The `>>` operator wires them: `a >> b` means `a` runs first. Add a third task that uses the result of `greet`, then wire them:

```python
from zrb import cli, make_task


@make_task(name="announce", description="Shout the greeting", group=cli)
def announce(ctx):
    greeting = ctx.xcom["greet"].pop()
    return greeting.upper()


greet >> announce
```

- **XCom** is how tasks pass results along. `ctx.xcom["greet"]` holds what the task named `greet` returned; `.pop()` takes the value.
- Running a task runs its whole chain, and the inputs of every upstream task become flags of the one you run.

```bash
zrb announce --name Ada
```

You see `greet` run first, then `HELLO, ADA!` as the result.

## 5. Run it in the web UI

The same tasks run in a browser, with an input form generated from each task's inputs:

```bash
zrb server start
```

Open `http://localhost:21213`, pick `announce`, fill in the name and run it. The page shows the dependency graph coloured by status, the timeline, the result and the logs. Stop the server with Ctrl+C. To expose it beyond your machine, see [Web UI](../operations/web-ui.md).

## Where to go next

Pick the next step by what you want to do:

- **Understand what you wrote**: [Defining Tasks](../tasks/defining-tasks.md) covers the three ways to define a task, and [Dependencies and Flow](../tasks/dependencies-and-flow.md) covers `>>`, fallbacks and successors.
- **Take user input**: [Inputs](../tasks/inputs.md) lists every input type, and [Environments](../tasks/environments.md) covers variables and `.env` files.
- **Organize the commands**: [CLI and Groups](../tasks/cli-and-groups.md) turns a flat list into `zrb deploy staging`.
- **Try a runnable version**: [`examples/basic-task`](../../examples/basic-task/README.md) and [`examples/task-dependencies`](../../examples/task-dependencies/README.md).
- **Add an AI step**: do [Your First Chat](first-chat.md), then put an `LLMTask` in a pipeline ([Programming the Agent](../agent/llm-tasks.md)).
- **Change something that is not a task**: [Extending zrb](../extending-zrb.md) maps each goal to its extension point.

## Related

- [Installation](installation.md) — install zrb and check it works
- [Your First Chat](first-chat.md) — the other tutorial: the AI assistant
- [Tasks](../tasks/README.md) — every page about defining and running tasks
- [Web UI](../operations/web-ui.md) — serve the browser interface to a team
- [Extending zrb](../extending-zrb.md) — what to change, and where

---

🔖 [Documentation Home](../README.md) > Get Started > Your First Pipeline
