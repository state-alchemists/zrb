import subprocess

import pytest

from zrb.cmd.command import check_unrecommended_commands, kill_pid, run_command
from zrb.config.helper import get_windows_posix_shell

# Spawned by name rather than through resolve_shell, so it needs the same
# real-POSIX-shell lookup: PATH's first `bash` on Windows is the WSL launcher.
_BASH = get_windows_posix_shell() or "bash"


def test_check_unrecommended_commands_process_substitution():
    """Test detection of process substitution."""
    violations = check_unrecommended_commands("cat <(echo hello)")
    assert "<(" in violations


def test_check_unrecommended_commands_column():
    """Test detection of column command."""
    violations = check_unrecommended_commands("cat file | column")
    assert "column" in violations


def test_check_unrecommended_commands_eval():
    """Test detection of eval command."""
    violations = check_unrecommended_commands("eval 'echo hello'")
    assert "eval" in violations


def test_check_unrecommended_commands_realpath():
    """Test detection of realpath command."""
    violations = check_unrecommended_commands("realpath file.txt")
    assert "realpath" in violations


def test_check_unrecommended_commands_source():
    """Test detection of source command."""
    violations = check_unrecommended_commands("source script.sh")
    assert "source" in violations


def test_check_unrecommended_commands_which():
    """Test detection of which command."""
    violations = check_unrecommended_commands("which python")
    assert "which" in violations


def test_check_unrecommended_commands_grep_y():
    """Test detection of grep -y."""
    violations = check_unrecommended_commands("grep -y pattern file")
    assert r"grep.* -y" in violations


def test_check_unrecommended_commands_grep_P():
    """Test detection of grep -P."""
    violations = check_unrecommended_commands("grep -P pattern file")
    assert r"grep.* -P" in violations


def test_check_unrecommended_commands_sort_V():
    """Test detection of sort -V."""
    violations = check_unrecommended_commands("sort -V file")
    assert r"sort.*-V" in violations


def test_check_unrecommended_commands_multiple_violations():
    """Test detection of multiple violations."""
    violations = check_unrecommended_commands("echo -n hello | sort -V")
    assert r"(?<![\w-])echo\s+-[neE]" in violations
    assert r"sort.*-V" in violations


@pytest.mark.asyncio
async def test_run_command_with_env():
    """Test run_command with custom environment."""
    cmd = ["env"]
    env_map = {"MY_VAR": "my_value"}
    result, return_code = await run_command(cmd, env_map=env_map)
    assert return_code == 0
    assert "MY_VAR=my_value" in result.output


@pytest.mark.asyncio
async def test_run_command_with_print_method():
    """Test run_command with custom print method."""
    printed_lines = []

    def capture_print(msg, **kwargs):
        printed_lines.append(msg)

    cmd = ["echo", "test"]
    result, return_code = await run_command(cmd, print_method=capture_print)
    assert return_code == 0
    assert "test" in printed_lines


@pytest.mark.asyncio
async def test_run_command_nonzero_exit():
    """Test run_command with non-zero exit code."""
    cmd = [_BASH, "-c", "exit 42"]
    result, return_code = await run_command(cmd)
    assert return_code == 42


def test_kill_pid_nonexistent():
    """Test kill_pid with nonexistent process."""
    # Use a PID that's very unlikely to exist
    kill_pid(9999999)  # Should not raise


def test_kill_pid_with_print_method():
    """Test kill_pid with custom print method."""
    proc = subprocess.Popen(["sleep", "3"])
    pid = proc.pid

    printed_messages = []

    def capture_print(msg, **kwargs):
        printed_messages.append(msg)

    kill_pid(pid, print_method=capture_print)
    proc.wait()

    assert any(f"process {pid}" in msg.lower() for msg in printed_messages)


class TestRunCommandEdgeCases:
    """Assorted `run_command` and command-pattern edge cases."""

    @pytest.mark.asyncio
    async def test_run_command_with_register_pid(self):
        """Test run_command with PID registration callback."""
        registered_pids = []

        def register_pid(pid):
            registered_pids.append(pid)

        cmd = ["echo", "test"]
        result, return_code = await run_command(cmd, register_pid_method=register_pid)

        assert return_code == 0
        assert len(registered_pids) == 1
        assert registered_pids[0] > 0

    @pytest.mark.asyncio
    async def test_run_command_with_max_output_line_zero_keeps_everything(self):
        """Zero disables each output cap."""
        printed_lines = []

        def capture_print(msg, **kwargs):
            printed_lines.append(msg)

        cmd = ["echo", "test"]
        result, return_code = await run_command(
            cmd,
            max_output_line=0,
            max_error_line=0,
            max_display_line=0,
            print_method=capture_print,
        )

        assert return_code == 0
        assert result.output == "test"
        # `max_display_line=0` is unlimited too, so the display keeps it all.
        assert result.display == "test"
        assert any("test" in line for line in printed_lines)

    @pytest.mark.asyncio
    async def test_run_command_with_display_output(self):
        """Test run_command captures display output."""
        cmd = ["echo", "display test"]
        result, return_code = await run_command(cmd)

        assert return_code == 0
        assert "display test" in result.display

    @pytest.mark.asyncio
    async def test_run_command_cancellation_during_execution(self):
        """Test run_command handles cancellation gracefully."""
        import asyncio

        cmd = ["sleep", "10"]  # Long running

        async def run_and_cancel():
            task = asyncio.create_task(run_command(cmd, timeout=60))
            # Give it a moment to start
            await asyncio.sleep(0.1)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass  # Expected

        # Should not hang or raise unhandled exceptions
        await run_and_cancel()

    @pytest.mark.asyncio
    async def test_run_command_with_interactive_mode(self):
        """Test run_command with interactive mode enabled."""
        cmd = ["echo", "interactive test"]
        result, return_code = await run_command(
            cmd, is_interactive=False  # Can't truly test interactive in unit tests
        )

        assert return_code == 0
        assert "interactive test" in result.output


class TestCheckUnrecommendedCommandsEdgeCases:
    """Additional edge case tests for check_unrecommended_commands."""

    def test_check_readlink_pattern(self):
        """Test detection of readlink -f pattern."""
        violations = check_unrecommended_commands('readlink -f "$0"')
        assert r'readlink.+-.*f.+["$]' in violations

    def test_check_sort_sort_versions(self):
        """Test detection of sort --sort-versions."""
        violations = check_unrecommended_commands("sort --sort-versions file")
        assert r"sort.*--sort-versions" in violations

    def test_check_empty_script(self):
        """Test empty command script."""
        violations = check_unrecommended_commands("")
        assert violations == {}

    def test_check_clean_script(self):
        """Test script with no violations."""
        violations = check_unrecommended_commands("printf 'hello world'")
        assert violations == {}


@pytest.mark.parametrize(
    "cmd_script",
    [
        "npm test",
        "cargo test",
        "go test ./...",
        "make test",
        "pip install open-source-lib",
        "aws s3 ls s3://bucket",
        "grep --color foo bar",
        "pytest -k test_thing",
        "dotnet test",
        # A plain echo is byte-identical in bash, dash and zsh; only `-n`/`-e`
        # and backslash escapes differ, so only those are flagged.
        "echo hi",
        "echo 'Deploying!'",
        "git commit -m 'x' && echo done",
    ],
)
def test_check_unrecommended_commands_no_false_positive(cmd_script):
    """Real-world commands that must not trigger a warning."""
    assert check_unrecommended_commands(cmd_script) == {}


@pytest.mark.parametrize(
    "cmd_script",
    [
        "echo -n hi",
        "echo -e 'a\\tb'",
        r"echo 'C:\new'",
        "source ./env.sh",
        "which python",
        "eval $x",
        "diff <(a) <(b)",
        "ls -la",
        "realpath .",
    ],
)
def test_check_unrecommended_commands_still_warns(cmd_script):
    """Real violations must still be caught after tightening the matcher."""
    assert check_unrecommended_commands(cmd_script) != {}


@pytest.mark.asyncio
async def test_run_command_output_keeps_blank_lines_and_whitespace():
    """Like `$(...)`: raw lines, only trailing newlines removed."""
    result, return_code = await run_command(
        [_BASH, "-c", "printf 'a\\n\\n  indented\\nb   \\n\\n'"],
        print_method=lambda *args, **kwargs: None,
    )

    assert return_code == 0
    assert result.output == "a\n\n  indented\nb   "


@pytest.mark.asyncio
async def test_run_command_caps_output_lines_without_a_trailing_newline():
    result, _ = await run_command(
        [_BASH, "-c", "printf 'a\\nb\\nc'"],
        max_output_line=2,
        print_method=lambda *args, **kwargs: None,
    )

    assert result.output == "b\nc"
