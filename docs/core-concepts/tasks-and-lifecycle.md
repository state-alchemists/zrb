🔖 [Documentation Home](../README.md) > [Core Concepts](./) > Tasks & Execution Lifecycle

# Tasks & Execution Lifecycle

A `Task` is the fundamental unit of work in Zrb. It represents a discrete action, such as running a shell command or executing a Python function. All tasks are defined in `zrb_init.py` files.

---

## Table of Contents

- [The `zrb_init.py` File](#the-zrb_initpy-file)
- [Task Creation](#task-creation)
- [Execution Dependencies](#execution-dependencies-upstreams)
- [Flow Control](#flow-control-successors-fallbacks-and-conditions)
- [The Execution Lifecycle](#the-execution-lifecycle-how-it-works)
- [Running a Task from Python](#running-a-task-from-python)
- [Quick Reference](#quick-reference)

---

## The `zrb_init.py` File

This is the file zrb reads first. When you run `zrb`, it searches for `zrb_init.py` in the current directory and then recursively in all parent directories up to the filesystem root. Tasks defined in a parent directory are therefore available to every subdirectory. Files load outermost first, so a nearer `zrb_init.py` can override a farther one.

```mermaid
flowchart LR
    Home["/home/user/"] --> HomeInit["zrb_init.py — global tasks, available everywhere"]
    Home --> Project["project/"]
    Project --> ProjectInit["zrb_init.py — project tasks, available in project/"]
    Project --> App["app/"]
    App --> AppInit["zrb_init.py — app tasks, available in project/app/"]
```

> 💡 **Tip:** When you run `zrb` from `/home/user/project/app`, you can access tasks defined in all three `zrb_init.py` files.

---

## Task Creation

You have three main ways to define a task:

### 1. Direct Instantiation

Ideal for standard, built-in task types.

```python
from zrb import cli, CmdTask, Task

# A shell command
echo_task = cli.add_task(CmdTask(name="echo", cmd="echo 'Hello'"))

# A pure Python lambda
calc_task = cli.add_task(Task(name="calc", action=lambda ctx: 1 + 1))
```

### 2. The `@make_task` Decorator

The cleanest way to wrap standard Python logic into a Zrb workflow.

```python
from zrb import cli, make_task

@make_task(name="python-hello", group=cli)
def my_task(ctx):
    ctx.print("Hello from Python!")
```

### 3. Subclassing `BaseTask`

Best when you need to create a reusable task type with complex internal state. Override the async `_exec_action(self, ctx)` hook — **not** `run()`, which is the synchronous entry point with a different signature (`session`, `str_kwargs`, `kwargs`).

```python
from zrb import BaseTask, cli
from zrb.context.any_context import AnyContext

class MyTask(BaseTask):
    async def _exec_action(self, ctx: AnyContext):
        ctx.print("Complex logic here")
        return "done"  # auto-pushed to XCom

cli.add_task(MyTask(name="complex-job"))
```

> 📖 **Guide:** For detailed patterns — async subclassing, custom constructors, and reusable task types — see [Custom Tasks (Subclassing)](../task-types/custom-tasks.md).

### Task Appearance: `color` and `icon`

Every task can be given a color and an emoji icon to make it visually distinct in terminal output.

```python
from zrb import cli, CmdTask

build = cli.add_task(
    CmdTask(
        name="build",
        cmd="make build",
        color=33,   # Standard SGR color code. 33 = yellow.
        icon="🔨",  # Any emoji or string shown beside the task name.
    )
)
```

`color` accepts SGR foreground codes `30`-`37` (`31` red, `32` green, `33` yellow, `34` blue, `35` magenta, `36` cyan) and `90`-`97` for bright variants. Other values are silently ignored (no color applied). When `None` (default), Zrb assigns one automatically from a rotating palette.

---

## Execution Dependencies (Upstreams)

Tasks rarely operate in isolation. A task will not execute until all its upstreams have successfully completed.

### Method A: Bitwise Operators `>>` and `<<`

Zrb tasks override the shift operators for clean pipeline definitions.

```python
from zrb import cli, CmdTask

task_a = cli.add_task(CmdTask(name="task-a", cmd="echo A"))
task_b = cli.add_task(CmdTask(name="task-b", cmd="echo B"))
task_c = cli.add_task(CmdTask(name="task-c", cmd="echo C"))
task_d = cli.add_task(CmdTask(name="task-d", cmd="echo D"))

# task_a runs before task_b
task_a >> task_b 
# Equivalent to: task_b << task_a

# A task can trigger multiple downstreams:
task_b >> [task_c, task_d]

# Multiple tasks can trigger a single downstream:
task_c << [task_a, task_b]
```

> ⚠️ **Note:** You cannot do `[task_a, task_b] >> task_c`. Put the list on the right side of `<<`, or use the initialization parameter.

### Method B: Initialization Parameter

Best for tasks depending on multiple parallel prerequisites.

```python
task_c = cli.add_task(
    CmdTask(
        name="task-c", 
        cmd="echo C",
        upstream=[task_a, task_b]  # task_c waits for BOTH to finish
    )
)
```

### Method C: `append_*` After Construction

Every edge also has a method, useful when the other task is defined later or in another module. Each takes one task or a list, and skips a task already present:

```python
task_c.append_upstream([task_a, task_b])
task_c.append_successor(notify)
task_c.append_fallback(rollback)
task_c.append_readiness_check(check_port)
```

---

## Flow Control: Successors, Fallbacks, and Conditions

### Conditional Execution (`execute_condition`)

If `execute_condition` evaluates to `False`, the task skips its action but gracefully unblocks its downstreams. Its `successor` tasks are skipped along with it — never run — and because a skipped task satisfies `allow_run_downstream`, anything waiting on one of those successors still resolves instead of hanging. A skipped task is not run later either, whichever upstream reaches it next, and a task that already started is never marked skipped over its own outcome.

```python
from zrb import Env, cli, make_task

@make_task(
    name="deploy",
    group=cli,
    env=Env(name="ENVIRONMENT", default="development"),
    # Can be a boolean, a Tpl template, or a callable taking ctx
    execute_condition=lambda ctx: ctx.env.ENVIRONMENT == "production"
)
def deploy_app(ctx): ...
```

### Successors (On Success)

Tasks that execute *only if* the main task completes successfully.

```python
from zrb import cli, CmdTask, Task

notify_success = Task(name="notify", action=lambda ctx: print("Success!"))

main_job = cli.add_task(
    CmdTask(name="job", cmd="echo 'Doing work'", successor=[notify_success])
)
```

### Fallbacks and Retries (On Failure)

Tasks that execute *only if* the main task fails permanently. `retries` is the number of *extra* attempts and defaults to `2`, so a failing task runs three times before its fallbacks start.

```python
from zrb import cli, CmdTask

alert = CmdTask(name="alert", cmd="echo 'CRITICAL FAILURE'")

flaky_job = cli.add_task(
    CmdTask(
        name="flaky", 
        cmd="exit 1", 
        retries=2,           # Try 3 times total
        retry_period=5.0,    # Wait 5s between retries
        fallback=[alert]     # Run 'alert' if it permanently fails
    )
)
```

A fallback belongs to the task that names it. Two tasks may name the same fallback, and it then runs for whichever of them fails, no matter which one finishes first; a task that succeeds only writes off its own claim on it.

---

## The Execution Lifecycle: How It Works

When you run `zrb my-task`, here is the exact sequence of events:

| Step | Phase | Description |
|------|-------|-------------|
| 1 | **Initiation** | CLI parser identifies `my-task`, creates Session and Context, parses CLI flags into Inputs |
| 2 | **Dependency Resolution** | The whole DAG runs inside one shared `Session`: Zrb resolves all root tasks reachable from `my-task` and executes them within that same session, honoring `upstream` order — this is not a series of independent, recursive `.run()` calls (each `.run()` call creates its own new `Session`) |
| 3 | **Execution Guard** | Evaluates `execute_condition`. If false, task is marked "skipped" |
| 4 | **Action & Readiness** | Executes core `action`. Concurrently runs `readiness_check` tasks. Marks "ready" when checks pass |
| 5 | **Resolution** | Return value pushed to XCom. If successful, triggers Successors. If failed, exhausts `retries` then triggers Fallbacks |

```mermaid
flowchart TB
    subgraph Lifecycle["Execution Lifecycle"]
        Init[Initiation] --> Dep[Dependency] --> Guard[Guard] --> Condition{Condition?}
        Condition -->|false| Skip[Skip]
        Condition -->|true| Execute[Execute] --> Success{Success?}
        Success -->|yes| Successors[Successors]
        Success -->|no| Fallbacks[Fallbacks]
        Successors --> Res[Resolution]
        Fallbacks --> Res[Resolution]
        Skip --> Res[Resolution]
    end

```

---

## Running a Task from Python

A task can run without the CLI. All three forms run its upstreams first, in a new session unless you pass one:

```python
from zrb import StrInput, Task

greet = Task(
    name="greet",
    input=StrInput("user-name", default="world"),
    action=lambda ctx: f"Hello, {ctx.input.user_name}",
)

greet.run(kwargs={"user-name": "Ann"})          # typed values, keyed by input name
greet.run(str_kwargs={"user-name": "Ann"})      # strings, parsed as CLI values
await greet.async_run(kwargs={"user-name": "Ann"})  # inside a running event loop

greet_fn = greet.to_function()   # a plain function: greet_fn(user_name="Ann")
```

`run` uses `asyncio.run()`, so it raises inside an already running loop; use `async_run` there. `run` returns `None` on Ctrl+C instead of raising. `to_function()` takes one snake_case keyword per input, upstreams' included, and carries a generated signature and docstring.

`task.inputs` and `task.envs` include those inherited from upstreams; `task.own_inputs` and `task.own_envs` list only the ones declared on the task itself.

---

## Quick Reference

| Task Creation | Syntax |
|---------------|--------|
| Direct | `cli.add_task(CmdTask(name="x", cmd="..."))` |
| Decorator | `@make_task(name="x", group=cli)` |
| Subclass | `class MyTask(BaseTask): async def _exec_action(self, ctx): ...` |

| Dependency | Syntax |
|------------|--------|
| Chain | `task_a >> task_b` |
| Parallel | `upstream=[task_a, task_b]` |

| Flow Control | Parameter |
|--------------|-----------|
| Condition | `execute_condition=lambda ctx: ...` |
| On success | `successor=[task]` |
| On failure | `fallback=[task]` |
| Retry | `retries=2, retry_period=5.0` |

---

🔖 [Documentation Home](../README.md) > [Core Concepts](./) > Tasks & Execution Lifecycle
