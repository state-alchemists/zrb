🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Context and XCom

# Context and XCom

How data moves through a pipeline: what `ctx` gives a running task, when a string is rendered as a template, and how one task hands a value to another through XCom.

## Table of Contents

- [What are Session, Context and XCom?](#what-are-session-context-and-xcom)
- [What does `ctx` hold?](#what-does-ctx-hold)
- [When are strings rendered?](#when-are-strings-rendered)
- [XCom: how tasks pass values](#xcom-how-tasks-pass-values)
- [How do I push and read values by hand?](#how-do-i-push-and-read-values-by-hand)
- [How do I use XCom in commands and templates?](#how-do-i-use-xcom-in-commands-and-templates)
- [Which XCom patterns are common?](#which-xcom-patterns-are-common)
- [What goes wrong with XCom?](#what-goes-wrong-with-xcom)
- [How do helper functions reach `ctx`?](#how-do-helper-functions-reach-ctx)
- [Quick reference](#quick-reference)
- [Related](#related)

## What are Session, Context and XCom?

| Concept | Analogy | Purpose |
| --- | --- | --- |
| **Session** | Factory floor | Manages one workflow run from start to finish |
| **Context** (`ctx`) | Workbench | Holds everything a single task needs |
| **XCom** | Conveyor belt | Lets tasks pass data to each other |

## What does `ctx` hold?

When a task runs its `action`, zrb passes it a `Context`, universally called `ctx`.

**Data and state**

| Attribute | What it is |
| --- | --- |
| `ctx.input` | Parsed user inputs, aggregated from the task and all its upstreams |
| `ctx.env` | Resolved environment variables, aggregated from the task and all its upstreams |
| `ctx.xcom` | The data-sharing queues. One dict shared by the whole session, not filtered by `upstream` |
| `ctx.args` | Positional CLI arguments left over after the inputs took theirs |
| `ctx.attempt` | The current attempt number: `1` on the first try (see `retries`) |
| `ctx.is_tty`, `ctx.is_web_mode` | Whether the run is attached to a terminal, or driven by the web UI |
| `ctx.session` | The running `Session` (`ctx.session.name` is its name) |

The task's own name is not exposed on `ctx`. Use the literal string you passed as `name=...`.

**Methods**

| Method | What it does |
| --- | --- |
| `ctx.print(*values)` | Print with the task's color and name prefix |
| `ctx.log_debug(msg)`, `ctx.log_info(msg)`, `ctx.log_warning(msg)`, `ctx.log_error(msg)`, `ctx.log_critical(msg)` | Print a `[LEVEL]` line to stderr, shown only when `ZRB_LOGGING_LEVEL` (default `WARNING`) is at or below that level. Like every `ctx.print`, the line also goes to the session log |
| `ctx.render(template)` | Render an f-string-style template (single `{}`, evaluated against `ctx` and helpers) |
| `ctx.render_bool(template)`, `ctx.render_int(template)`, `ctx.render_float(template)` | Render, then convert. A value already of that type is returned as is. `render_bool` accepts `true`/`false`, `yes`/`no`, `y`/`n`, `on`/`off`, `1`/`0`, `active`/`inactive`, plus `ok`/`okay` for true (any case), and raises `ValueError` otherwise |

```python
from zrb import make_task, cli, StrInput

@make_task(name="context-demo", group=cli, input=StrInput(name="user", default="Zrb"))
def demo(ctx):
    ctx.log_info("Task started")
    rendered = ctx.render("Hello {ctx.input.user}!")
    ctx.print(rendered)
```

The log level setting is documented in [Environment variables](../configuration/env-vars.md).

## When are strings rendered?

Rendering is opt-in. `ctx.render()` is an explicit call, so it always renders. Task attributes work the other way round: a bare `str` is a literal and is never rendered, so braces meant for the shell (`${VAR}`, `awk '{print}'`) pass through untouched. Wrap the string in `Tpl` to ask for rendering.

```python
from zrb import CmdTask, StrInput, Tpl, cli

cli.add_task(CmdTask(name="literal", cmd="echo '{not-a-template}'"))

cli.add_task(
    CmdTask(
        name="templated",
        input=StrInput(name="who", default="world"),
        cmd=Tpl("echo 'hello {ctx.input.who}'"),
    )
)
```

- **`Tpl`** is accepted anywhere an attribute is typed `StrAttr`, `BoolAttr`, `IntAttr` or `FloatAttr`. It renders to text, and the attribute's own type coerces the result (`BoolAttr` through `to_boolean`, `IntAttr` through `int`).
- **A callable `(ctx) -> value`** is the third option. Reach for it when the value needs branching or a call into your own code.
- **In a loop, prefer `Tpl`.** `Tpl(f"echo {n}")` binds `n` eagerly, while `lambda ctx: f"echo {n}"` captures the variable and hands every task the last value.

## XCom: how tasks pass values

XCom (cross-communication) is how tasks pass values to each other. Each session holds a `DotDict` that maps a task name to an `Xcom` queue, a FIFO `collections.deque` subclass exported as `zrb.Xcom`. Every task in the run's graph gets an empty queue when the run starts, and `ctx.xcom` is that mapping.

- **Pushing is automatic.** The return value of a task's action is pushed to the queue named after the task.
- **Reading is by name.** A downstream task reads `ctx.xcom["upstream-task-name"]`.
- **Visibility is session-wide.** `upstream` controls execution order only. Any task can read any queue of the same session once the producing task has run.

```python
from zrb import cli, CmdTask, Tpl

# Pushes a CmdResult: in a template it renders as its stdout ("42");
# in Python, read `.output`
create_magic_number = cli.add_task(
    CmdTask(name="create-magic-number", cmd="echo 42")
)

show_magic_number = cli.add_task(
    CmdTask(
        name="show-magic-number",
        upstream=[create_magic_number],  # the dependency is required
        cmd=Tpl("echo 'The magic number is: {ctx.xcom['create-magic-number'].pop()}'"),
    )
)
```

What a task pushes depends on its type. A Python action pushes whatever it returns. A `CmdTask` pushes a `CmdResult` as is, with stdout as `output`, stderr as `error` and the shown text as `display` (it holds no exit code). A `CmdResult` stringifies to the command's stdout, so `str(result)` gives `"Hello from shell"` for `echo 'Hello from shell'`.

### Queue methods

| Method | What it does | Returns |
| --- | --- | --- |
| `.push(value)` | Add a value at the end | `None` |
| `.pop()` / `.popleft()` | Remove and return the oldest item (FIFO, unlike a plain `deque`) | The value |
| `.popright()` | Remove and return the newest item | The value |
| `.peek()` | View the oldest item without removing it | The value |
| `.get(default_value=None)` | Read the newest value without removing it; `default_value` if empty | The value or the default |
| `.set(value)` | Push a value, then discard everything except it | `None` |

- **Callbacks.** `append_push_callback(fn)` and `append_pop_callback(fn)` register zero-argument callables that run after every push (`push`, `append`, `extend`, `insert`, ...) or pop (`pop`, `popleft`, `popright`, `remove`), in registration order. The callback gets no value; read the queue for it. This is how a [`BaseTrigger`](triggers-and-schedulers.md) fires its callbacks.
- **Your own queue.** Give a task a queue under a name of your choice by assigning one: `ctx.xcom["events"] = Xcom()`.

## How do I push and read values by hand?

Push as many values as you like. The implicit `return None` of an action is pushed after them, so the queue below ends as `["first", "second", None]`.

```python
from zrb import cli, make_task

@make_task(name="worker", group=cli)
def work(ctx):
    ctx.xcom["worker"].push("first")
    ctx.xcom["worker"].push("second")

@make_task(name="consumer", upstream=[work], group=cli)
def consume(ctx):
    first = ctx.xcom["worker"].peek()     # "first", still on the queue
    first = ctx.xcom["worker"].pop()      # "first", now removed
    second = ctx.xcom["worker"].pop()     # "second"
    returned = ctx.xcom["worker"].pop()   # None: worker's return value
    empty = ctx.xcom["worker"].get()      # None: the queue is empty
    # another .pop() would raise IndexError
```

## How do I use XCom in commands and templates?

Any `Tpl` can read XCom, not only a `CmdTask` command. Use the bracket form when the task name has a hyphen, since `ctx.xcom.my-task` is not valid Python.

```python
from zrb import CmdTask, Scaffolder, Tpl, cli

creator = cli.add_task(CmdTask(name="creator", cmd="echo 'my-app'"))

scaffold = cli.add_task(
    Scaffolder(
        name="scaffold",
        upstream=[creator],
        source_path="./templates/app",
        destination_path=Tpl("./projects/{ctx.xcom['creator'].peek()}"),
        transform_content={
            "APP_NAME": Tpl("{ctx.xcom['creator'].peek()}")
        },
    )
)
```

`creator` pushes one value, but a template can be read more than once: by `destination_path`, and by the content transformer once per file it rewrites. Use `.peek()`, which does not consume, in every such place. A `.pop()` in `transform_content` would empty the queue on the first file and raise on the second.

## Which XCom patterns are common?

**Fan-in.** A task with several upstreams reads each queue by name.

```python
@make_task(name="aggregator", upstream=[source_a, source_b, source_c], group=cli)
def aggregate(ctx):
    # The queue name is the `name=` of the producing task
    results = [
        ctx.xcom["source-a"].pop(),
        ctx.xcom["source-b"].pop(),
        ctx.xcom["source-c"].pop(),
    ]
    ctx.print(f"Aggregated: {results}")
    return results
```

**Pipeline stages.** Each stage reads the previous stage's queue and returns a value for the next.

```python
fetch = cli.add_task(CmdTask(name="fetch", cmd="curl https://api.example.com/data"))

@make_task(name="transform", upstream=[fetch], group=cli)
def transform(ctx):
    raw = ctx.xcom["fetch"].pop()  # a CmdResult, not a plain string
    return str(raw).upper()

save = cli.add_task(
    CmdTask(
        name="save",
        upstream=[transform],
        cmd=Tpl("echo '{ctx.xcom[\"transform\"].pop()}' > output.txt"),
    )
)
```

**Broadcast.** Each consumer's `.pop()` removes one item, so one producer feeding several consumers must push several copies, or have them `.peek()`. Here the two pushes plus the returned value leave three copies:

```python
@make_task(name="broadcaster", group=cli)
def broadcast(ctx):
    value = {"config": "production"}
    ctx.xcom["broadcaster"].push(value)
    ctx.xcom["broadcaster"].push(value)
    return value
```

**Trigger callbacks.** A `BaseTrigger` pushes to a queue and a `Callback` maps it into a task's inputs. That pattern has its own page: [Triggers and schedulers](triggers-and-schedulers.md#how-does-a-callback-receive-an-event).

## What goes wrong with XCom?

| Issue | Behavior | What to do |
| --- | --- | --- |
| Pop from an empty queue | `pop()` raises `IndexError` | Use `.get()`, which returns `None` |
| Reading a task that has not run | `ctx.xcom["other"]` raises `KeyError` if that task is not in this run's graph. `.pop()` and `.peek()` raise `IndexError` if it has not pushed yet, or the value was already popped | `upstream` orders execution only. Make sure the producer has run and pushed before you read |
| Action returns nothing | The implicit `None` is still pushed, after anything pushed by hand | Account for the trailing `None`, or return the value instead of pushing it |
| Several pops | Each `.pop()` removes one item | Push once per consumer, or use `.peek()` |
| Task name with a hyphen | `ctx.xcom.my-task` is invalid Python | Use `ctx.xcom["my-task"]` |
| Large data | XCom is an in-memory `deque` | Not meant for payloads above about 1 MB |
| Non-serializable types | Queues hold Python objects | They live and die with the process; nothing is persisted |

## How do helper functions reach `ctx`?

Inside an action `ctx` is an argument. Helper code called from that action can reach the same `ctx` without passing it down, through `get_current_ctx()` and `zrb_print()`.

```python
from zrb.context.any_context import get_current_ctx, zrb_print

def my_helper():
    # Works anywhere inside a running task
    ctx = get_current_ctx()
    ctx.log_info("Called from a helper!")

    # zrb_print does the same lookup internally
    zrb_print("Hello from a helper!")
```

`get_current_ctx()` raises `RuntimeError` outside a running task, while `zrb_print()` falls back to the standard `print()`. This suits utility functions that only ever run inside tasks, so you avoid threading `ctx` through every signature. The design behind it is in [Technical specs: Context propagation](../technical-specs/context-propagation.md).

## Quick reference

| I want to... | Write |
| --- | --- |
| Read an input | `ctx.input.<name>` |
| Read an env var | `ctx.env.<name>` |
| Read an upstream's value (and remove it) | `ctx.xcom["task-name"].pop()` |
| Read it without removing | `ctx.xcom["task-name"].peek()` |
| Read the latest value, or `None` | `ctx.xcom["task-name"].get()` |
| Push a value | `ctx.xcom["my-task-name"].push(value)` (use the literal name you gave the task) |
| Push by returning | `return value` from the action |
| Read XCom in a command | `Tpl("echo '{ctx.xcom[\"my-task\"].pop()}'")` |

## Related

- [Defining tasks](defining-tasks.md) — the `action` that receives `ctx`
- [Dependencies and flow](dependencies-and-flow.md) — the edges that decide when a producer has run
- [Inputs](inputs.md) and [Environments](environments.md) — what `ctx.input` and `ctx.env` are made of
- [Python and shell tasks](python-and-shell-tasks.md) — what a `Task` and a `CmdTask` push (`CmdResult`)
- [Triggers and schedulers](triggers-and-schedulers.md) — XCom queues as the event channel of a trigger
- [File operations](file-operations.md) — `Scaffolder` templates that read XCom
- [Technical specs: Context propagation](../technical-specs/context-propagation.md) — how `ctx` is carried implicitly
- [LLM prompts](../agent/prompts.md) — `{ctx.xcom[...]}` in agent messages
- [Examples: task-dependencies](../../examples/task-dependencies/README.md) — passing results along a chain
- [Logging](../operations/logging.md) — where diagnostics go and how to change them
- [Custom tasks](custom-tasks.md) — write your own task class
- [Testing tasks](testing-tasks.md) — test tasks with pytest

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Context and XCom
