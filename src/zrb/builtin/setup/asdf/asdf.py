"""Tasks that install asdf and hook it into bash, zsh or PowerShell.

There is one task per shell, each a `CmdTask`; the rc-file block it appends and
the prerequisite check it runs come from `asdf_helper`."""

import os

from zrb.attr.tpl import Tpl
from zrb.builtin.group import setup_group
from zrb.builtin.setup.asdf.asdf_helper import (
    append_asdf_ps_config,
    append_asdf_sh_config,
    check_inexist_asdf_dir,
    get_install_prerequisites_cmd,
)
from zrb.builtin.setup.common_input import (
    package_manager_input,
    setup_bash_input,
    setup_powershell_input,
    setup_zsh_input,
    use_sudo_input,
)
from zrb.context.any_context import AnyContext
from zrb.task.cmd_task import CmdTask
from zrb.task.make_task import make_task

install_asdf_prerequisites = CmdTask(
    name="install-asdf-prerequisites",
    input=[package_manager_input, use_sudo_input],
    cmd=get_install_prerequisites_cmd,
    is_interactive=True,
)


download_asdf = CmdTask(
    name="download-asdf",
    upstream=install_asdf_prerequisites,
    cmd="git clone https://github.com/asdf-vm/asdf.git ~/.asdf --branch v0.14.1",
    # check_inexist_asdf_dir is typed (AnyContext) -> bool; the BoolAttr slot
    # accepts (AnyContext | AnySharedContext) -> bool | None. AnyContext is the
    # narrower subclass, so the contravariant param trips pyright. Safe at run
    # time — the task layer always passes an AnyContext.
    execute_condition=check_inexist_asdf_dir,
)


@make_task(
    name="setup-asdf-on-bash",
    input=setup_bash_input,
    execute_condition=Tpl('{ctx.input["setup-bash"]}'),
    upstream=download_asdf,
)
def setup_asdf_on_bash(ctx: AnyContext) -> None:
    ctx.print("Configure asdf for bash")
    append_asdf_sh_config(os.path.expanduser(os.path.join("~", ".bashrc")))


@make_task(
    name="setup-asdf-on-zsh",
    input=setup_zsh_input,
    execute_condition=Tpl('{ctx.input["setup-zsh"]}'),
    upstream=download_asdf,
)
def setup_asdf_on_zsh(ctx: AnyContext) -> None:
    ctx.print("Configure asdf for zsh")
    append_asdf_sh_config(os.path.expanduser(os.path.join("~", ".zshrc")))


@make_task(
    name="setup-asdf-on-powershell",
    input=setup_powershell_input,
    execute_condition=Tpl('{ctx.input["setup-powershell"]}'),
    upstream=download_asdf,
)
def setup_asdf_on_powershell(ctx: AnyContext) -> None:
    ctx.print("Configure asdf for powershell")
    append_asdf_ps_config(
        os.path.expanduser(os.path.join("~", ".config", "powershell", "profile.ps1"))
    )


@make_task(
    name="setup-asdf",
    description="🧰 Setup `asdf`.",
    upstream=[setup_asdf_on_bash, setup_asdf_on_zsh, setup_asdf_on_powershell],
    group=setup_group,
    alias="asdf",
)
def setup_asdf(ctx: AnyContext) -> None:
    ctx.print("Setup complete, restart your terminal to continue")
    ctx.print("Some useful commands:")
    ctx.print("- asdf plugin add python")
    ctx.print("- asdf list all python")
    ctx.print("- asdf install python 3.12.0")
    ctx.print("- asdf global python 3.12.0")
