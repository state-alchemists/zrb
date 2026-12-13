"""Listing the tasks this process registered, and running one by its path.

The listing walks the root group down by alias; the runner quotes every part of the
command it builds and hands it to `Shell`'s process helper. A process with no root
group says so instead of retrying — the tree is whatever registered it, and the CLI
is what does.
"""

import shlex
from typing import Annotated

from pydantic import Field

from zrb.config.config import CFG
from zrb.group.root_group import get_root_group
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.capabilities.tool.shell import run_shell_command


def create_list_zrb_task_tool():  # noqa: C901 -- closure-inflated factory; radon score <= 4
    @requires_purpose
    def list_zrb_tasks_impl(
        group_name: Annotated[
            str,
            Field(
                description=(
                    "Space-separated group path to list, e.g. 'foo bar'; omit "
                    "to list the root group's tasks and subgroups."
                )
            ),
        ] = "",
        purpose: Purpose = "",
    ) -> str:
        # The tree is whatever the process registered -- the CLI does, on the line
        # that creates it. The engine cannot reach it through `zrb.runner`: the CLI
        # is built on the engine, so importing it from here closes the loop and
        # drags the server stack into every process that builds an agent.
        target_group = get_root_group()
        if target_group is None:
            return (
                "Error: this process has no zrb root group registered, so there "
                "are no tasks to list. [SYSTEM SUGGESTION]: Do not retry — the "
                "automation tree is not available in this context."
            )
        if group_name:
            parts = group_name.split()
            for part in parts:
                next_group = target_group.get_group_by_alias(part)
                if not next_group:
                    return (
                        f"Error: Group '{part}' not found in '{group_name}'. "
                        "[SYSTEM SUGGESTION]: List available groups first (call "
                        "this tool with an empty group_name) to discover valid "
                        "group aliases, then retry."
                    )
                target_group = next_group
        output = [f"Tasks in '{target_group.name}':"]
        if target_group.subgroups:
            output.append("\n  Groups:")
            for alias, grp in target_group.subgroups.items():
                output.append(f"    - {alias}: {grp.description}")
        if target_group.subtasks:
            output.append("\n  Tasks:")
            for alias, task in target_group.subtasks.items():
                output.append(f"    - {alias}: {task.description}")
        return "\n".join(output)

    zrb_cmd = CFG.ROOT_GROUP_NAME
    list_zrb_tasks_impl.__name__ = f"List{zrb_cmd.capitalize()}Tasks"
    list_zrb_tasks_impl.__doc__ = f"Lists available {zrb_cmd} groups and tasks. Use to discover automation capabilities before running them."
    return tag(list_zrb_tasks_impl, Capability.READ)


def create_run_zrb_task_tool():
    @requires_purpose
    async def run_zrb_task(
        task_name: Annotated[
            str,
            Field(description="Space-separated task path to run, e.g. 'foo bar-task'."),
        ],
        # `= {}` is safe (pydantic-ai copies defaults) and keeps the schema
        # free of the anyOf/null that `| None` would add.
        args: Annotated[
            dict[str, str],
            Field(
                description=(
                    "Task arguments as {flag_name: value}; each becomes "
                    "`--flag_name value` on the command line."
                )
            ),
        ] = {},  # noqa: B006
        timeout: Annotated[
            int,
            Field(
                description="Seconds to wait for the task to finish before timing out."
            ),
        ] = 30,
        purpose: Purpose = "",
    ) -> str:
        # Quote every part so values cannot be word-split or injected.
        zrb_cmd = CFG.ROOT_GROUP_NAME
        cmd_parts = [zrb_cmd] + task_name.split()

        for key, val in args.items():
            cmd_parts.append(f"--{key}")
            cmd_parts.append(str(val))

        command = " ".join(shlex.quote(part) for part in cmd_parts)
        return await run_shell_command(command, timeout=timeout)

    zrb_cmd = CFG.ROOT_GROUP_NAME
    run_zrb_task.__name__ = f"Run{zrb_cmd.capitalize()}Task"
    run_zrb_task.__doc__ = (
        f"Runs a {zrb_cmd} task by the path its group listing shows, passing each "
        "argument as `--flag value`.\n\n"
        f"Use it when the work is a task this project already defines — its build, "
        "test, deploy or generate step — instead of a command you would compose "
        "yourself; Shell is for the rest. Call the listing tool first when the path "
        "or the required flags are unknown."
    )
    return tag(run_zrb_task, Capability.EXECUTE)
