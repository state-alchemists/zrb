"""Append a block to a config file, unless the block is already in it.

The file is created when absent and re-read before the write, so running a setup
task twice leaves one block rather than two. Reading and writing go through
`zrb.util.file`."""

import os

from zrb.util.file import read_file, write_file


def append_config_block_if_missing(file_path: str, config_block: str) -> bool:
    """Append `config_block` to `file_path` unless it's already present.

    Creates the file first if it doesn't exist. Used by shell/tool setup
    tasks (asdf, tmux, zsh) that append a sourcing line to a user's rc/config
    file without duplicating it on repeated runs.

    Returns True if the block was appended, False if it was already present.
    """
    if not os.path.isfile(file_path):
        write_file(file_path, "")
    content = read_file(file_path)
    if config_block in content:
        return False
    write_file(file_path, [content, config_block, ""])
    return True
