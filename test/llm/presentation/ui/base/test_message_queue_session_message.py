"""Another session's message shares the user's queue, not the user's rights.

It queues like a typed message, so a running turn reads it at its next model
request and an idle session runs it as a turn. Like a background wake-up it
never cuts the voice and is not recalled with Up Arrow; it counts toward its own
limit, which only the user's words reset.
"""

import pytest

from zrb.llm.contracts.shared.input_source import (
    BACKGROUND_INPUT,
    KEYBOARD_INPUT,
    SESSION_INPUT,
    is_unattended_input,
    is_user_input,
)
from zrb.llm.presentation.ui.base.message_queue import (
    MessageQueue,
    submit_user_message_via_queue,
)


async def _stub_stream_ai_response(llm_task, text, attachments):
    pass


def _submit(queue, message, source, attachment_sources=()):
    submit_user_message_via_queue(
        append_to_output=lambda *values, **_k: None,
        stream_ai_response=_stub_stream_ai_response,
        queue=queue,
        attachment_sources=list(attachment_sources),
        echo_targets=[],
        llm_task=object(),
        user_message=message,
        marker="💬",
        source=source,
    )


@pytest.fixture
def hushed(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "zrb.llm.presentation.speech.feature.interrupt_speech", lambda: calls.append(1)
    )
    return calls


def test_a_session_message_is_neither_the_user_nor_recalled():
    assert not is_user_input(SESSION_INPUT)
    assert is_unattended_input(SESSION_INPUT)
    assert is_unattended_input(BACKGROUND_INPUT)
    assert not is_unattended_input(KEYBOARD_INPUT)
    assert not is_unattended_input(None)


def test_a_session_message_queues_counts_and_leaves_the_voice_alone(hushed):
    queue = MessageQueue()

    _submit(queue, "[message from another zrb session]\nhi", SESSION_INPUT)

    entry = queue.peek_latest()
    assert entry is not None and entry.source is not None
    assert entry.source.channel == "another session"
    assert queue.unattended_session_messages == 1
    assert queue.unattended_wakes == 0
    assert hushed == []


def test_only_the_user_resets_the_count(hushed):
    queue = MessageQueue()
    _submit(queue, "one", SESSION_INPUT)
    _submit(queue, "[Background process x finished]", BACKGROUND_INPUT)

    assert queue.unattended_session_messages == 1

    _submit(queue, "my own words", KEYBOARD_INPUT)

    assert queue.unattended_session_messages == 0
    assert queue.unattended_wakes == 0


def test_a_session_message_does_not_reset_the_wake_up_count(hushed):
    queue = MessageQueue()
    _submit(queue, "[Background process x finished]", BACKGROUND_INPUT)

    _submit(queue, "from a peer", SESSION_INPUT)

    assert queue.unattended_wakes == 1


class _StagedAttachments:
    """A UI holding files the user staged with `/attach`."""

    input = property(lambda self: self)

    def __init__(self):
        self.pending = ["report.pdf"]

    def take_pending_attachments(self):
        taken, self.pending = self.pending, []
        return taken


@pytest.mark.parametrize("source", [SESSION_INPUT, BACKGROUND_INPUT])
def test_an_unattended_message_leaves_the_user_s_staged_files(hushed, source):
    queue = MessageQueue()
    ui = _StagedAttachments()

    _submit(queue, "not from the user", source, attachment_sources=[ui])

    assert queue.peek_latest().attachments == []
    assert ui.pending == ["report.pdf"]

    _submit(queue, "my own message", KEYBOARD_INPUT, attachment_sources=[ui])

    assert queue.peek_latest().attachments == ["report.pdf"]


@pytest.mark.asyncio
async def test_a_turn_a_peer_starts_renews_the_idle_compaction_timer(
    hushed, monkeypatch
):
    """Like a typed turn, it leaves a fresh quiet spell behind it: the next
    idle compaction counts from its end, not from the turn before."""
    from zrb.config.config import CFG

    monkeypatch.setattr(CFG, "LLM_IDLE_COMPACTION_DELAY_MINUTES", 15, raising=False)
    queue = MessageQueue()
    queue.last_turn_finished_at = 1.0
    queue.idle_compaction_offered_for = 1.0  # this quiet spell was offered

    _submit(queue, "[message from another zrb session]\nhi", SESSION_INPUT)
    entry = await queue.get_ready_or_idle(lambda: pytest.fail("no idle job"))
    await entry.run()

    assert queue.last_turn_finished_at > 1.0
    assert queue.last_turn_finished_at != queue.idle_compaction_offered_for
