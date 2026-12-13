"""Finding the custom command a typed line names, and running it.

`get_custom_command_match` splits the line with `shlex` and folds surplus words
into the last declared argument, so an unquoted sentence still arrives whole;
`run_custom_command` then answers the prompt it produces, or the reply `handle`
gave. The built-in slash commands are `presentation/ui/base/commands.py`'s.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from typing import TYPE_CHECKING, NamedTuple

from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
from zrb.util.signature import can_take_positional

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.base.ui import BaseUI


def resolve_custom_commands(
    raw_commands: list[
        AnyCustomCommand | Callable[[], AnyCustomCommand | list[AnyCustomCommand]]
    ],
) -> list[AnyCustomCommand]:
    """Resolve the custom command list, calling any callable factories."""
    resolved: list[AnyCustomCommand] = []
    for cmd in raw_commands:
        if callable(cmd):
            res = cmd()
            if isinstance(res, list):
                resolved.extend(res)
            else:
                resolved.append(res)
        else:
            resolved.append(cmd)
    return resolved


class CustomCommandOutcome(NamedTuple):
    """What a matched custom command produced: a prompt for the LLM, or a
    reply to show the user (``handle`` ran and no turn starts)."""

    prompt: str | None
    reply: str | None


def resolve_custom_command(
    message: str,
    custom_commands: list[AnyCustomCommand],
) -> str | None:
    """Resolve the prompt for the command named by *message*, if any."""
    match = get_custom_command_match(message, custom_commands)
    if match is None:
        return None
    custom_cmd, kwargs = match
    return custom_cmd.get_prompt(kwargs)


def run_custom_command(
    message: str,
    custom_commands: list[AnyCustomCommand],
    ui: "BaseUI | None",
) -> CustomCommandOutcome | None:
    """Run the command named by *message* and return its outcome."""
    match = get_custom_command_match(message, custom_commands)
    if match is None:
        return None
    custom_cmd, kwargs = match
    # getattr: a duck-typed command need not define `handle`.
    handle = getattr(custom_cmd, "handle", None)
    if handle is None:
        reply = None
    elif can_take_positional(handle, 2, if_unknown=True):
        reply = handle(kwargs, ui)
    else:
        reply = handle(kwargs)
    if reply is not None:
        return CustomCommandOutcome(prompt=None, reply=reply)
    return CustomCommandOutcome(prompt=custom_cmd.get_prompt(kwargs), reply=None)


def get_custom_command_match(
    message: str,
    custom_commands: list[AnyCustomCommand],
) -> tuple[AnyCustomCommand, dict[str, str]] | None:
    """The command *message* names and its parsed arguments, or ``None``."""
    if not message.startswith("/"):
        return None

    try:
        parts = shlex.split(message.strip())
    except ValueError:
        # Unbalanced quote (shlex's only failure mode here). Fall back to
        # whitespace splitting so `/my-command "oops` still dispatches to
        # `/my-command` instead of silently reaching the model as a plain
        # message, which reads to the user as the command being ignored.
        parts = message.strip().split()

    if not parts:
        return None

    cmd_name = parts[0]
    for custom_cmd in custom_commands:
        if cmd_name == custom_cmd.command:
            provided_args = parts[1:]
            # Fold residue arguments into the last one when more were provided
            # than the command declares.
            if len(provided_args) > len(custom_cmd.args):
                num_args = len(custom_cmd.args)
                if num_args > 0:
                    args_to_keep = provided_args[: num_args - 1]
                    residue = provided_args[num_args - 1 :]
                    provided_args = args_to_keep + [" ".join(residue)]

            args_dict = {
                custom_cmd.args[i]: (provided_args[i] if i < len(provided_args) else "")
                for i in range(len(custom_cmd.args))
            }
            return custom_cmd, args_dict
    return None
