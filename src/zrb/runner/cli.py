"""The `zrb` command group: argument parsing, task lookup, and the hint printed after a run.

`Cli` is the root of the task tree and what `zrb` dispatches through, and it
declares the built-in `version` and `server start` tasks. Turning arguments
into input values is `common_util`'s; the app `server start` serves is built in
`web_app`.
"""

import os
import sys
from typing import Any

from zrb.config.config import CFG
from zrb.config.web_auth_config import web_auth_config
from zrb.context.any_context import AnyContext
from zrb.context.any_shared_context import AnySharedContext
from zrb.context.shared_context import SharedContext
from zrb.group.any_group import AnyGroup
from zrb.group.group import Group
from zrb.group.root_group import set_root_group
from zrb.runner.common_util import HELP_FLAGS, get_residual_args, get_task_str_kwargs
from zrb.runner.web_bind import refuse_insecure_bind
from zrb.session.session import Session
from zrb.session_state_logger.session_state_logger_factory import session_state_logger
from zrb.task.any_task import AnyTask
from zrb.task.make_task import make_task
from zrb.util.cli.style import (
    stylize_highlight,
    stylize_muted,
    stylize_section_header,
)
from zrb.util.string.conversion import shell_quote


class Cli(Group):
    """The root command group `zrb` dispatches through. Use the `cli` singleton."""

    def __init__(self):
        """Build the root group; `name`, `description` and `banner` are read from CFG."""
        super().__init__(name="_zrb")

    @property
    def name(self):
        return CFG.ROOT_GROUP_NAME

    @property
    def description(self):
        return CFG.ROOT_GROUP_DESCRIPTION

    @property
    def banner(self) -> str:
        return CFG.BANNER

    def run(self, str_args: list[str] | None = None):
        """Parse CLI arguments and run whatever task they address.

        Args:
            str_args: Arguments as typed, without the program name. Defaults to
                an empty list, which prints the root group's help.

        Returns:
            The task's result, or None when the arguments resolve to a group
            rather than a task, in which case its help is printed.
        """
        if str_args is None:
            str_args = []
        str_kwargs, str_args = self._extract_kwargs_from_args(str_args)
        node, node_path, str_args = self.extract_node(str_args)
        if isinstance(node, AnyGroup):
            self._show_group_info(node)
            return
        if HELP_FLAGS & str_kwargs.keys():
            self._show_task_info(node)
            return
        task_str_kwargs = get_task_str_kwargs(
            task=node, str_args=str_args, str_kwargs=str_kwargs, cli_mode=True
        )
        residual_args = get_residual_args(node, str_args, str_kwargs)
        session = None
        try:
            result, session = self._run_task(node, residual_args, task_str_kwargs)
            if result is not None:
                print(result)
            return result
        finally:
            shared_ctx = session.shared_ctx if session is not None else None
            run_command = self._get_run_command(
                node, node_path, task_str_kwargs, shared_ctx
            )
            self._print_run_command(run_command)
            self.print_conversation_name(node, session)

    def print_conversation_name(self, task: AnyTask, session: Session | None):
        """Print conversation name if available in shared context."""
        try:
            if session is None:
                return
            conversation_name = session.shared_ctx.xcom.get(
                "__conversation_name__", None
            )
            if conversation_name:
                stylized_label = stylize_muted("Session")
                stylized_conversation_name = stylize_highlight(conversation_name)
                print(
                    stylize_muted(f"{stylized_label}: {stylized_conversation_name}"),
                    file=sys.stderr,
                )
        except (KeyError, AttributeError):
            pass  # Not an LLM chat task or no conversation name

    def get_run_command_param(self, key: str, val: str) -> str:
        """Format a single ``--key val`` CLI param, quoting `val` so the command
        a reader copies runs the same value this run did.

        The hint is printed to be copy-pasted, so a value like `a;b` or
        `$(whoami)` has to survive the shell it is pasted into.
        """
        return f"--{key} {shell_quote(val)}"

    def _print_run_command(self, run_command: str):
        print(
            stylize_muted("To run again:"),
            stylize_highlight(run_command),
            file=sys.stderr,
        )

    def _get_run_command(
        self,
        task: AnyTask,
        node_path: list[str],
        task_str_kwargs: dict[str, str],
        shared_ctx: AnySharedContext | None = None,
    ) -> str:
        parts = [self.name] + node_path
        # A default may read a sibling input or an environment variable, so
        # resolve it against the completed run when there is one. The fallback
        # keeps those inputs too: this helper only runs when the task already
        # resolved, and the hint must not be able to fail the run it describes.
        context = shared_ctx or SharedContext(
            input=dict(task_str_kwargs), env=dict(os.environ)
        )
        # Secrets never echo; an empty value whose default is also empty says
        # nothing, while an empty value overriding a real default must stay.
        omitted = set()
        for task_input in task.inputs:
            if task_input.is_secret:
                omitted.add(task_input.name)
                continue
            if task_str_kwargs.get(task_input.name) != "":
                continue
            try:
                default = task_input.get_default_str(context)
            except (AttributeError, KeyError, TypeError, ValueError):
                # The run took the explicit empty value and never evaluated
                # this default. Keep the empty value so the hint reproduces it.
                continue
            if default == "":
                omitted.add(task_input.name)
        parts += [
            self.get_run_command_param(key, val)
            for key, val in task_str_kwargs.items()
            if key not in omitted
        ]
        return " ".join(parts)

    def _run_task(
        self, task: AnyTask, args: list[str], run_kwargs: dict[str, str]
    ) -> tuple[Any, Session]:
        shared_ctx = SharedContext(args=args)
        session = Session(shared_ctx=shared_ctx, root_group=self)
        result = task.run(session, str_kwargs=run_kwargs)
        status = session.get_task_status(task)
        if not (status.is_completed or status.is_skipped):
            # `run()` absorbs an interrupt and returns None for library
            # callers; the shell must still see a stopped run as a failure.
            raise KeyboardInterrupt
        return result, session

    def _show_task_info(self, task: AnyTask):
        description = task.description
        inputs = task.inputs
        if description != task.name and description != "":
            print(stylize_section_header("DESCRIPTION"))
            print(description)
            print()
        if len(inputs) > 0:
            print(stylize_section_header("INPUTS"))
            max_input_name_length = max(len(task_input.name) for task_input in inputs)
            for task_input in inputs:
                task_input_name = task_input.name.ljust(max_input_name_length + 1)
                print(f"  --{task_input_name}: {task_input.description}")
            print()

    def _show_group_info(self, group: AnyGroup):
        if group.banner != "":
            print(group.banner)
            print()
        if group.description != group.name and group.description != "":
            print(stylize_section_header("DESCRIPTION"))
            print(group.description)
            print()
        subgroups = group.get_non_empty_subgroups()
        if len(subgroups) > 0:
            print(stylize_section_header("GROUPS"))
            max_subgroup_alias_length = max(len(s) for s in subgroups)
            for alias, subgroup in subgroups.items():
                alias = alias.ljust(max_subgroup_alias_length + 1)
                print(f"  {alias}: {subgroup.description}")
            print()
        subtasks = group.get_subtasks()
        if len(subtasks) > 0:
            print(stylize_section_header("TASKS"))
            max_subtask_alias_length = max(len(s) for s in subtasks)
            for alias, subtask in subtasks.items():
                alias = alias.ljust(max_subtask_alias_length + 1)
                print(f"  {alias}: {subtask.description}")
            print()

    def _extract_kwargs_from_args(
        self, args: list[str]
    ) -> tuple[dict[str, Any], list[str]]:
        residual_args = []
        kwargs = {}
        i = 0
        while i < len(args):
            arg = args[i]
            if arg.startswith("--"):
                if "=" in arg:
                    key, value = arg[2:].split("=", 1)
                    kwargs[key] = value
                else:
                    # `--key value`, or a bare `--flag` when no value follows.
                    # Like argparse, a negative number is a value, any other
                    # dash-prefixed word a flag (`--key=-x` passes one).
                    key = arg[2:]
                    if i + 1 < len(args) and _is_value(args[i + 1]):
                        kwargs[key] = args[i + 1]
                        i += 1
                    else:
                        kwargs[key] = "true"
            elif arg.startswith("-"):
                kwargs[arg[1:]] = "true"
            else:
                residual_args.append(arg)
            i += 1
        return kwargs, residual_args


cli = Cli()
# The tree the task tools walk, registered where it is built: `zrb.llm` reads it
# through `zrb.group.root_group` rather than importing this module.
set_root_group(cli)


@make_task(name="version", description="🌟 Get current version", retries=0, group=cli)
def get_version(_: AnyContext):
    return CFG.VERSION


server_group = cli.add_group(
    Group(name="server", description="🌐 Server related command")
)


@make_task(
    name="start-server",
    description="🚀 Start Web Server",
    cli_only=True,
    retries=0,
    group=server_group,
    alias="start",
)
async def start_server(_: AnyContext):
    # lazy: heavy third-party
    from uvicorn import Config, Server

    # lazy: transitively heavy via internal — pulls in fastapi + the web routes
    from zrb.runner.web_app import configure_uvicorn_logging, create_web_app

    configure_uvicorn_logging()
    refuse_insecure_bind(CFG.WEB_HTTP_HOST, web_auth_config)
    app = create_web_app(cli, web_auth_config, session_state_logger)
    server = Server(
        Config(
            app=app,
            host=CFG.WEB_HTTP_HOST,
            port=CFG.WEB_HTTP_PORT,
            loop="asyncio",
            timeout_graceful_shutdown=CFG.WEB_SHUTDOWN_TIMEOUT // 1000,
        )
    )
    await server.serve()


def _is_value(arg: str) -> bool:
    if not arg.startswith("-"):
        return True
    try:
        float(arg)
    except ValueError:
        return False
    return True
