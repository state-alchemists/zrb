"""Tasks that install zsh with either Oh My Zsh or zinit.

Each plugin manager gets its own task, and a block is added to the rc file only
when zsh does not already start with it. What the block says is `zsh_helper`'s."""

import os

from zrb.builtin.group import setup_group
from zrb.builtin.setup.common_input import package_manager_input, use_sudo_input
from zrb.builtin.setup.config_file_helper import append_config_block_if_missing
from zrb.builtin.setup.zsh.zsh_helper import (
    get_install_zsh_cmd,
    is_omz_dir_missing,
    is_zinit_dir_missing,
)
from zrb.context.any_context import AnyContext
from zrb.input.str_input import StrInput
from zrb.task.cmd_task import CmdTask
from zrb.task.make_task import make_task
from zrb.util.file import read_file

install_zsh = CmdTask(
    name="install-zsh",
    input=[package_manager_input, use_sudo_input],
    cmd=get_install_zsh_cmd,
    is_interactive=True,
)

install_omz = CmdTask(
    name="install-omz",
    cmd='sh -c "$(curl -fsSL https://raw.githubusercontent.com/ohmyzsh/ohmyzsh/master/tools/install.sh)"',  # noqa
    upstream=install_zsh,
    # is_omz_dir_missing is typed (AnyContext) -> bool; the BoolAttr slot
    # accepts (AnyContext | AnySharedContext) -> bool | None. AnyContext is the
    # narrower subclass, so the contravariant param trips pyright. Safe at run
    # time — the task layer always passes an AnyContext.
    execute_condition=is_omz_dir_missing,
)

install_zinit = CmdTask(
    name="install-zinit",
    cmd='bash -c "$(curl --fail --show-error --silent --location https://raw.githubusercontent.com/zdharma-continuum/zinit/HEAD/scripts/install.sh)"',  # noqa
    upstream=install_zsh,
    # is_zinit_dir_missing is typed (AnyContext) -> bool; the BoolAttr slot
    # accepts (AnyContext | AnySharedContext) -> bool | None. AnyContext is the
    # narrower subclass, so the contravariant param trips pyright. Safe at run
    # time — the task layer always passes an AnyContext.
    execute_condition=is_zinit_dir_missing,
)


@make_task(
    name="setup-zsh",
    input=StrInput(
        name="zsh-config",
        description="zsh config file",
        prompt="zsh config file",
        default="~/.zshrc",
    ),
    upstream=[install_omz, install_zinit],
    description="💻 Setup `zsh`.",
    group=setup_group,
    alias="zsh",
)
def setup_zsh(ctx: AnyContext) -> None:
    zsh_config = read_file(os.path.join(os.path.dirname(__file__), "zsh_config.sh"))
    zsh_config_file = os.path.expanduser(ctx.input["zsh-config"])
    if not append_config_block_if_missing(zsh_config_file, zsh_config):
        return
    ctx.print("Setup complete, restart your terminal to continue")
