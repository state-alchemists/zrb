🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Dependencies and Flow

# Dependencies and Flow

How tasks are ordered, when one is skipped or retried, what runs after success or failure, and how to run a task from Python. Read it when a pipeline has more than one task.

## Table of Contents

- [How do I make one task wait for another?](#how-do-i-make-one-task-wait-for-another)
- [How do I skip a task?](#how-do-i-skip-a-task)
- [What runs after a task succeeds?](#what-runs-after-a-task-succeeds)
- [What runs when a task fails?](#what-runs-when-a-task-fails)
- [What happens when I run a task?](#what-happens-when-i-run-a-task)
- [How do I run a task from Python?](#how-do-i-run-a-task-from-python)
- [Related](#related)

## How do I make one task wait for another?

A task does not start until all its upstreams have completed. Three spellings make the same edge; pick the one that reads best.

**Operators `>>` and `<<`** read as a pipeline:

```python
from zrb import cli, CmdTask

task_a = cli.add_task(CmdTask(name="task-a", cmd="echo A"))
task_b = cli.add_task(CmdTask(name="task-b", cmd="echo B"))
task_c = cli.add_task(CmdTask(name="task-c", cmd="echo C"))
task_d = cli.add_task(CmdTask(name="task-d", cmd="echo D"))

# task_a runs before task_b (same as: task_b << task_a)
task_a >> task_b

# One task triggers several downstreams
task_b >> [task_c, task_d]

# Several tasks trigger one downstream
task_c << [task_a, task_b]
```

`[task_a, task_b] >> task_c` does not work, because a list has no `>>`. Put the list on the right of `<<`, or use the constructor parameter.

**The `upstream` parameter** suits a task with several prerequisites that run in parallel:

```python
task_e = cli.add_task(
    CmdTask(
        name="task-e",
        cmd="echo E",
        upstream=[task_a, task_b],  # waits for BOTH
    )
)
```

**The `append_*` methods** add an edge after construction, useful when the other task is defined later or in another module. Each takes one task or a list and skips a task already present:

```python
task_e.append_upstream([task_c, task_d])
task_e.append_successor(task_a)
task_e.append_fallback(task_b)
task_e.append_readiness_check(check_port)
```

Inputs and envs travel along these edges: a task sees everything its upstreams declare. See [Inputs](inputs.md) and [Environments](environments.md). The runnable version is [examples/task-dependencies](../../examples/task-dependencies/README.md).

## How do I skip a task?

Set `execute_condition`. When it evaluates to false, the task skips its action but still unblocks its downstreams.

```python
from zrb import Env, cli, make_task

@make_task(
    name="deploy",
    group=cli,
    env=Env(name="ENVIRONMENT", default="development"),
    # A bool, a Tpl template, or a callable taking ctx
    execute_condition=lambda ctx: ctx.env.ENVIRONMENT == "production",
)
def deploy_app(ctx): ...
```

- **A skipped task is not a failure.** Its own `successor` tasks are skipped with it and never run.
- **Nothing hangs.** A skipped task satisfies `allow_run_downstream`, so anything waiting on one of those successors still resolves.
- **A skip is final.** The task is not run later, whichever upstream reaches it next, and a task that already started is never marked skipped over its own outcome.
- **A bare string is a literal**, not a template. Use `Tpl` (see [Context and XCom → Rendering is opt-in](context-and-xcom.md#when-are-strings-rendered)) to render it.

## What runs after a task succeeds?

`successor` tasks run only when the main task completes successfully.

```python
from zrb import cli, CmdTask, Task

notify_success = Task(name="notify", action=lambda ctx: print("Success!"))

main_job = cli.add_task(
    CmdTask(name="job", cmd="echo 'Doing work'", successor=[notify_success])
)
```

## What runs when a task fails?

A failing task is retried first, then its `fallback` tasks run. `retries` counts the extra attempts and defaults to `2`, so a failing task runs three times before any fallback starts.

```python
from zrb import cli, CmdTask

alert = CmdTask(name="alert", cmd="echo 'CRITICAL FAILURE'")

flaky_job = cli.add_task(
    CmdTask(
        name="flaky",
        cmd="exit 1",
        retries=2,          # three attempts in total
        retry_period=5.0,   # wait 5 seconds between attempts
        fallback=[alert],   # runs if it still fails
    )
)
```

- **`retry_if`** takes the exception and returns a bool. A falsy result fails the task at once instead of retrying.
- **A fallback belongs to the task that names it.** Two tasks may name the same fallback, and it then runs for whichever of them fails, whichever finishes first. A task that succeeds only writes off its own claim on it.

## What happens when I run a task?

When you run `zrb my-task`, the steps are:

| Step | Phase | What happens |
| --- | --- | --- |
| 1 | **Initiation** | The CLI parser finds `my-task`, creates a `Session` and a `Context`, and parses flags into inputs |
| 2 | **Dependency resolution** | One shared `Session` runs the whole graph: every root task reachable from `my-task` executes in that session, honoring `upstream` order |
| 3 | **Execution guard** | `execute_condition` is evaluated. If false, the task is marked skipped |
| 4 | **Action and readiness** | The `action` runs. Any `readiness_check` tasks run alongside it, and the task is marked ready when they pass |
| 5 | **Resolution** | The return value goes to XCom. On success the successors run. On failure, retries run out and then the fallbacks run |

```mermaid
flowchart TB
    Init[Initiation] --> Dep[Dependency resolution] --> Guard[Execution guard] --> Condition{Condition?}
    Condition -->|false| Skip[Skip]
    Condition -->|true| Execute[Execute] --> Success{Success?}
    Success -->|yes| Successors[Successors]
    Success -->|no| Fallbacks[Fallbacks]
    Successors --> Res[Resolution]
    Fallbacks --> Res
    Skip --> Res
```

Step 2 is not a series of recursive `.run()` calls: each `.run()` call creates its own new `Session`, while the graph of one CLI invocation shares one. The internals are in [Architecture: Task execution](../architecture/1-spine/task-execution.md).

## How do I run a task from Python?

A task can run without the CLI. All three forms run the task's upstreams first, in a new session unless you pass one.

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

- **`run`** uses `asyncio.run()`, so it raises inside an already running loop. Use `async_run` there. It returns `None` on Ctrl+C instead of raising.
- **`to_function()`** takes one snake_case keyword per input, upstreams' included, and carries a generated signature and docstring.
- **`task.inputs` and `task.envs`** include what the task inherits from upstreams. `task.own_inputs` and `task.own_envs` list only what the task declares itself.

Tests use these same calls: see [Testing tasks](testing-tasks.md).

## Related

- [Defining tasks](defining-tasks.md) — the parameters (`upstream`, `successor`, `fallback`, `retries`, `execute_condition`) this page explains
- [Readiness checks](readiness-checks.md) — make a downstream wait for a long-running task to be ready, not finished
- [Context and XCom](context-and-xcom.md) — how data flows along the edges you draw here
- [Triggers and schedulers](triggers-and-schedulers.md) — daemon tasks that start a task per event instead of once
- [Testing tasks](testing-tasks.md) — asserting on a pipeline's wiring and results
- [Examples: task-dependencies](../../examples/task-dependencies/README.md) — a runnable chain of tasks
- [Architecture: Task execution](../architecture/1-spine/task-execution.md) — how the executor schedules the graph
- [Custom tasks](custom-tasks.md) — write your own task class

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Dependencies and Flow
