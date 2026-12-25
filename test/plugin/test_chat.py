"""`on_chat` defers work to the chat task's load, and does it at once if loaded.

The built-in chat task is a `LazyTask` stand-in so no command pays for
pydantic-ai (ADR-0031). A plugin that customizes the chat must not undo that,
so `on_chat` hands `on_resolve` the work. The module-level stand-in is swapped
for a fresh one here: the real one is process-wide, and resolving it would load
the whole chat task for a test about ordering.
"""

import sys
import types

import pytest

import zrb.builtin.llm.deferred as deferred
from zrb.plugin.chat import on_chat
from zrb.task.lazy_task import LazyTask
from zrb.task.task import Task

FAKE_MODULE = "fake_plugin_chat_module"


@pytest.fixture
def stand_in(monkeypatch):
    """A stand-in whose real task is a plain `Task`, installed as the chat's."""
    module = types.ModuleType(FAKE_MODULE)
    module.chat = Task(name="chat", action=lambda ctx: None)
    monkeypatch.setitem(sys.modules, FAKE_MODULE, module)
    lazy = LazyTask(
        name="chat", description="chat", module=FAKE_MODULE, attribute="chat"
    )
    monkeypatch.setattr(deferred, "llm_chat", lazy)
    return lazy


def test_the_callback_waits_for_the_task_to_load(stand_in):
    calls = []

    on_chat(calls.append)

    assert calls == []


def test_the_callback_runs_once_on_the_real_task_when_it_resolves(stand_in):
    calls = []
    on_chat(calls.append)

    task = stand_in.resolve()
    stand_in.resolve()

    assert calls == [task]
    assert task.name == "chat"


def test_callbacks_run_in_registration_order(stand_in):
    order = []
    on_chat(lambda task: order.append("first"))
    on_chat(lambda task: order.append("second"))

    stand_in.resolve()

    assert order == ["first", "second"]


def test_the_callback_runs_immediately_when_the_task_is_already_loaded(stand_in):
    task = stand_in.resolve()
    calls = []

    on_chat(calls.append)

    assert calls == [task]


def test_the_callback_can_configure_the_task(stand_in):
    on_chat(lambda task: task.append_upstream(Task(name="warm", action=lambda c: 1)))

    task = stand_in.resolve()

    assert [upstream.name for upstream in task.upstreams] == ["warm"]
