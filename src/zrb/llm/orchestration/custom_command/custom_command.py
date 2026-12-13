"""A slash command whose text becomes a prompt for the model.

The declared arguments are substituted into the prompt — `${name:-default}`,
`${name}` and `$name` — and a prompt that names none gets the arguments appended,
since a skill may hold dollar signs that are not placeholders. A command that runs
a function instead is `action_command.py`'s.
"""

import re

from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand


class CustomCommand(AnyCustomCommand):

    def __init__(
        self,
        command: str,
        prompt: str,
        args: list[str] | None = None,
        description: str | None = None,
    ):
        self._command = command
        self._prompt = prompt
        self._args = args if args is not None else []
        self._description = description

    @property
    def command(self) -> str:
        return self._command

    @property
    def description(self) -> str:
        if self._description:
            return self._description
        return f"{self.command} " + " ".join([f"<{a}>" for a in self.args])

    @property
    def args(self) -> list[str]:
        if len(self._args) == 0:
            return ["ARGUMENTS"]
        return self._args

    def get_prompt(self, kwargs: dict[str, str]) -> str:
        prompt = self._prompt
        replacements = dict(kwargs)
        for i, arg_name in enumerate(self.args):
            replacements[str(i + 1)] = kwargs.get(arg_name, "")
        replacements["ARGUMENTS"] = " ".join(kwargs.values())

        # Most specific form first: ${name:-default}, then ${name}, then $name.
        # Dispatch gives a declared argument the user left out as "", so empty
        # counts as unset here, as it does for the shell's `:-`.
        prompt = re.sub(
            r"\${([a-zA-Z0-9_]+):-([^}]+)}",
            lambda m: replacements.get(m.group(1)) or m.group(2),
            prompt,
        )
        prompt = re.sub(
            r"\${([a-zA-Z0-9_]+)}", lambda m: replacements.get(m.group(1), ""), prompt
        )
        prompt = re.sub(
            r"\$([a-zA-Z0-9_]+)",
            lambda m: replacements.get(m.group(1), m.group(0)),
            prompt,
        )

        # If no replacement occurred, append the arguments so the LLM
        # sees the user's input. Don't check for "$" in the content —
        # skills may contain dollar signs (regex patterns, shell examples,
        # etc.) without having actual placeholder variables.
        if prompt == self._prompt:
            args_info = (
                kwargs.get("ARGUMENTS", "")
                if len(self.args) == 1 and self.args[0] == "ARGUMENTS"
                else ", ".join([f"{k}: {v}" for k, v in kwargs.items()])
            )
            if args_info:
                prompt += f"\nARGUMENTS: {args_info}"
        return prompt
