🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Triggers & Schedulers

# Triggers and Schedulers

While most tasks run once and exit, Zrb supports long-running daemon tasks that react to events or time schedules. These are built using the `BaseTrigger` and `Scheduler` classes, combined with the `Callback` wrapper.

---

## Table of Contents

- [The `Callback` Wrapper](#the-callback-wrapper)
- [`BaseTrigger` (Event-Driven)](#1-basetrigger-event-driven)
- [`Scheduler` (Time-Driven)](#2-scheduler-time-driven)
- [Quick Comparison](#quick-comparison)

---

## The `Callback` Wrapper

To connect an event to a task execution, you must wrap the target task in a `Callback` object. The `Callback` maps data emitted by the trigger into the inputs of the target task.

```python
from zrb import Callback, CmdTask, StrInput, Tpl

# The task to run
print_event = CmdTask(
    name="print-event", 
    input=StrInput(name="message"),
    cmd=Tpl("echo 'Event received: {ctx.input.message}'")
)

# The wrapper
my_callback = Callback(
    task=print_event,
    # Map the XCom data from the trigger queue to the 'message' input
    input_mapping={"message": Tpl("{ctx.xcom.event_queue.pop()}")}
)
```

| Callback Parameter | Description |
|-------------------|-------------|
| `task` | The task to execute when triggered |
| `input_mapping` | Map of input name to value (a bare string is a literal; use `Tpl` to read the trigger's queue) |
| `xcom_mapping` | Map of parent-session XCom names to names in the callback's session |
| `result_queue` / `error_queue` / `session_name_queue` | XCom queues in the trigger's session that receive the task's result, error, or session name |

`task` and `input_mapping` are required; pass `input_mapping={}` when the task takes no input. `input_mapping` may also be a callable taking the context and returning the dict.

For behavior a `Callback` cannot express, subclass `AnyCallback` (`from zrb import AnyCallback`) and implement `async_run(parent_session, session)`: `parent_session` is the trigger's, `session` is the fresh one created for this event.

The callback's task does not need to be registered with `cli.add_task`: a task that a registered trigger runs through its callback counts as reachable, so it is not reported as unregistered.

---

## 1. `BaseTrigger` (Event-Driven)

A `BaseTrigger` is a daemon task that loops forever, listening for events (like file changes, webhook receives, etc.). When an event occurs, it pushes data to its `XCom` queue, which automatically fires its `callback`.

### When to Use

| Use Case | Example |
|----------|---------|
| File watching | React to file changes |
| Webhooks | Handle incoming webhook events |
| Message queues | Listen to RabbitMQ, Redis pub/sub |
| Custom events | Any event source |

### Example: A File Watcher

```python
import asyncio
from zrb import cli, BaseTrigger, StrInput

# 1. The long-running listener function
async def watch_file(ctx):
    file_path = ctx.input.file_path
    
    # Read initial state
    with open(file_path, "r") as f:
        last_content = f.read()

    # Infinite loop checking for changes
    while True:
        await asyncio.sleep(2)
        with open(file_path, "r") as f:
            current_content = f.read()
        
        if current_content != last_content:
            ctx.print("File changed!")
            # Push the new content onto the trigger's XCom queue (by the
            # queue_name given below) — this automatically fires the Callback.
            ctx.xcom.event_queue.push(current_content)
            last_content = current_content

# 2. Define the Trigger Task
file_watcher = cli.add_task(
    BaseTrigger(
        name="file-watcher",
        input=StrInput(name="file_path", default="data.txt"),
        queue_name="event_queue",  # The XCom queue name
        action=watch_file,
        callback=my_callback      # The callback defined above
    )
)
```

When you run `zrb file-watcher`, it will run continuously. Every time `data.txt` is modified, the `print_event` task will execute.

### How the Queue Works

- `queue_name` defaults to the trigger's own name. It is a plain string, not a template.
- A trigger also works as another task's `upstream`: it registers its queue when the graph reaches it, so its action pushes exactly as in the example above.
- Each push takes one event off the queue and runs every callback concurrently, each in a fresh session whose XCom holds only that event under `queue_name`. The callback's inputs are copied from the trigger's session.
- From outside the action, `trigger.push_exchange_xcom(session, data)` publishes an event and `trigger.pop_exchange_xcom(session)` removes the oldest pending one (raising `IndexError` when none is pending).
- A trigger with no `readiness_check` gets a no-op one that passes at once, so tasks downstream of a trigger start as soon as it does. Pass your own check to make them wait until the listener is really up.

---

## 2. `Scheduler` (Time-Driven)

The `Scheduler` is a specialized trigger with a built-in time loop. It acts like a Cron daemon. When the schedule matches, it pushes the current timestamp to its XCom queue and fires its callback.

### When to Use

| Use Case | Example |
|----------|---------|
| Periodic reports | Daily/weekly report generation |
| Scheduled maintenance | Cleanup tasks |
| Polling | Check external services periodically |

### Example: A Daily Cron Job

```python
from zrb import cli, CmdTask, Scheduler, Callback, StrInput, Tpl

# The job to run
generate_report = CmdTask(
    name="generate-report",
    input=StrInput(name="timestamp"),
    cmd=Tpl("echo 'Generating report for: {ctx.input.timestamp}'")
)

# The Scheduler daemon
daily_scheduler = cli.add_task(
    Scheduler(
        name="daily-report-scheduler",
        schedule="@minutely",  # Cron syntax or presets
        queue_name="cron_queue",
        callback=Callback(
            task=generate_report,
            input_mapping={"timestamp": Tpl("{ctx.xcom.cron_queue.pop()}")}
        )
    )
)
```

When you run `zrb daily-report-scheduler`, the process remains alive in the foreground, executing the `generate_report` task every minute.

The presets and the full cron format are listed under [Schedule Syntax](#schedule-syntax-crontab).

---

## Quick Comparison

| Feature | `BaseTrigger` | `Scheduler` |
|---------|---------------|-------------|
| **Trigger** | Events (file, webhook, etc.) | Time (cron) |
| **Runs forever** | Yes | Yes |
| **XCom push** | Manual | Automatic (timestamp) |
| **Use case** | Reactive automation | Scheduled automation |

---

## Schedule Syntax (Crontab)

The `Scheduler` accepts standard cron expressions or preset keywords.

### Preset Keywords

| Keyword | Meaning | Cron Equivalent |
|---------|---------|-----------------|
| `@minutely` | Every minute | `* * * * *` |
| `@hourly` | Every hour | `0 * * * *` |
| `@daily` | Every day at midnight | `0 0 * * *` |
| `@weekly` | Every Sunday at midnight | `0 0 * * 0` |
| `@monthly` | 1st of month at midnight | `0 0 1 * *` |
| `@yearly` / `@annually` | January 1st at midnight | `0 0 1 1 *` |
| `@midnight` | Same as `@daily` | `0 0 * * *` |

When `schedule` is omitted, it defaults to `@minutely`.

A pattern is checked when the `Scheduler` is constructed — and, for a `Tpl` or callable, before its loop starts. A misspelt keyword such as `@dialy` would otherwise match nothing and print `Monitoring cron pattern` forever, so it raises `ValueError` naming what is accepted instead.

### Standard Cron Format

```python
Scheduler(
    name="custom-schedule",
    schedule="*/15 * * * *",  # Every 15 minutes
    ...
)
```

The schedule is five space-separated fields, in this order:

| Position | Field | Range |
|----------|-------|-------|
| 1 | minute | `0`-`59` |
| 2 | hour | `0`-`23` |
| 3 | day of month | `1`-`31` |
| 4 | month | `1`-`12` |
| 5 | day of week | `0`-`7` (`0` and `7` both mean Sunday) |

So in `*/15 * * * *` the `*/15` is the minute field and the four `*` are hour, day of month, month, and day of week.

### Cron Operators

| Operator | Example | Meaning |
|----------|---------|---------|
| `*` | `* * * * *` | Every unit |
| `,` | `1,15 * * * *` | Minutes 1 and 15 |
| `-` | `9-17 * * * *` | Range (9 AM to 5 PM) |
| `/` | `*/5 * * * *` | Step (every 5 minutes) |
| Combined | `0 9-17/2 * * 1-5` | Every 2 hours from 9-5, weekdays |

### Real-World Examples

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

---

## Advanced Trigger Patterns

### Trigger with Retry Logic

Add retry to the trigger itself when the listening action may temporarily fail:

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

### Multiple Callbacks on One Trigger

`callback` also accepts a list — `callback=[callback_a, callback_b]` — and every callback runs concurrently for each event. To run tasks in sequence instead, chain them with `successor` on the callback's task:

```python
notify = CmdTask(name="notify", cmd="echo 'Event detected!'")
process = CmdTask(name="process", cmd="echo 'Processing...'", successor=[notify])

my_callback = Callback(
    task=process,
    input_mapping={"file": Tpl("{ctx.xcom.event_queue.pop()}")}
)
```

### Scheduler with Conditional Execution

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
            input_mapping={"timestamp": Tpl("{ctx.xcom.backup_queue.pop()}")}
        )
    )
)
```

---

## Daemon Lifecycle

Both `BaseTrigger` and `Scheduler` run as foreground daemon processes. To stop them:

- Press `Ctrl+C` to send `SIGINT`
- Set up a system service (systemd, launchd) for background execution
- Use a readiness check on the daemon to confirm it's listening before proceeding

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Triggers & Schedulers
