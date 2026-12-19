"Tests for custom_command.py - Custom command class."

import pytest

from zrb.llm.orchestration.custom_command.custom_command import CustomCommand
from zrb.llm.orchestration.custom_command.resolver import get_custom_command_match


class TestCustomCommandInit:
    "Test CustomCommand initialization."

    def test_init_basic(self):
        "Test basic initialization."
        cmd = CustomCommand(
            command="test-command",
            prompt="Test prompt",
        )

        assert cmd.command == "test-command"
        assert "Test prompt" in cmd.get_prompt({})
        assert cmd.args == ["ARGUMENTS"]
        assert "test-command" in cmd.description

    def test_init_with_args(self):
        "Test initialization with args."
        cmd = CustomCommand(
            command="test-command",
            prompt="Test prompt",
            args=["arg1", "arg2"],
        )

        assert cmd.args == ["arg1", "arg2"]

    def test_init_with_description(self):
        "Test initialization with description."
        cmd = CustomCommand(
            command="test-command",
            prompt="Test prompt",
            description="Custom description",
        )

        assert cmd.description == "Custom description"


class TestCustomCommandProperties:
    "Test CustomCommand properties."

    def test_command_property(self):
        "Test command property returns correct value."
        cmd = CustomCommand(command="my-command", prompt="prompt")
        assert cmd.command == "my-command"

    def test_description_default(self):
        "Test description default value."
        cmd = CustomCommand(
            command="test-command",
            prompt="prompt",
            args=["arg1", "arg2"],
        )

        assert "test-command" in cmd.description
        assert "<arg1>" in cmd.description
        assert "<arg2>" in cmd.description

    def test_description_custom(self):
        "Test custom description."
        cmd = CustomCommand(
            command="test-command",
            prompt="prompt",
            description="My custom description",
        )

        assert cmd.description == "My custom description"

    def test_args_default(self):
        "Test args default value when none provided."
        cmd = CustomCommand(command="test", prompt="prompt")
        assert cmd.args == ["ARGUMENTS"]

    def test_args_provided(self):
        "Test args when provided."
        cmd = CustomCommand(
            command="test",
            prompt="prompt",
            args=["file", "output"],
        )
        assert cmd.args == ["file", "output"]


class TestCustomCommandGetPrompt:
    "Test CustomCommand get_prompt method."

    def test_get_prompt_no_placeholders(self):
        "Test get_prompt with no placeholders."
        cmd = CustomCommand(
            command="test",
            prompt="This is a simple prompt",
            args=["ARGUMENTS"],
        )

        result = cmd.get_prompt({"input": "hello world"})

        assert "This is a simple prompt" in result

    def test_get_prompt_with_typed_args(self):
        "Test get_prompt with typed arguments."
        cmd = CustomCommand(
            command="test",
            prompt="Process $file and $output",
            args=["file", "output"],
        )

        result = cmd.get_prompt({"file": "input.txt", "output": "out.txt"})

        assert "input.txt" in result
        assert "out.txt" in result

    def test_get_prompt_with_default_values(self):
        "Test get_prompt with default values ${name:-default}."
        cmd = CustomCommand(
            command="test",
            prompt="File: ${file:-default.txt}, Count: ${count:-10}",
            args=["file", "count"],
        )

        result = cmd.get_prompt({"file": "custom.txt"})
        assert "custom.txt" in result
        assert "10" in result

    def test_get_prompt_with_braced_variable(self):
        "Test get_prompt with ${name} substitution."
        cmd = CustomCommand(
            command="test",
            prompt="Path: ${path}",
            args=["path"],
        )

        result = cmd.get_prompt({"path": "/home/user"})
        assert "/home/user" in result

    def test_get_prompt_with_numbered_substitution(self):
        "Test positional argument substitution $1, $2, etc."
        cmd = CustomCommand(
            command="test",
            prompt="First: $1, Second: $2",
            args=["arg1", "arg2"],
        )

        result = cmd.get_prompt({"arg1": "value1", "arg2": "value2"})
        assert "value1" in result
        assert "value2" in result

    def test_get_prompt_missing_var_keeps_original(self):
        "Test that missing $var keeps the original placeholder."
        cmd = CustomCommand(
            command="test",
            prompt="File: $missing_var",
            args=["ARGUMENTS"],
        )

        result = cmd.get_prompt({"other": "value"})

        assert "$missing_var" in result

    def test_get_prompt_with_arg_arguments_mode(self):
        "Test prompt formatting when using ARGUMENTS as args."
        cmd = CustomCommand(
            command="test",
            prompt="Process the input",
            args=["ARGUMENTS"],
        )

        result = cmd.get_prompt({"ARGUMENTS": "hello world"})
        assert "hello world" in result

    def test_get_prompt_mixed_args(self):
        "Test with multiple argument types."
        cmd = CustomCommand(
            command="test",
            prompt="Process ${file:-input.txt} with $options",
            args=["file", "options"],
        )

        result = cmd.get_prompt({"options": "--verbose"})
        assert "input.txt" in result
        assert "--verbose" in result


class TestCustomCommandEdgeCases:
    "Test edge cases in CustomCommand."

    def test_empty_args_provides_arguments(self):
        "Test that empty args list returns ARGUMENTS."
        cmd = CustomCommand(
            command="test",
            prompt="prompt",
            args=[],
        )
        assert cmd.args == ["ARGUMENTS"]

    def test_description_with_no_args(self):
        "Test description when no args provided."
        cmd = CustomCommand(
            command="mycmd",
            prompt="prompt",
            args=[],
        )

        assert "mycmd" in cmd.description
        assert "<ARGUMENTS>" in cmd.description

    def test_get_prompt_empty_kwargs(self):
        "Test get_prompt with empty kwargs."
        cmd = CustomCommand(
            command="test",
            prompt="Simple prompt",
            args=["ARGUMENTS"],
        )

        result = cmd.get_prompt({})

        assert "Simple prompt" in result

    def test_get_prompt_special_characters_in_values(self):
        "Test get_prompt handles special characters."
        cmd = CustomCommand(
            command="test",
            prompt="File: $file",
            args=["file"],
        )

        result = cmd.get_prompt({"file": "/path/to/file with spaces.txt"})
        assert "/path/to/file with spaces.txt" in result

    def test_get_prompt_literal_dollar_not_placeholder(self):
        "Prompt with literal $ (regex, prices, shell vars) still appends args."
        cmd = CustomCommand(
            command="test",
            prompt="Match end of line: \\d+$",
            args=["ARGUMENTS"],
        )

        result = cmd.get_prompt({"ARGUMENTS": "hello"})

        assert "\\d+$" in result
        assert "ARGUMENTS: hello" in result


class TestCustomCommandArgOrder:
    "Test argument ordering in CustomCommand."

    def test_args_order_preserved(self):
        "Test that argument order is preserved."
        cmd = CustomCommand(
            command="test",
            prompt="$1 then $2 then $3",
            args=["first", "second", "third"],
        )

        result = cmd.get_prompt(
            {
                "first": "A",
                "second": "B",
                "third": "C",
            }
        )

        assert "A" in result
        assert "B" in result
        assert "C" in result

    def test_args_for_description_order(self):
        "Test args order in description."
        cmd = CustomCommand(
            command="test",
            prompt="prompt",
            args=["first", "second", "third"],
        )

        desc = cmd.description

        first_idx = desc.index("<first>")
        second_idx = desc.index("<second>")
        third_idx = desc.index("<third>")

        assert first_idx < second_idx < third_idx


class TestDefaultsThroughDispatch:
    "`${name:-default}` must apply when the user leaves the argument out."

    def test_default_applies_when_the_user_omits_the_argument(self):
        # Dispatch fills every declared argument, with "" for one not typed.
        cmd = CustomCommand(
            command="/deploy",
            prompt="deploy to ${env:-production} using ${target:-all}",
            args=["env", "target"],
        )

        match = get_custom_command_match("/deploy staging", [cmd])

        assert match is not None
        assert cmd.get_prompt(match[1]) == "deploy to staging using all"

    def test_default_applies_when_no_argument_is_typed(self):
        cmd = CustomCommand(
            command="/deploy",
            prompt="deploy to ${env:-production}",
            args=["env"],
        )

        match = get_custom_command_match("/deploy", [cmd])

        assert match is not None
        assert cmd.get_prompt(match[1]) == "deploy to production"


def _skill_command(prompt, *names):
    "A command as a skill makes one: arguments named for the index they stand in."
    return CustomCommand(command="/skill", prompt=prompt, args=list(names))


class TestIndexedPlaceholders:
    "`$ARGUMENTS[N]`, `${ARGUMENTS[N]}` and `$N` read the argument at index N."

    def test_bracket_form_reads_the_indexed_argument_not_all_arguments(self):
        cmd = _skill_command("first=$ARGUMENTS[0] second=$ARGUMENTS[1]", "arg0", "arg1")

        prompt = cmd.get_prompt({"arg0": "alpha", "arg1": "beta"})

        assert prompt == "first=alpha second=beta"

    def test_braced_bracket_form_is_expanded(self):
        cmd = _skill_command("go ${ARGUMENTS[0]} now", "arg0")

        assert cmd.get_prompt({"arg0": "alpha"}) == "go alpha now"

    def test_out_of_order_references_do_not_swap(self):
        # The skill names `$2` before `$1`, so it declares arg2 then arg1.
        cmd = _skill_command("$2 then $1", "arg2", "arg1")

        assert cmd.get_prompt({"arg2": "B", "arg1": "A"}) == "B then A"

    def test_zero_based_shorthand_is_the_argument_at_that_index(self):
        cmd = _skill_command("$0 and $1", "arg0", "arg1")

        assert cmd.get_prompt({"arg0": "A", "arg1": "B"}) == "A and B"

    def test_an_index_nobody_gave_is_blank(self):
        cmd = _skill_command("[$ARGUMENTS[1]]", "arg0")

        assert cmd.get_prompt({"arg0": "A"}) == "[]"

    def test_declared_positional_arguments_still_count_from_one(self):
        cmd = CustomCommand("/c", "$1 / $2", args=["file", "output"])

        assert cmd.get_prompt({"file": "in", "output": "out"}) == "in / out"


class TestExpansionIsASinglePass:
    "What a user typed is text; only the prompt's own placeholders expand."

    def test_a_value_holding_a_placeholder_is_not_expanded_again(self):
        cmd = CustomCommand("/c", "run $first then $second", args=["first", "second"])

        prompt = cmd.get_prompt({"first": "$second", "second": "two"})

        assert prompt == "run $second then two"

    def test_a_value_holding_a_default_form_is_not_expanded(self):
        cmd = CustomCommand("/c", "say $text", args=["text"])

        assert cmd.get_prompt({"text": "${x:-boom}"}) == "say ${x:-boom}"

    def test_an_unknown_braced_name_is_left_for_the_model(self):
        # `${HOME}` in a shell example is not one of this command's arguments.
        cmd = CustomCommand("/c", "echo ${HOME} $file", args=["file"])

        assert cmd.get_prompt({"file": "f.txt"}) == "echo ${HOME} f.txt"

    def test_a_declared_argument_the_user_left_out_is_blank(self):
        cmd = CustomCommand("/c", "a=${a} b=${b}", args=["a", "b"])

        assert cmd.get_prompt({"a": "x"}) == "a=x b="

    def test_an_empty_default_is_honoured(self):
        cmd = CustomCommand("/c", "[${a:-}]", args=["a"])

        assert cmd.get_prompt({"a": ""}) == "[]"
