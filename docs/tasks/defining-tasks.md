🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Defining Tasks

# Defining Tasks

A task is the unit of work in zrb: a shell command, a Python function, a server, an LLM call. This page shows where tasks live, the three ways to define one, and the parameters every task accepts.

## Table of Contents

- [Where do tasks live?](#where-do-tasks-live)
- [Which way do I define a task?](#which-way-do-i-define-a-task)
- [What parameters does a task take?](#what-parameters-does-a-task-take)
- [How does `@make_task` differ from `Task`?](#how-does-make_task-differ-from-task)
- [How do I color a task?](#how-do-i-color-a-task)
- [Related](#related)

## Where do tasks live?

Tasks live in `zrb_init.py` files. When you run `zrb`, it looks for `zrb_init.py` in the current directory and in every parent directory up to the filesystem root. Files load outermost first, so a nearer file can override a farther one, and tasks defined in a parent directory are available in every subdirectory.

```mermaid
flowchart LR
    Home["/home/user/"] --> HomeInit["zrb_init.py: global tasks, available everywhere"]
    Home --> Project["project/"]
    Project --> ProjectInit["zrb_init.py: project tasks, available in project/"]
    Project --> App["app/"]
    App --> AppInit["zrb_init.py: app tasks, available in project/app/"]
```

Run `zrb` from `/home/user/project/app` and you can call the tasks of all three files. To hide an inherited command, see [Removing tasks and groups](cli-and-groups.md#how-do-i-remove-a-task-or-a-group).

## Which way do I define a task?

| Way | Reach for it when | Page |
| --- | --- | --- |
| `Task(...)` or `CmdTask(...)` | One-off tasks, and the built-in task types | [Python and shell tasks](python-and-shell-tasks.md) |
| `@make_task` | A plain Python function should become a task | this page |
| Subclass `BaseTask` | You want a reusable task type with its own constructor and state | [Custom tasks](custom-tasks.md) |

### Direct instantiation

Build the task object and register it on `cli` or a group.

```python
from zrb import cli, CmdTask, Task

# A shell command
echo_task = cli.add_task(CmdTask(name="echo", cmd="echo 'Hello'"))

# A pure Python lambda
calc_task = cli.add_task(Task(name="calc", action=lambda ctx: 1 + 1))
```

`Task` is a plain subclass of `BaseTask` that adds nothing, so the two are interchangeable. `action` takes a callable (sync or `async`), a literal string returned as the result, or a `Tpl` rendered against the context.

### The `@make_task` decorator

The decorator wraps a function into a task and registers it when you pass `group`. The function receives `ctx` and whatever it returns is pushed to [XCom](context-and-xcom.md#xcom-how-tasks-pass-values).

```python
from zrb import cli, make_task

@make_task(name="python-hello", group=cli)
def my_task(ctx):
    ctx.print("Hello from Python!")
```

The name you decorate (`my_task`) is rebound to the resulting task, not to the function. Use `async def` for an async action.

### Subclassing `BaseTask`

Subclass when you need a reusable task type. Override the async `_exec_action(self, ctx)` hook, not `run()`, which is the synchronous entry point with a different signature.

```python
from zrb import BaseTask, cli
from zrb.context.any_context import AnyContext

class MyTask(BaseTask):
    async def _exec_action(self, ctx: AnyContext):
        ctx.print("Complex logic here")
        return "done"  # pushed to XCom

cli.add_task(MyTask(name="complex-job"))
```

The full pattern, with constructors and reusable configuration, is in [Custom tasks](custom-tasks.md).

## What parameters does a task take?

Every task type takes the parameters below, because they belong to `BaseTask`. `@make_task` accepts the same set (minus `action`, which is the function itself) plus two registration parameters. Task types add their own on top: see [Python and shell tasks](python-and-shell-tasks.md) for `CmdTask`, and the other task-type pages linked from the [section index](README.md).

**Identity and appearance**

| Parameter | Default | Meaning |
| --- | --- | --- |
| `name` | required | The task name. It is the CLI command token, verbatim (no snake_case to kebab-case conversion), and the XCom queue name. Prefer kebab-case |
| `description` | the name | Help text for `zrb <task> --help` and the task list |
| `color` | automatic | SGR foreground code for the task's output prefix; see [Color a task](#how-do-i-color-a-task) |
| `icon` | none | Emoji or short string shown beside the task name |
| `cli_only` | `False` | Leave the task out of the web UI: it is not listed, and its page and APIs answer 404. It does not affect CLI or programmatic runs |

**Data**

| Parameter | Default | Meaning |
| --- | --- | --- |
| `input` | none | One input or a list; see [Inputs](inputs.md). Upstream inputs are merged in, so declare only what this task adds |
| `env` | none | One env or a list; see [Environments](environments.md) |

**Action**

| Parameter | Default | Meaning |
| --- | --- | --- |
| `action` | none | A callable taking `ctx`, a literal string, or a `Tpl`. `CmdTask` and `LLMTask` supply their own |
| `print_fn` | stdout | A callable that receives the task's output lines, to redirect where they go |

**Flow** (behavior in [Dependencies and flow](dependencies-and-flow.md))

| Parameter | Default | Meaning |
| --- | --- | --- |
| `upstream` | none | Task(s) that must finish before this one starts |
| `successor` | none | Task(s) that run only after this one succeeds |
| `fallback` | none | Task(s) that run only if this one fails for good |
| `execute_condition` | `True` | A bool, a `Tpl`, or a callable taking `ctx`. Falsy means skipped, not failed. A bare string is a literal, not a template |
| `retries` | `2` | Extra attempts after a failure, so three runs in total |
| `retry_period` | `0` | Seconds between attempts |
| `retry_if` | none | Predicate called with the exception; falsy fails the task at once. `None` retries every failure |

**Readiness** (behavior in [Readiness checks](readiness-checks.md))

`readiness_check`, `readiness_check_delay`, `readiness_check_period`, `readiness_failure_threshold`, `readiness_timeout` and `monitor_readiness` mean the same on every task type except `HttpCheck` and `TcpCheck`, which reject them. The full table is [Readiness checks → Parameters](readiness-checks.md#what-are-the-readiness-parameters).

**Registration** (`@make_task` only)

| Parameter | Default | Meaning |
| --- | --- | --- |
| `group` | none | The group to register under (`cli` or a `Group`). Without it you must call `add_task` yourself |
| `alias` | none | A different command name inside that group |

### A decorator with most of the parameters

```python
from zrb import make_task, cli, CmdTask, StrInput, Env

build_task = CmdTask(name="build", cmd="echo build")
test_task = CmdTask(name="test", cmd="echo test")

@make_task(
    name="deploy",
    group=cli,
    input=StrInput(name="version", description="Release version"),
    env=[
        Env(name="DEPLOY_KEY", default=""),
        Env(name="ENVIRONMENT", default="dev"),
    ],
    upstream=[build_task, test_task],
    execute_condition=lambda ctx: ctx.env.ENVIRONMENT == "staging",
    retries=1,
)
def do_deploy(ctx):
    ctx.print(f"Deploying version {ctx.input.version}...")
```

A variable that `execute_condition` reads should be declared as an `Env` with a default. `ctx.env` also exposes the OS environment, but reading a variable that is set nowhere raises `AttributeError`.

## How does `@make_task` differ from `Task`?

| Aspect | `@make_task` | `Task(...)` |
| --- | --- | --- |
| Boilerplate | Minimal: the decorator registers the task | You call `cli.add_task(...)` |
| Action | The function body | `action=lambda ctx: ...` or a function |
| Return value | `return` in the function | Same |
| Async | `async def` | Pass an `async` function as `action` |
| Reusable type | Not suitable | Subclass `BaseTask` instead |

Use `@make_task` for most tasks, `Task(...)` for inline lambdas, and a subclass for a reusable task type.

## How do I color a task?

Give a task a `color` and an `icon` to tell it apart in terminal output.

```python
from zrb import cli, CmdTask

build = cli.add_task(
    CmdTask(
        name="build",
        cmd="make build",
        color=33,   # SGR color code: 33 is yellow
        icon="🔨",  # any emoji or string shown beside the task name
    )
)
```

`color` accepts `30`-`37` (`31` red, `32` green, `33` yellow, `34` blue, `35` magenta, `36` cyan) and `90`-`97` for the bright variants. Any other value is ignored and no color is applied. With `None` (the default) zrb picks the next color from a rotating palette.

## Related

- [Your first pipeline](../get-started/first-pipeline.md) — a ten-minute tutorial that defines three tasks
- [Tasks section index](README.md) — the mental model and every page of this section
- [Dependencies and flow](dependencies-and-flow.md) — `upstream`, `successor`, `fallback`, conditions, retries and the run lifecycle
- [Python and shell tasks](python-and-shell-tasks.md) — `Task` and `CmdTask` in depth
- [Custom tasks](custom-tasks.md) — subclassing `BaseTask` for a reusable task type
- [CLI and groups](cli-and-groups.md) — where a task is registered and what command name it gets
- [Context and XCom](context-and-xcom.md) — what `ctx` holds and how return values travel
- [Examples: basic-task](../../examples/basic-task/README.md), [async-task](../../examples/async-task/README.md) — runnable task definitions
- [Architecture: Task model](../architecture/1-spine/task-model.md) — how `BaseTask` is composed internally
- [CI/CD](../operations/ci-cd.md) — run zrb tasks in a pipeline
- [White-labeling](../operations/white-labeling.md) — ship zrb under your own command name
- [Built-in tasks](builtin-tasks.md) — the ready-made tasks zrb ships
- [File operations](file-operations.md) — generate files from templates and sync them
- [Testing tasks](testing-tasks.md) — test tasks with pytest

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Defining Tasks
