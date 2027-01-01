🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Readiness Checks

# Readiness Checks

A task that starts a database server never finishes, so a task that runs migrations cannot wait for it to complete. It has to wait for the server to become ready. This page shows how to attach a readiness check to a long-running task, and how to tune or extend it.

## Table of Contents

- [How does a readiness check work?](#how-does-a-readiness-check-work)
- [How do I wait for an HTTP endpoint?](#how-do-i-wait-for-an-http-endpoint)
- [How do I wait for a TCP port?](#how-do-i-wait-for-a-tcp-port)
- [How do I restart a service that crashes?](#how-do-i-restart-a-service-that-crashes)
- [What are the readiness parameters?](#what-are-the-readiness-parameters)
- [What do the checks themselves accept?](#what-do-the-checks-themselves-accept)
- [How do I write my own check?](#how-do-i-write-my-own-check)
- [Related](#related)

## How does a readiness check work?

Pass `readiness_check` a task (or a list). It runs concurrently with the main task. When it succeeds, zrb marks the main task ready and unblocks the tasks that depend on it. The main task's action keeps running in the background.

| Check | Polls | Typical use |
| --- | --- | --- |
| `HttpCheck` | A URL, until it answers `200 OK` | Web servers, REST APIs, Vite or Next.js dev servers, integration-test fixtures |
| `TcpCheck` | A host and port, until it accepts a connection | PostgreSQL (5432), MySQL (3306), Redis (6379), RabbitMQ, Kafka, binary services |

## How do I wait for an HTTP endpoint?

Attach an `HttpCheck` to the task that starts the server.

```python
from zrb import CmdTask, HttpCheck, cli

start_server = cli.add_task(
    CmdTask(
        name="start-server",
        cmd="python -m http.server 8000",  # long-running; the check decides when it is ready
        readiness_check=HttpCheck(
            name="check-server-status",
            url="http://localhost:8000",
        ),
    )
)

test_server = cli.add_task(
    CmdTask(
        name="test-server",
        cmd="curl http://localhost:8000",
        upstream=[start_server],  # waits for start_server to be READY
    )
)
```

## How do I wait for a TCP port?

Attach a `TcpCheck`.

```python
from zrb import CmdTask, TcpCheck, cli

start_db = cli.add_task(
    CmdTask(
        name="start-db",
        cmd="docker compose up -d postgres",
        readiness_check=TcpCheck(
            name="check-db-port",
            host="localhost",
            port=5432,
        ),
    )
)

# Runs only after the port accepts connections
run_migrations = cli.add_task(
    CmdTask(
        name="run-migrations",
        cmd="alembic upgrade head",
        upstream=[start_db],
    )
)
```

## How do I restart a service that crashes?

By default, once a check passes, zrb assumes the service stays up. Set `monitor_readiness` to keep checking in the background and restart the main task when it goes down.

```python
from zrb import CmdTask, HttpCheck, cli

reliable_server = cli.add_task(
    CmdTask(
        name="start-server",
        cmd="python -m http.server 8000",
        readiness_check=HttpCheck(name="check", url="http://localhost:8000"),
        monitor_readiness=True,         # keep running the check in the background
        readiness_check_period=5.0,     # check every 5 seconds
        readiness_failure_threshold=3,  # restart after 3 consecutive failures
    )
)
```

A restart moves the task back out of ready. Once the restarted action completes, zrb marks the task ready again, so a downstream task that the graph reaches after that point still runs.

## What are the readiness parameters?

Every task type accepts these, except `HttpCheck` and `TcpCheck`. Those two are readiness checks themselves, and they raise `TypeError` if given any of these (or `retries`, `retry_period`, `retry_if`).

| Parameter | Default | Meaning |
| --- | --- | --- |
| `readiness_check` | none | Task(s) that probe readiness |
| `readiness_check_delay` | `0.5` s (`ZRB_TASK_READINESS_DELAY`, in ms) | Seconds to wait after starting the action before the first check |
| `readiness_check_period` | `5` | Seconds between checks while monitoring |
| `readiness_failure_threshold` | `1` | While monitoring, consecutive failed checks before the action is restarted |
| `readiness_timeout` | `60` s (`ZRB_TASK_READINESS_TIMEOUT`, in ms) | Seconds the checks may take. Past it, the initial wait fails the task, and a re-check round counts as one failure toward the threshold |
| `monitor_readiness` | `False` | Keep checking after ready, and restart the action if the checks start failing |

`readiness_timeout` caps both waits. Left unset, it takes its value from `ZRB_TASK_READINESS_TIMEOUT`, so a check that never completes fails the task after 60 seconds instead of hanging the run. Set the parameter on one task, or the environment variable for every task:

```bash
ZRB_TASK_READINESS_TIMEOUT=120000 zrb start-server
```

An explicit `0` (or a negative value) removes the cap, and a check that never returns then waits forever. The environment settings are documented in [Environment variables](../configuration/env-vars.md).

## What do the checks themselves accept?

| `HttpCheck` parameter | Default | Meaning |
| --- | --- | --- |
| `url` | `http://localhost` | URL to poll. A string, a `Tpl`, or a callable |
| `http_method` | `GET` | HTTP method |
| `interval` | `5` s (`ZRB_HTTP_CHECK_INTERVAL`, in ms) | Seconds between polls. Must be positive |

| `TcpCheck` parameter | Default | Meaning |
| --- | --- | --- |
| `host` | `localhost` | Hostname |
| `port` | `80` | Port number |
| `interval` | `5` s (`ZRB_TCP_CHECK_INTERVAL`, in ms) | Seconds between polls. Must be positive |

- **A non-positive `interval` is a `ValueError`**, not a busy loop. Both checks sleep for the interval between attempts, so `0` or a negative value would return at once and hammer the endpoint. The error names the value and where it came from: the argument or the millisecond setting.
- **A TCP connect is bounded at one second**, so a blackholed host is retried instead of waiting on the operating system.

## How do I write my own check?

A check is an ordinary task that completes when the thing it watches is ready. `HttpCheck` and `TcpCheck` are `BaseTask` subclasses that poll in a loop inside `_exec_action` and return once they succeed. Write yours the same way (see [Custom tasks](custom-tasks.md)), then pass it as `readiness_check`:

```python
import asyncio
import os

from zrb import BaseTask, CmdTask, cli
from zrb.context.any_context import AnyContext


class FileExistsCheck(BaseTask):
    def __init__(self, name: str, path: str, **kwargs):
        super().__init__(name=name, **kwargs)
        self._path = path

    async def _exec_action(self, ctx: AnyContext):
        while not os.path.exists(self._path):
            await asyncio.sleep(1)


cli.add_task(
    CmdTask(
        name="start-worker",
        cmd="python worker.py",
        readiness_check=FileExistsCheck(name="check-pid", path="/tmp/worker.pid"),
    )
)
```

## Related

- [Defining tasks](defining-tasks.md) — the readiness parameters among the other task parameters
- [Dependencies and flow](dependencies-and-flow.md) — how a downstream waits on `upstream` and what marks a task done
- [Python and shell tasks](python-and-shell-tasks.md) — running a server that never exits
- [Custom tasks](custom-tasks.md) — subclassing `BaseTask` for your own check
- [Triggers and schedulers](triggers-and-schedulers.md) — a trigger with no check gets a no-op one; pass your own to wait for the listener
- [Environment variables](../configuration/env-vars.md) — `ZRB_TASK_READINESS_TIMEOUT`, `ZRB_TASK_READINESS_DELAY`, `ZRB_HTTP_CHECK_INTERVAL`, `ZRB_TCP_CHECK_INTERVAL`
- [Architecture: Task execution](../architecture/1-spine/task-execution.md) — how the executor tracks ready and done

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Readiness Checks
