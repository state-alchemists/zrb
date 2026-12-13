"""The `setup latex ubuntu` task: install TeX Live through apt.

It takes `setup_ubuntu` as its upstream, so the base toolchain is in place before
the TeX packages are. Another distribution would be a sibling of this module."""

from zrb.builtin.group import setup_latex_group
from zrb.builtin.setup.ubuntu import setup_ubuntu
from zrb.task.cmd_task import CmdTask

setup_latex_on_ubuntu = setup_latex_group.add_task(
    CmdTask(
        name="setup-latex-on-ubuntu",
        description="🐧 Setup LaTeX on Ubuntu",
        upstream=setup_ubuntu,
        cmd=[
            "sudo apt install -y \\",
            "texlive-full texlive-latex-base texlive-fonts-recommended \\",
            "texlive-fonts-extra texlive-latex-extra",
        ],
        is_interactive=True,
    ),
    alias="ubuntu",
)
