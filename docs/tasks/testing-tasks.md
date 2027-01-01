🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Testing Tasks

# Testing Tasks

Tasks are plain Python, so you test them with `pytest`. This page shows how to test Python actions, shell commands, custom task types and a pipeline's wiring, and which style fits which case.

## Table of Contents

- [Where do the tests go?](#where-do-the-tests-go)
- [Which style do I use?](#which-style-do-i-use)
- [How do I test a Python task?](#how-do-i-test-a-python-task)
- [How do I test a `CmdTask`?](#how-do-i-test-a-cmdtask)
- [How do I build a more realistic context?](#how-do-i-build-a-more-realistic-context)
- [How do I test dependencies?](#how-do-i-test-dependencies)
- [How do I run the tests?](#how-do-i-run-the-tests)
- [Related](#related)

## Where do the tests go?

Keep task tests next to your project's other tests (for example `test_my_tasks.py`), with shared fixtures in a `conftest.py`. Import the module that defines your tasks, then exercise each task as below. The async tests on this page need [`pytest-asyncio`](https://pypi.org/project/pytest-asyncio/) (`pip install pytest-asyncio`) for the `@pytest.mark.asyncio` marker.

A fixture that gives each test a fresh group:

```python
import pytest
from zrb import Task, CmdTask, Group, cli

@pytest.fixture
def clean_cli():
    """Provide a fresh CLI group for each test."""
    return Group(name="test")
```

## Which style do I use?

| You want to check | Use | Cost |
| --- | --- | --- |
| The logic of a Python action | `exec_action(ctx)` with a `MagicMock` context | Fast, no session |
| The same, with typo protection | `MagicMock(spec=AnyContext)` | Fast; reading a missing attribute fails |
| A shell command's real output | `await task.async_run(kwargs=...)` | Runs the subprocess |
| Session and context wiring | A minimal hand-built context | More setup |
| The shape of a pipeline | Assert on `task.upstreams` | No run at all |

## How do I test a Python task?

Your action is a plain function, so import the task and run its action against a mock context. `@make_task` rebinds the decorated name to a task, and `exec_action` runs its action.

```python
# my_tasks.py
from zrb import make_task, cli

@make_task(name="add", group=cli)
def add_task(ctx):
    a = ctx.input.a
    b = ctx.input.b
    result = a + b
    ctx.print(f"Result: {result}")
    return result
```

```python
# test_my_tasks.py
import pytest
from unittest.mock import MagicMock
from my_tasks import add_task

@pytest.mark.asyncio
async def test_add_task():
    # Create a mock context
    ctx = MagicMock()
    ctx.input.a = 3
    ctx.input.b = 4
    
    result = await add_task.exec_action(ctx)
    
    assert result == 7
```

For more control, give the mock `spec=AnyContext`. Reading an attribute a real context does not have then fails, instead of silently returning another mock:

```python
import pytest
from unittest.mock import MagicMock
from zrb.context.any_context import AnyContext
from my_tasks import my_task  # your task

@pytest.mark.asyncio
async def test_complex_logic():
    ctx = MagicMock(spec=AnyContext)
    ctx.input.name = "test"
    ctx.input.count = 5
    ctx.env.MODE = "testing"
    
    result = await my_task.exec_action(ctx)
    assert result is not None
```

## How do I test a `CmdTask`?

Run a `CmdTask` for real with `async_run`; it returns a `CmdResult` whose `output` and `error` hold stdout and stderr. A non-zero exit raises `CmdTaskError`:

```python
import pytest
from zrb import CmdTask, StrInput, Tpl
from zrb.task.cmd_task import CmdTaskError


@pytest.mark.asyncio
async def test_cmd_task_output():
    task = CmdTask(
        name="greet",
        input=StrInput("name", default="world"),
        cmd=Tpl("echo 'Hello, {ctx.input.name}!'"),
    )
    result = await task.async_run(kwargs={"name": "Test"})
    assert result.output.strip() == "Hello, Test!"


@pytest.mark.asyncio
async def test_cmd_task_failure():
    task = CmdTask(name="fail", cmd="exit 3")
    with pytest.raises(CmdTaskError) as exc_info:
        await task.async_run()
    assert exc_info.value.return_code == 3
```

Avoid `exec_action` with a mocked context here: `CmdTask` builds the subprocess environment from `ctx.env`, so a mock hands the command an empty environment with no `PATH`.

## How do I build a more realistic context?

To exercise the session and context wiring, build a minimal context:

```python
import pytest
from unittest.mock import MagicMock, AsyncMock
from zrb.context.any_context import AnyContext
from zrb.dot_dict.dot_dict import DotDict
from zrb.session.session import Session

def create_test_context(inputs=None, envs=None):
    """Create a minimal test context."""
    session = MagicMock(spec=Session)
    session.get_task_status.return_value = MagicMock()
    
    ctx = MagicMock(spec=AnyContext)
    ctx.session = session
    ctx.attempt = 1
    
    # Inputs
    ctx.input = DotDict(inputs or {})
    
    # Environment
    ctx.env = DotDict(envs or {})
    
    # XCom
    from collections import deque
    xcom_dict = {}
    ctx.xcom = MagicMock()
    ctx.xcom.__getitem__.side_effect = lambda name: xcom_dict.setdefault(name, deque())
    
    # Print / log mocks
    ctx.print = MagicMock()
    ctx.log_info = MagicMock()
    ctx.log_error = MagicMock()
    ctx.log_debug = MagicMock()
    
    return ctx
```

`MagicMock(spec=AnyContext)` catches accidental reads of non-existent attributes on `ctx` while still allowing assignments. Stay on the real `AnyContext` surface (`input`, `env`, `xcom`, `session`, `attempt`, `print`, `log_*`; see `src/zrb/context/any_context.py`), so a test cannot pass by reading an attribute a real `Context` lacks.

```python
@pytest.mark.asyncio
async def test_with_realistic_context():
    from zrb import Task, Group
    
    group = Group(name="test")
    
    def my_action(ctx):
        name = ctx.input.name
        ctx.print(f"Hello, {name}!")
        return f"Processed: {name}"
    
    task = group.add_task(Task(name="greet", action=my_action))
    ctx = create_test_context(inputs={"name": "Alice"})
    
    result = await task.exec_action(ctx)
    assert result == "Processed: Alice"
    ctx.print.assert_called_once_with("Hello, Alice!")
```

## How do I test dependencies?

Create the tasks and assert on their upstream relationships:

```python
from zrb import CmdTask, Group

def test_task_dependencies():
    group = Group(name="test")
    
    task_a = group.add_task(CmdTask(name="a", cmd="echo A"))
    task_b = group.add_task(CmdTask(name="b", cmd="echo B", upstream=[task_a]))
    task_c = group.add_task(CmdTask(name="c", cmd="echo C", upstream=[task_a]))
    task_d = group.add_task(CmdTask(name="d", cmd="echo D", upstream=[task_b, task_c]))
    
    # Verify upstream relationships
    assert task_a in task_b.upstreams
    assert task_a in task_c.upstreams
    assert task_b in task_d.upstreams
    assert task_c in task_d.upstreams
```

## How do I run the tests?

```bash
pytest                       # everything
pytest -k my_tasks           # only matching tests
pytest -v                    # verbose
pytest --cov=my_project      # with coverage (needs pytest-cov)
```

Working on zrb itself? Its test runner (`./zrb-test.sh`) and gates are described in the [Maintainer Guide](../contributing/maintainer-guide.md).

## Related

- [Defining tasks](defining-tasks.md) — the task objects you are testing
- [Dependencies and flow](dependencies-and-flow.md) — `run`, `async_run` and `to_function()`, the calls a test makes
- [Python and shell tasks](python-and-shell-tasks.md) — what `Task` and `CmdTask` return
- [Custom tasks](custom-tasks.md) — a subclass is tested through `exec_action` the same way
- [Context and XCom](context-and-xcom.md) — the `ctx` surface a mock context must match
- [Maintainer Guide](../contributing/maintainer-guide.md) — testing zrb itself, not your tasks

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Testing Tasks
