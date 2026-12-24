"""A slash command whose text becomes a prompt for the model.

The declared arguments are substituted into the prompt — `${name:-default}`,
`${name}`, `$name`, `$N` and `$ARGUMENTS[N]` — in a single pass, and a prompt that names none gets the arguments appended,
since a skill may hold dollar signs that are not placeholders. A command that runs
a function instead is `action_command.py`'s.
"""

import re

from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand

# Most specific form first: `$ARGUMENTS[N]`, `${ARGUMENTS[N]}`, `${name:-default}`,
# `${name}`, then `$name` (a bare `$N` is a name made of digits).
_PLACEHOLDER = re.compile(
    r"\$ARGUMENTS\[(?P<index>\d+)\]"
    r"|\$\{ARGUMENTS\[(?P<braced_index>\d+)\]\}"
    r"|\$\{(?P<default_name>[a-zA-Z0-9_]+):-(?P<default>[^}]*)\}"
    r"|\$\{(?P<braced_name>[a-zA-Z0-9_]+)\}"
    r"|\$(?P<bare_name>[a-zA-Z0-9_]+)"
)
_INDEXED_ARG_NAME = re.compile(r"^arg(\d+)$")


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
        replacements, indexed = self._get_replacements(kwargs)
        declared = set(self.args)
        did_replace = False

        def expand(match: re.Match[str]) -> str:
            # One pass over the prompt: a value that itself holds `$name` is
            # text, never a placeholder to expand again.
            nonlocal did_replace
            index = match.group("index") or match.group("braced_index")
            if index is not None:
                did_replace = True
                return indexed.get(int(index), "")
            default_name = match.group("default_name")
            if default_name is not None:
                did_replace = True
                return replacements.get(default_name) or match.group("default")
            braced_name = match.group("braced_name")
            name = braced_name or match.group("bare_name")
            if name in replacements:
                did_replace = True
                return replacements[name]
            if braced_name in declared:
                did_replace = True
                return ""
            # Not an argument of this command (`${HOME}`, `$PATH`): left alone.
            return match.group(0)

        prompt = _PLACEHOLDER.sub(expand, self._prompt)

        if not did_replace:
            prompt += self._format_appended_arguments(kwargs)
        return prompt

    def _format_appended_arguments(self, kwargs: dict[str, str]) -> str:
        """The arguments appended when the prompt names none, so the LLM sees the
        user's input. The prompt is not searched for `$`: skills hold dollar
        signs (regex patterns, shell examples) that are not placeholders."""
        if len(self.args) == 1 and self.args[0] == "ARGUMENTS":
            args_info = kwargs.get("ARGUMENTS", "")
        else:
            args_info = ", ".join(f"{k}: {v}" for k, v in kwargs.items())
        return f"\nARGUMENTS: {args_info}" if args_info else ""

    def _get_replacements(
        self, kwargs: dict[str, str]
    ) -> tuple[dict[str, str], dict[int, str]]:
        """What `name`, `$N` and `$ARGUMENTS[N]` stand for.

        A skill names its arguments for the index its body uses (`$1` and
        `$ARGUMENTS[1]` both declare `arg1`), so such a name is the argument at
        that index, wherever it sits in the list. Any other declaration is
        positional: the first one is `$1` and `$ARGUMENTS[0]`.
        """
        replacements = dict(kwargs)
        replacements["ARGUMENTS"] = " ".join(v for v in kwargs.values() if v)
        indexed = {
            int(match.group(1)): kwargs.get(name, "")
            for name in self.args
            if (match := _INDEXED_ARG_NAME.match(name))
        }
        if indexed:
            for index, value in indexed.items():
                replacements[str(index)] = value
        else:
            indexed = {i: kwargs.get(name, "") for i, name in enumerate(self.args)}
            for index, value in indexed.items():
                replacements[str(index + 1)] = value
        return replacements, indexed
