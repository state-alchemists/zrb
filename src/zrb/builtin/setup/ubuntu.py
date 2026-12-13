"""Tasks that update and upgrade Ubuntu, then install the toolchain zrb expects.

The three form a chain, and each is interactive because apt asks questions. What
the setup task installs is a fixed list, not something read from configuration."""

from zrb.builtin.group import setup_group
from zrb.task.cmd_task import CmdTask

update_ubuntu = CmdTask(
    name="update-ubuntu",
    cmd="sudo apt update",
    is_interactive=True,
)

upgrade_ubuntu = CmdTask(
    name="upgrade-ubuntu",
    upstream=update_ubuntu,
    cmd="sudo apt upgrade -y",
    is_interactive=True,
)

setup_ubuntu = setup_group.add_task(
    CmdTask(
        name="setup-ubuntu",
        upstream=upgrade_ubuntu,
        description="🐧 Setup ubuntu",
        cmd=[
            "sudo apt install -y \\",
            "build-essential libssl-dev zlib1g-dev \\",
            "libbz2-dev libreadline-dev libsqlite3-dev libpq-dev python3-dev \\",
            "llvm libncurses5-dev libncursesw5-dev xz-utils tk-dev libffi-dev \\",
            "liblzma-dev python3-openssl libblas-dev liblapack-dev rustc \\",
            "golang gfortran fd-find ripgrep wget curl git ncat zip unzip \\",
            "cmake make tree tmux zsh neovim xdotool xsel",
        ],
        is_interactive=True,
    ),
    alias="ubuntu",
)
