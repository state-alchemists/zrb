"""Running a chat UI's external triggers.

A trigger is a callable returning an async iterable; each yielded item (see
`zrb.llm.presentation.ui.trigger`) becomes a user turn on the owning UI.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import AsyncIterable, Callable, Iterable
from typing import TYPE_CHECKING, Any, cast

from zrb.config.config import CFG
from zrb.llm.contracts.shared.input_source import KEYBOARD_INPUT, InputProvenance
from zrb.llm.presentation.ui.trigger import TriggerInput, TriggerMessage, TriggerReply
from zrb.util.cli.style import stylize_error
from zrb.util.exception import exception_summary

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from zrb.llm.contracts.types import UserContent
    from zrb.llm.presentation.ui.base.ui import BaseUI


class BaseUITriggers:
    """Drives the owner UI's trigger loops."""

    def __init__(self, owner: "BaseUI"):
        self._owner = owner

    async def trigger_loop(
        self, trigger_factory: Callable[[], AsyncIterable[Any]]
    ) -> None:
        """Submit a user turn for every item *trigger_factory* yields."""
        owner = self._owner
        async_iter: Any = None
        try:
            iterator = trigger_factory()
            if inspect.isawaitable(iterator):
                iterator = await iterator
            if not hasattr(iterator, "__aiter__"):
                owner.append_to_output(
                    stylize_error(
                        "\n[Trigger Error: Trigger factory returned non-async "
                        f"iterator: {type(iterator)}]\n"
                    )
                )
                return
            async_iter = iterator.__aiter__()
            while True:
                try:
                    item = await async_iter.__anext__()
                except StopAsyncIteration:
                    break
                try:
                    self._deliver(item)
                except Exception as deliver_error:
                    # Triggers are long-lived; one bad item must not stop them.
                    owner.append_to_output(
                        stylize_error(
                            f"\n[Trigger Error: {exception_summary(deliver_error)}]\n"
                        )
                    )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            owner.append_to_output(
                stylize_error(f"\n[Trigger Error: {exception_summary(e)}]\n")
            )
        finally:
            aclose: Any = getattr(async_iter, "aclose", None)
            if callable(aclose):
                try:
                    result = aclose()
                    if inspect.isawaitable(result):
                        await result
                except Exception as close_error:
                    logger.debug(f"Trigger iterator close failed: {close_error}")

    def _deliver(self, item: Any) -> None:
        if isinstance(item, TriggerReply):
            self._reply(item)
            return
        owner = self._owner
        text, attachments, source = self._split(item)
        if not text and not attachments:
            return
        if not attachments and owner.commands.is_remote_command_scheduled(text):
            return
        # Drained by `submit_user_message` with no await between; unstaged if
        # it raises, so they don't leak into the next turn.
        owner.pending_attachments.extend(attachments)
        try:
            self._submit_turn(text, source)
        except BaseException:
            _unstage(owner.pending_attachments, attachments)
            raise

    def _reply(self, reply: TriggerReply) -> None:
        owner = self._owner
        if owner.is_waiting_for_answer and self._is_said_to_pending(reply):
            if owner.is_waiting_for_choice:
                answer = reply.text
            else:
                answer = reply.approval or reply.text
            # An empty answer approves a tool call, so it is never sent.
            if answer.strip():
                owner.submit_answer(answer)
            return
        if not reply.text.strip():
            return
        if reply.send_now:
            # A trigger that speaks for the user has no key to press behind it:
            # its words are submitted and handed to the running turn at the
            # earliest safe model request. They never interrupt that turn —
            # stopping it is the user's call (Esc, Ctrl+G, a stop word).
            #
            # `move_shell` is passed only when the setting asks for it, so a UI
            # that overrides `submit_message_now` with the older signature keeps
            # receiving spoken messages; only the opt-in needs the new keyword.
            if CFG.LLM_VOICE_MOVES_SHELL_ENABLED:
                owner.submit_message_now(
                    reply.text,
                    reply.source or KEYBOARD_INPUT,
                    may_interrupt=False,
                    move_shell=True,
                )
            else:
                owner.submit_message_now(
                    reply.text, reply.source or KEYBOARD_INPUT, may_interrupt=False
                )
            return
        if owner.commands.is_remote_command_scheduled(reply.text):
            return
        self._submit_turn(reply.text, reply.source)

    def _submit_turn(self, text: str, source: InputProvenance | None) -> None:
        """Submit *text* as a user turn. A source-less item takes the UI's own
        default provenance, so a UI that overrides `submit_user_message` without
        a `source` parameter still receives plain strings."""
        owner = self._owner
        if source is None:
            owner.submit_user_message(owner.llm_task, text)
        else:
            owner.submit_user_message(owner.llm_task, text, source)

    def _is_said_to_pending(self, reply: TriggerReply) -> bool:
        if reply.started_at is None:
            return True
        since = self._owner.input.pending_answer_since
        # A UI that cannot say when its prompt appeared gets no timed answers.
        return since is not None and since <= reply.started_at

    def _split(
        self, item: Any
    ) -> "tuple[str, list[UserContent], InputProvenance | None]":
        """Split a yielded item into text, attachments and provenance."""
        if isinstance(item, TriggerInput):
            return (
                str(item.text or ""),
                _validate_attachments(item.attachments),
                item.source,
            )
        if isinstance(item, TriggerMessage):
            return (
                str(item.text or ""),
                _validate_attachments(item.attachments),
                None,
            )
        if not isinstance(item, tuple):
            return str(item or ""), [], None
        if len(item) != 2:
            raise ValueError(
                "a trigger tuple must be (text, attachments); "
                f"got {len(item)} element(s): {item!r}"
            )
        text, attachments = item
        return str(text or ""), _validate_attachments(attachments), None


def _validate_attachments(attachments: object) -> list[UserContent]:
    """Validate and materialize a trigger item's attachments."""
    if attachments is None:
        attachments = ()
    if isinstance(attachments, (str, bytes)) or not isinstance(attachments, Iterable):
        raise ValueError(
            "a trigger item's attachments must be a sequence, not "
            f"{type(attachments).__name__}: {attachments!r}. Wrap a single "
            "attachment in a list."
        )
    return list(cast("Iterable[UserContent]", attachments))


def _unstage(staged: "list[UserContent]", items: "list[UserContent]") -> None:
    """Remove exactly *items* from *staged*, by identity, last occurrence first.

    The list is shared with `/attach` and other triggers, so no tail slice.
    """
    for item in reversed(items):
        for index in range(len(staged) - 1, -1, -1):
            if staged[index] is item:
                del staged[index]
                break
