🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Triggers and Schedulers

# Triggers and Schedulers

Most tasks run once and exit. A trigger is a daemon task that waits for an event, and a scheduler is a trigger driven by the clock. Each event runs another task through a `Callback`. Read this page to react to file changes, webhooks, queues or a cron schedule.

## Table of Contents

- [Which one do I need?](#which-one-do-i-need)
- [How does a callback receive an event?](#how-does-a-callback-receive-an-event)
- [How do I react to an event?](#how-do-i-react-to-an-event)
- [How do I run a task on a schedule?](#how-do-i-run-a-task-on-a-schedule)
- [What can the schedule look like?](#what-can-the-schedule-look-like)
- [How do I combine triggers with retries, several callbacks and conditions?](#how-do-i-combine-triggers-with-retries-several-callbacks-and-conditions)
- [How do I stop a daemon?](#how-do-i-stop-a-daemon)
- [Related](#related)

## Which one do I need?

| | `BaseTrigger` | `Scheduler` |
| --- | --- | --- |
| **Fires on** | Events: file changes, webhooks, queue messages, anything you can detect | Time, in cron syntax |
| **Runs forever** | Yes | Yes |
| **Who pushes to XCom** | Your action, by hand | The scheduler, automatically, with the timestamp |
| **Use it for** | Reactive automation | Scheduled automation: reports, cleanups, polling |

## How does a callback receive an event?

To connect an event to a task run, wrap the target task in a `Callback`. The callback maps what the trigger pushed onto its XCom queue into the target task's inputs.

```python
from zrb import Callback, CmdTask, StrInput, Tpl

# The task to run for each event
print_event = CmdTask(
    name="print-event",
    input=StrInput(name="message"),
    cmd=Tpl("echo 'Event received: {ctx.input.message}'"),
)

# The wrapper
my_callback = Callback(
    task=print_event,
    # Map the XCom data from the trigger's queue to the 'message' input
    input_mapping={"message": Tpl("{ctx.xcom.event_queue.pop()}")},
)
```

| `Callback` parameter | Meaning |
| --- | --- |
| `task` | The task to execute for each event. Required |
| `input_mapping` | A map of input name to value, or a callable taking `ctx` and returning the dict. Required: pass `{}` when the task takes no input. A bare string is a literal, so use `Tpl` to read the trigger's queue |
| `xcom_mapping` | A map of parent-session XCom names to names in the callback's session |
| `result_queue`, `error_queue`, `session_name_queue` | XCom queues in the trigger's session that receive the task's result, its error, or its session name |

The callback's task does not need `cli.add_task`. A task that a registered trigger runs through its callback counts as reachable, so it is not reported as unregistered.

For behavior a `Callback` cannot express, subclass `AnyCallback` (`from zrb import AnyCallback`) and implement `async_run(parent_session, session)`. `parent_session` is the trigger's, and `session` is the fresh one created for this event.

## How do I react to an event?

A `BaseTrigger` loops forever, listening for events. When one occurs, its action pushes data to the trigger's XCom queue, and that push fires the callback.

```python
import asyncio
from zrb import cli, BaseTrigger, StrInput

# 1. The long-running listener
async def watch_file(ctx):
    file_path = ctx.input.file_path

    with open(file_path, "r") as f:
        last_content = f.read()

    while True:
        await asyncio.sleep(2)
        with open(file_path, "r") as f:
            current_content = f.read()

        if current_content != last_content:
            ctx.print("File changed!")
            # Push onto the trigger's queue (its queue_name): this fires the Callback
            ctx.xcom.event_queue.push(current_content)
            last_content = current_content

# 2. The trigger task
file_watcher = cli.add_task(
    BaseTrigger(
        name="file-watcher",
        input=StrInput(name="file_path", default="data.txt"),
        queue_name="event_queue",
        action=watch_file,
        callback=my_callback,  # the callback defined above
    )
)
```

Run `zrb file-watcher` and it runs continuously. Every time `data.txt` changes, the `print_event` task runs.

**How the queue works**

- **`queue_name`** defaults to the trigger's own name. It is a plain string, not a template.
- **As an upstream.** A trigger also works as another task's `upstream`. It registers its queue when the graph reaches it, so its action pushes exactly as above.
- **One push, one event.** Each push takes one event off the queue and runs every callback concurrently, each in a fresh session whose XCom holds only that event under `queue_name`. The callback's inputs are copied from the trigger's session.
- **From outside the action**, `trigger.push_exchange_xcom(session, data)` publishes an event, and `trigger.pop_exchange_xcom(session)` removes the oldest pending one (raising `IndexError` when none is pending).
- **Readiness.** A trigger without a `readiness_check` gets a no-op one that passes at once, so tasks downstream of a trigger start as soon as it does. Pass your own check to make them wait until the listener is really up. See [Readiness checks](readiness-checks.md).

The queue mechanics themselves (`push`, `pop`, push callbacks) are in [Context and XCom](context-and-xcom.md#xcom-how-tasks-pass-values).

## How do I run a task on a schedule?

A `Scheduler` is a trigger with a built-in time loop, like a cron daemon. When the schedule matches, it pushes the current timestamp to its XCom queue and fires the callback.

```python
from zrb import cli, CmdTask, Scheduler, Callback, StrInput, Tpl

generate_report = CmdTask(
    name="generate-report",
    input=StrInput(name="timestamp"),
    cmd=Tpl("echo 'Generating report for: {ctx.input.timestamp}'"),
)

daily_scheduler = cli.add_task(
    Scheduler(
        name="daily-report-scheduler",
        schedule="@minutely",  # cron syntax or a preset
        queue_name="cron_queue",
        callback=Callback(
            task=generate_report,
            input_mapping={"timestamp": Tpl("{ctx.xcom.cron_queue.pop()}")},
        ),
    )
)
```

`zrb daily-report-scheduler` stays alive in the foreground and runs `generate_report` every minute. The runnable version of a trigger and a scheduler is [examples/trigger-scheduler](../../examples/trigger-scheduler/README.md).

## What can the schedule look like?

`schedule` takes a preset or a standard five-field cron expression. When omitted it defaults to `@minutely`.

**Presets**

| Keyword | Meaning | Cron equivalent |
| --- | --- | --- |
| `@minutely` | Every minute | `* * * * *` |
| `@hourly` | Every hour | `0 * * * *` |
| `@daily`, `@midnight` | Every day at midnight | `0 0 * * *` |
| `@weekly` | Every Sunday at midnight | `0 0 * * 0` |
| `@monthly` | The 1st of the month at midnight | `0 0 1 * *` |
| `@yearly`, `@annually` | January 1st at midnight | `0 0 1 1 *` |

A pattern is checked when the `Scheduler` is constructed and, for a `Tpl` or callable, before its loop starts. A misspelt keyword such as `@dialy` would otherwise match nothing and print `Monitoring cron pattern` forever, so it raises `ValueError` naming what is accepted.

**Cron fields**, space-separated, in this order:

| Position | Field | Range |
| --- | --- | --- |
| 1 | minute | `0`-`59` |
| 2 | hour | `0`-`23` |
| 3 | day of month | `1`-`31` |
| 4 | month | `1`-`12` |
| 5 | day of week | `0`-`7` (`0` and `7` both mean Sunday) |

**Operators**

| Operator | Example | Meaning |
| --- | --- | --- |
| `*` | `* * * * *` | Every unit |
| `,` | `1,15 * * * *` | Minutes 1 and 15 |
| `-` | `9-17 * * * *` | A range |
| `/` | `*/5 * * * *` | A step: every 5 minutes |
| Combined | `0 9-17/2 * * 1-5` | Every 2 hours from 9 to 17, on weekdays |

```python
# Weekdays at 9 AM
Scheduler(name="daily-report", schedule="0 9 * * 1-5", ...)

# Every 30 minutes during business hours
Scheduler(name="health-check", schedule="*/30 9-18 * * *", ...)

# First day of every quarter
Scheduler(name="quarterly", schedule="0 0 1 1,4,7,10 *", ...)

# Every Monday at 8:30 AM
Scheduler(name="weekly-standup", schedule="30 8 * * 1", ...)
```

To check an expression before you deploy it, run `zrb util cron parse`, which lists its next run times (see [Built-in tasks](builtin-tasks.md)).

## How do I combine triggers with retries, several callbacks and conditions?

**Retry the listener.** Add `retries` to the trigger itself when the listening action may fail temporarily.

```python
file_watcher = cli.add_task(
    BaseTrigger(
        name="robust-watcher",
        action=watch_file,
        callback=my_callback,
        retries=3,
        retry_period=5.0,
    )
)
```

**Fan out or chain.** `callback` also accepts a list, and every callback runs concurrently for each event. To run tasks in sequence instead, chain them with `successor` on the callback's task:

```python
notify = CmdTask(name="notify", cmd="echo 'Event detected!'")
process = CmdTask(name="process", cmd="echo 'Processing...'", successor=[notify])

my_callback = Callback(
    task=process,
    input_mapping={"file": Tpl("{ctx.xcom.event_queue.pop()}")},
)
```

**Run conditionally.** Put an `execute_condition` on the callback's task:

```python
from zrb import Callback, CmdTask, Env, Scheduler, StrInput, Tpl, cli

daily_backup = cli.add_task(
    Scheduler(
        name="backup-scheduler",
        schedule="@daily",
        queue_name="backup_queue",
        callback=Callback(
            task=CmdTask(
                name="run-backup",
                input=StrInput(name="timestamp"),
                env=Env(name="ENABLE_BACKUP", default="false"),
                execute_condition=lambda ctx: ctx.env.ENABLE_BACKUP == "true",
                # The input_mapping below already popped the queue's only item
                cmd=Tpl("echo 'Running backup at {ctx.input.timestamp}'"),
            ),
            input_mapping={"timestamp": Tpl("{ctx.xcom.backup_queue.pop()}")},
        ),
    )
)
```

## How do I stop a daemon?

Both run as foreground daemon processes.

- **Stop it** with `Ctrl+C`, which sends `SIGINT`.
- **Run it in the background** as a system service (systemd, launchd).
- **Confirm it is listening** before dependent work starts by giving it a readiness check.

## Related

- [Context and XCom](context-and-xcom.md) — the queue a trigger pushes to and a callback reads from
- [Readiness checks](readiness-checks.md) — make downstream tasks wait until the listener is up
- [Dependencies and flow](dependencies-and-flow.md) — `successor`, `execute_condition` and retries on the callback's task
- [Custom tasks](custom-tasks.md) — subclass `BaseTask` when `BaseTrigger` is not the shape you need
- [Inputs](inputs.md) — the inputs a callback fills in
- [Built-in tasks](builtin-tasks.md) — `util cron parse` for checking a schedule
- [Examples: trigger-scheduler](../../examples/trigger-scheduler/README.md) — a runnable trigger and scheduler
- [Architecture: Task model](../architecture/1-spine/task-model.md) — where triggers sit in the task family
- [Choosing a harness](../agent/harness-comparison.md) — when zrb fits, compared with other agent harnesses
- [LLM tasks](../agent/llm-tasks.md) — program the agent in Python and put it in a pipeline

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Triggers and Schedulers
