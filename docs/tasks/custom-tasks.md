🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Custom Tasks

# Custom Tasks

When `Task`, `CmdTask` and `@make_task` are not enough, because you want reusable task logic with its own constructor, shared state or async setup, subclass `BaseTask`. This is the main extension point for new kinds of task.

## Table of Contents

- [When should I subclass?](#when-should-i-subclass)
- [What is the smallest subclass?](#what-is-the-smallest-subclass)
- [What does `_exec_action` do?](#what-does-_exec_action-do)
- [How do retries work in a subclass?](#how-do-retries-work-in-a-subclass)
- [How do I add constructor parameters?](#how-do-i-add-constructor-parameters)
- [How do I ship a reusable task with its own inputs and envs?](#how-do-i-ship-a-reusable-task-with-its-own-inputs-and-envs)
- [Guidelines](#guidelines)
- [Related](#related)

## When should I subclass?

| Approach | Use it for |
| --- | --- |
| `Task(action=lambda ...)` | Quick inline tasks |
| `@make_task` | Single-use tasks with simple logic |
| Subclass `BaseTask` | Reusable task types, custom constructor parameters, state kept on the task |

If you only need a different action once, prefer the first two. Subclass when you will create the same kind of task more than once, or want others to.

## What is the smallest subclass?

A `name` and an `_exec_action` coroutine.

```python
from zrb import BaseTask, cli
from zrb.context.any_context import AnyContext

class GreetTask(BaseTask):
    async def _exec_action(self, ctx: AnyContext):
        ctx.print(f"Hello from {self.name}!")

cli.add_task(GreetTask(name="greet"))
```

```bash
zrb greet
# Hello from greet!
```

`Task` is a plain subclass of `BaseTask` that adds nothing, so you can subclass either. Do not override `run()` or `async_run()`. Those are the entry points the CLI calls, with the signature `(self, session=None, str_kwargs=None, kwargs=None)`, and overriding them breaks task invocation. The built-in subclasses (`CmdTask`, `HttpCheck`, `Scaffolder`, `Scheduler`, and others) all override `_exec_action`.

## What does `_exec_action` do?

`_exec_action` is an async method that receives `ctx` and returns a value, which is pushed to [XCom](context-and-xcom.md). It is the one hook that carries your logic, alongside `__init__` for defaults and custom parameters.

| Method | When it runs | Override it for |
| --- | --- | --- |
| `__init__` | When you define the task | Defaults and custom parameters |
| `_exec_action(ctx)` (async) | Each time the task executes | The main action: the primary override |

```python
from zrb import BaseTask, IntInput
from zrb.context.any_context import AnyContext


class ComputeTask(BaseTask):
    def __init__(self, **kwargs):
        super().__init__(input=IntInput("base", default=21), **kwargs)

    async def _exec_action(self, ctx: AnyContext):
        result = self._compute(ctx)
        ctx.print(f"Result: {result}")
        return result  # pushed to XCom

    def _compute(self, ctx):
        # An internal helper, not a lifecycle method
        return ctx.input.base * 2
```

For I/O-bound work, `await` inside `_exec_action`:

```python
import asyncio
from zrb import BaseTask
from zrb.context.any_context import AnyContext

class AsyncComputeTask(BaseTask):
    async def _exec_action(self, ctx: AnyContext):
        ctx.print("Starting async computation...")
        await asyncio.sleep(1)
        return 42
```

Calling sync code inside `_exec_action` works, but a blocking call (heavy I/O, CPU work) holds the event loop and stalls sibling tasks. Wrap it in `asyncio.to_thread(...)`, as shown in [Python and shell tasks](python-and-shell-tasks.md#how-do-i-keep-a-blocking-action-from-stalling-other-tasks).

## How do retries work in a subclass?

`_exec_action` takes part in the normal [retry mechanism](dependencies-and-flow.md#what-runs-when-a-task-fails). Raise an exception to trigger a retry.

```python
class FlakyTask(BaseTask):
    def __init__(self, **kwargs):
        super().__init__(retries=3, retry_period=1.0, **kwargs)

    async def _exec_action(self, ctx: AnyContext):
        # Retried up to 3 additional times on failure
        response = await some_http_call()
        if response.status != 200:
            raise RuntimeError("API failed")
        return response.data
```

## How do I add constructor parameters?

Accept `**kwargs`, pass them to `super().__init__()`, and keep your own values on `self`.

```python
from zrb import BaseTask, Task, cli
from zrb.context.any_context import AnyContext

class DatabaseTask(BaseTask):
    def __init__(self, connection_string: str = "", **kwargs):
        super().__init__(**kwargs)
        self._connection_string = connection_string

    async def _exec_action(self, ctx: AnyContext):
        ctx.print(f"Connecting to {self._connection_string}")
        # ... database logic ...

prepare_task = Task(name="prepare", action=lambda ctx: ctx.print("Preparing..."))
db_job = DatabaseTask(
    name="migrate",
    connection_string="postgresql://localhost/mydb",
    upstream=[prepare_task],
    retries=2,
)
cli.add_task(db_job)
```

## How do I ship a reusable task with its own inputs and envs?

Build the inputs and envs inside `__init__`, so every instance carries them and callers do not repeat them.

```python
from zrb import BaseTask, Env, StrInput, cli

class ApiCallTask(BaseTask):
    def __init__(
        self,
        name: str,
        endpoint: str,
        method: str = "GET",
        **kwargs,
    ):
        inputs = [
            StrInput(
                name="payload",
                description="JSON payload for the request",
                default="{}",
            ),
        ]
        envs = [
            Env(name="API_KEY", default=""),  # read from the OS, falling back to the default
        ]
        super().__init__(name=name, input=inputs, env=envs, **kwargs)
        self._endpoint = endpoint
        self._method = method

    async def _exec_action(self, ctx):
        import httpx
        async with httpx.AsyncClient() as client:
            response = await client.request(
                method=self._method,
                url=self._endpoint,
                headers={"Authorization": f"Bearer {ctx.env.API_KEY}"},
                data=ctx.input.payload,
            )
        return response.json()

# Use it like any built-in task
cli.add_task(
    ApiCallTask(
        name="get-users",
        endpoint="https://api.example.com/users",
    )
)
```

This `ApiCallTask` overrides only the constructor and `_exec_action`. Keep such classes in a plain Python module and import them from `zrb_init.py`, so many projects can share them.

## Guidelines

1. **Accept `**kwargs`** in `__init__` and pass them to `super().__init__()`. Every standard parameter (`upstream`, `retries`, `color`, ...) then stays usable.
2. **`_exec_action` is async.** `await` your I/O directly, and hand blocking work to `asyncio.to_thread`.
3. **Document your parameters.** Constructor docstrings show up in IDE tooltips.
4. **Copy an existing pattern.** `CmdTask` (`src/zrb/task/cmd_task.py`), `HttpCheck` and `Scaffolder` all override `_exec_action`.
5. **Prefer composition over deep inheritance.** If you reach three levels of subclassing, compose with `upstream` and `successor` instead.

## Related

- [Defining tasks](defining-tasks.md) — the other two ways to define a task, and the shared parameters your `**kwargs` forward
- [Python and shell tasks](python-and-shell-tasks.md) — the built-in task types, and the blocking-action pitfall
- [Dependencies and flow](dependencies-and-flow.md) — retries, fallbacks and the lifecycle your subclass takes part in
- [Context and XCom](context-and-xcom.md) — what `ctx` gives `_exec_action`
- [Readiness checks](readiness-checks.md) and [Triggers and schedulers](triggers-and-schedulers.md) — built-in `BaseTask` subclasses to read as models
- [Testing tasks](testing-tasks.md) — test a subclass with a mock context
- [Architecture: Task model](../architecture/1-spine/task-model.md) — how `BaseTask` is built
- [Examples: async-task](../../examples/async-task/README.md) — a runnable async task
- [File operations](file-operations.md) — generate files from templates and sync them

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Custom Tasks
