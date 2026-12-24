"""Commands a trigger's line may run.

A line from a trigger — a phone's text box, a script — is a turn, and `/clear`
typed there used to go to the model as words. A short allowlist is routed to the
command dispatcher instead; every other command stays a message, because a
remote source may not run a shell command or loosen an approval.
"""

import asyncio
from unittest.mock import MagicMock

import pytest

from zrb.context.context import Context
from zrb.context.shared_context import SharedContext
from zrb.llm.orchestration.custom_command.action_command import ActionCommand
from zrb.llm.presentation.ui.base.ui import BaseUI
from zrb.llm.presentation.ui.trigger import TriggerInput, TriggerReply


class _UI(BaseUI):
    def append_to_output(self, *values, sep=" ", end="\n", kind="text", **kwargs):
        pass

    async def ask_user(self, prompt: str) -> str:
        return "yes"

    async def run_interactive_command(self, cmd, shell=False):
        return 0

    async def run_async(self) -> str:
        return self.last_output


@pytest.fixture
def remote_ui(monkeypatch):
    """A UI that records which commands were scheduled and which turns sent."""
    ui = _UI(
        ctx=Context(SharedContext(), "test", 0, ""),
        llm_task=MagicMock(),
        history_manager=MagicMock(),
    )
    ui.scheduled = []
    ui.sent = []
    monkeypatch.setattr(
        ui.commands,
        "schedule_command",
        lambda text, guarded=True: ui.scheduled.append((text, guarded)),
    )
    monkeypatch.setattr(
        ui, "submit_user_message", lambda task, text, *a: ui.sent.append(text)
    )
    return ui


def _yielding(*items):
    async def factory():
        for item in items:
            yield item

    return factory


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["/clear", "/new", " /CLEAR "])
async def test_a_trigger_line_naming_clear_runs_as_a_command(remote_ui, text):
    await remote_ui.trigger_loop(_yielding(TriggerInput(text=text)))
    assert remote_ui.scheduled == [(text, True)]
    assert remote_ui.sent == []


@pytest.mark.asyncio
async def test_plan_runs_as_a_command_that_may_run_mid_turn(remote_ui):
    await remote_ui.trigger_loop(_yielding(TriggerInput(text="/plan")))
    assert remote_ui.scheduled == [("/plan", False)]
    assert remote_ui.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "/yolo",
        "/yolo Write",
        "/sandbox off",
        "/judge off",
        "/exec rm -rf x",
        "!ls",
        "/load other",
        "/exit",
        "/attach /etc/passwd",
        "/clear everything",
    ],
)
async def test_every_other_command_stays_a_plain_message(remote_ui, text):
    """The allowlist is the whole of what a remote line may do."""
    await remote_ui.trigger_loop(_yielding(TriggerInput(text=text)))
    assert remote_ui.scheduled == []
    assert remote_ui.sent == [text]


@pytest.mark.asyncio
async def test_a_command_line_with_an_attachment_is_a_message(remote_ui):
    """A turn carrying a file is a turn: the attachment has nowhere to go."""
    await remote_ui.trigger_loop(
        _yielding(TriggerInput(text="/clear", attachments=[b"data"]))
    )
    assert remote_ui.scheduled == []


@pytest.mark.asyncio
async def test_a_reply_naming_clear_runs_as_a_command(remote_ui):
    await remote_ui.trigger_loop(_yielding(TriggerReply(text="/clear")))
    assert remote_ui.scheduled == [("/clear", True)]
    assert remote_ui.sent == []


@pytest.mark.asyncio
async def test_a_custom_command_that_says_so_runs_from_a_trigger(remote_ui):
    """On-demand dictation from the page that holds the microphone: `/voice`
    starts the recording that page feeds, with or without its arguments,
    instead of reaching the model as a word."""
    remote_ui.custom_commands = [
        ActionCommand(
            "/voice",
            lambda kwargs, ui: "",
            args=["action", "tap"],
            can_run_from_remote=True,
        ),
        ActionCommand("/handsfree", lambda kwargs, ui: ""),
    ]
    await remote_ui.trigger_loop(
        _yielding(
            TriggerInput(text="/voice"),
            TriggerInput(text="/voice stop 7"),
            TriggerInput(text="/handsfree"),
        )
    )
    assert [text for text, _ in remote_ui.scheduled] == ["/voice", "/voice stop 7"]
    assert remote_ui.sent == ["/handsfree"]


@pytest.mark.asyncio
async def test_a_tap_release_is_not_refused_while_its_press_dispatches():
    """A page sends `/voice stop 7` right behind `/voice start 7`. A command
    that runs while thinking is not guarded, so the stop is scheduled while the
    start is still dispatching instead of meeting "a command is already
    running"."""
    ui = _UI(
        ctx=Context(SharedContext(), "test", 0, ""),
        llm_task=MagicMock(),
        history_manager=MagicMock(),
    )
    ui.custom_commands = [
        ActionCommand(
            "/voice",
            lambda kwargs, ui: "",
            args=["action", "tap"],
            can_run_while_thinking=True,
            can_run_from_remote=True,
        )
    ]
    dispatched = []
    release = asyncio.Event()

    async def dispatch_command(text, *, guarded=True):
        dispatched.append((text, guarded))
        await release.wait()

    ui.dispatch_command = dispatch_command

    assert ui.commands.is_remote_command_scheduled("/voice start 7")
    assert ui.commands.is_remote_command_scheduled("/voice stop 7")
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(*ui.background_tasks)

    assert dispatched == [("/voice start 7", False), ("/voice stop 7", False)]
