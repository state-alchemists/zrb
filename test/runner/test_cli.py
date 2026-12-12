import os
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from zrb import Group, IntInput, PasswordInput, StrInput, Task
from zrb.attr.tpl import Tpl
from zrb.config.config import CFG
from zrb.runner.cli import Cli


def test_show_info_for_existing_group():
    cli = Cli()
    math_group = cli.add_group(Group(name="math"))
    math_group.add_group(Group(name="geometry"))
    math_group.add_task(
        Task(name="add", action=Tpl("{int(ctx.args[0]) + int(ctx.args[1])}"))
    )
    error = None
    try:
        cli.run(str_args=["math"])
    except Exception as e:
        error = e
    assert error is None


def test_show_info_for_inexisting_group():
    cli = Cli()
    math_group = cli.add_group(Group(name="math"))
    math_group.add_group(Group(name="geometry"))
    math_group.add_task(
        Task(name="add", action=Tpl("{int(ctx.args[0]) + int(ctx.args[1])}"))
    )
    error = None
    try:
        cli.run(str_args=["computer"])
    except Exception as e:
        error = e
    assert error is not None


def test_show_help_for_existing_task():
    cli = Cli()
    cli.add_task(
        Task(
            name="hello",
            input=StrInput("name", default="world"),
            action="Hello {input.name}",
        )
    )
    error = None
    try:
        cli.run(str_args=["hello", "-h"])
    except Exception as e:
        error = e
    assert error is None


def test_run_existing_task():
    cli = Cli()
    cli.add_task(Task(name="hello", action="Hello World"))
    error = None
    try:
        cli.run(str_args=["hello"])
    except Exception as e:
        error = e
    assert error is None


def test_show_help_for_inexisting_task():
    cli = Cli()
    cli.add_task(Task(name="hello", action="Hello world"))
    error = None
    try:
        cli.run(str_args=["good-bye", "-h"])
    except Exception as e:
        error = e
    assert error is not None


def test_run_inexisting_task():
    cli = Cli()
    cli.add_task(Task(name="hello", action="Hello world"))
    error = None
    try:
        cli.run(str_args=["good-bye"])
    except Exception as e:
        error = e
    assert error is not None


def test_run_simple_task():
    cli = Cli()
    cli.add_task(Task(name="hello", action="Hello world"))
    result = cli.run(str_args=["hello"])
    assert result == "Hello world"


def test_run_simple_task_with_keyword_arguments_as_inputs():
    cli = Cli()
    cli.add_task(
        Task(
            name="add",
            input=[
                IntInput(name="a"),
                IntInput(name="b"),
            ],
            action=Tpl("{ctx.input.a + ctx.input.b}"),
        )
    )
    result = cli.run(str_args=["add", "--a", "4", "--b", "5"])
    assert result == "9"


def test_run_simple_task_with_arguments_as_inputs():
    cli = Cli()
    cli.add_task(
        Task(
            name="add",
            input=[
                IntInput(name="a"),
                IntInput(name="b"),
            ],
            action=Tpl("{ctx.input.a + ctx.input.b}"),
        )
    )
    result = cli.run(str_args=["add", "4", "5"])
    assert result == "9"


def test_run_simple_task_with_arguments():
    cli = Cli()
    cli.add_task(Task(name="add", action=Tpl("{int(ctx.args[0]) + int(ctx.args[1])}")))
    result = cli.run(str_args=["add", "4", "5"])
    assert result == "9"


def test_show_help_for_task_with_description():
    cli = Cli()
    cli.add_task(
        Task(
            name="detailed-task",
            description="This is a very detailed task.\\nIt does amazing things.",
            action="echo 'detail'",
        )
    )
    cli.run(str_args=["detailed-task", "-h"])


def test_cli_description_property():
    """Cli.description returns a string."""
    cli = Cli()
    desc = cli.description
    assert isinstance(desc, str)


def test_cli_banner_property():
    """Cli.banner returns a string."""
    cli = Cli()
    banner = cli.banner
    assert isinstance(banner, str)


def test_show_group_with_banner_and_description():
    """Running a group shows its banner and description."""
    cli = Cli()
    sub = Group(name="mygroup", description="Group description here")
    # Add a task so the group is non-empty
    sub.add_task(Task(name="t1", action="x"))
    cli.add_group(sub)
    # Patch Group.banner to return non-empty value
    with patch.object(
        type(sub), "banner", new_callable=lambda: property(lambda self: "My Banner")
    ):
        cli.run(str_args=["mygroup"])


def test_show_group_with_subgroups():
    """Running a group with subgroups displays them."""
    cli = Cli()
    outer = Group(name="outer", description="Outer group")
    inner = Group(name="inner", description="Inner subgroup")
    inner.add_task(Task(name="t1", action="x"))
    outer.add_group(inner)
    cli.add_group(outer)
    cli.run(str_args=["outer"])


def test_show_task_info_with_inputs():
    """Running a task with -h shows its inputs section."""
    cli = Cli()
    cli.add_task(
        Task(
            name="my-task",
            description="A task with inputs",
            input=StrInput("name", description="The name"),
            action="Hello {input.name}",
        )
    )
    cli.run(str_args=["my-task", "-h"])


def test_run_with_str_args_none_defaults_to_empty():
    """run(str_args=None) walks to the empty-args branch and shows root info."""
    cli = Cli()
    cli.run(str_args=None)


def test_run_keyword_with_equals_sign():
    """`--key=value` is split on `=` rather than treated as a flag."""
    cli = Cli()
    cli.add_task(
        Task(
            name="add",
            input=[IntInput(name="a"), IntInput(name="b")],
            action=Tpl("{ctx.input.a + ctx.input.b}"),
        )
    )
    result = cli.run(str_args=["add", "--a=4", "--b=5"])
    assert result == "9"


def test_run_kwarg_without_value_becomes_true_flag():
    """`--flag` with no following value is recorded as 'true'."""
    cli = Cli()

    received = {}

    def _capture(ctx):
        received["enabled"] = ctx.input.enabled
        return "ok"

    cli.add_task(
        Task(
            name="toggle",
            input=StrInput("enabled", default=""),
            action=_capture,
        )
    )
    cli.run(str_args=["toggle", "--enabled"])
    assert received["enabled"] == "true"


def test_get_run_command_param_quotes_strings_with_spaces():
    """A value with a space stays one argument, and a plain value stays bare."""
    cli = Cli()
    assert cli.get_run_command_param("flag", "true") == "--flag true"
    # An empty value must still be given, so the default is not used instead.
    assert cli.get_run_command_param("msg", "") in ('--msg ""', "--msg ''")
    spaced = cli.get_run_command_param("msg", "hello world")
    assert spaced in ('--msg "hello world"', "--msg 'hello world'")


def test_get_run_command_param_keeps_a_shell_metacharacter_inert():
    """The hint is printed to be copy-pasted, so a shell must read `$(...)`, a
    backtick, a `;` and a glob as the value itself, not as something to run."""
    if os.name == "nt":
        pytest.skip("POSIX quoting is what this pins")
    cli = Cli()
    for value in ["$(echo pwned)", "`echo pwned`", "a;echo pwned", "*"]:
        param = cli.get_run_command_param("k", value)
        done = subprocess.run(
            ["sh", "-c", f"printf '%s\\n' {param}"],
            capture_output=True,
            text=True,
        )
        # Two words and nothing else: the flag, then the value unchanged.
        assert done.stdout.splitlines() == ["--k", value]


def test_run_command_omits_secret_input(capsys):
    cli = Cli()
    cli.add_task(
        Task(
            name="login",
            input=[
                StrInput("username"),
                PasswordInput("password"),
            ],
            action="ok",
        )
    )

    cli.run(
        str_args=[
            "login",
            "--username",
            "alice",
            "--password",
            "super-secret",
        ]
    )

    err = capsys.readouterr().err
    assert "--username alice" in err
    assert "--password" not in err
    assert "super-secret" not in err


def test_run_command_omits_an_empty_value_whose_default_is_empty(capsys):
    cli = Cli()
    cli.add_task(
        Task(
            name="greet",
            input=[
                StrInput("name", default="world"),
                StrInput("title", default="", allow_empty=True),
                StrInput("suffix", default="!", allow_empty=True),
            ],
            action="ok",
        )
    )

    cli.run(str_args=["greet", "--name", "world", "--title", "", "--suffix", ""])

    err = capsys.readouterr().err
    assert "--name world" in err
    assert "--title" not in err
    # An empty value that overrides a non-empty default must survive a rerun,
    # quoted however this platform's shell needs it.
    assert cli.get_run_command_param("suffix", "") in err


def test_run_command_resolves_a_default_against_a_sibling_input(capsys):
    """The hint must not resolve an input default against an empty context.

    A task that succeeded with an explicitly empty input still has to print a
    rerun hint; a default reading `ctx.input.a` must see the value the run
    used, not a fresh context with no inputs.
    """
    cli = Cli()
    cli.add_task(
        Task(
            name="demo",
            input=[
                StrInput("a", default="alpha"),
                StrInput("b", default=Tpl("{ctx.input.a}-suffix")),
            ],
            action="ok",
        )
    )

    assert cli.run(str_args=["demo", "--a", "alpha", "--b="]) == "ok"

    err = capsys.readouterr().err
    assert "--a alpha" in err
    assert cli.get_run_command_param("b", "") in err


def test_run_command_keeps_an_explicit_empty_value_when_its_default_raises(capsys):
    """The hint is cosmetic; a default the run skipped must not fail it."""
    cli = Cli()
    cli.add_task(
        Task(
            name="demo",
            input=[
                StrInput("a", default="alpha"),
                StrInput("b", default=Tpl("{ctx.input.missing}-suffix")),
            ],
            action="ok",
        )
    )

    assert cli.run(str_args=["demo", "--a", "alpha", "--b="]) == "ok"

    err = capsys.readouterr().err
    assert cli.get_run_command_param("b", "") in err


def test_an_interrupted_run_reaches_the_shell_as_keyboard_interrupt():
    """`Task.run()` absorbs Ctrl+C for library callers; the CLI must not."""
    import asyncio

    import pytest

    def interrupted(ctx):
        raise asyncio.CancelledError()

    cli = Cli()
    cli.add_task(Task(name="stop", action=interrupted, retries=0))

    with pytest.raises(KeyboardInterrupt):
        cli.run(str_args=["stop"])


def test_a_skipped_task_is_not_an_interrupted_run():
    cli = Cli()
    cli.add_task(Task(name="skip", action="x", execute_condition=False))
    assert cli.run(str_args=["skip"]) is None


def test_conversation_name_printed_at_end(capsys):
    """A task that stores a conversation name has it echoed to stderr."""
    cli = Cli()

    def _set_name(ctx):
        ctx.xcom["__conversation_name__"] = "my-convo"
        return "ok"

    cli.add_task(Task(name="chatty", action=_set_name))
    cli.run(str_args=["chatty"])
    err = capsys.readouterr().err
    assert "my-convo" in err


def test_conversation_name_skipped_when_task_errors():
    """When the task raises, session is None so the name print is skipped."""
    cli = Cli()

    def _boom(ctx):
        raise RuntimeError("boom")

    cli.add_task(Task(name="boom", action=_boom, retries=0))
    error = None
    try:
        cli.run(str_args=["boom"])
    except Exception as e:
        error = e
    assert error is not None


def test_version_task_returns_version():
    """The built-in `version` task returns the configured version string."""
    from zrb.runner.cli import cli

    result = cli.run(str_args=["version"])
    assert result == CFG.VERSION


def test_conversation_name_swallows_lookup_error():
    """A broken xcom lookup is caught, not propagated (defensive branch)."""
    cli = Cli()
    session = MagicMock()
    session.shared_ctx.xcom.get.side_effect = AttributeError("no xcom")
    # Should not raise despite the lookup blowing up.
    cli.print_conversation_name(MagicMock(), session)


def test_a_negative_number_is_an_option_value():
    cli = Cli()
    cli.add_task(
        Task(
            name="neg",
            input=IntInput(name="offset"),
            action=Tpl("{ctx.input.offset}"),
        )
    )
    assert cli.run(str_args=["neg", "--offset", "-5"]) == "-5"


def test_args_exclude_positionals_consumed_as_inputs():
    cli = Cli()
    cli.add_task(
        Task(
            name="greet",
            input=StrInput(name="name"),
            action=lambda ctx: (ctx.input.name, ctx.args),
        )
    )
    assert cli.run(str_args=["greet", "alice", "extra"]) == ("alice", ["extra"])
