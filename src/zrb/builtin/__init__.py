"""Every built-in task, imported so that importing `zrb.builtin` registers them.

`llm_chat` is the exception: it arrives through `__getattr__`, because its module
builds a pydantic-ai task no other command should pay for."""

# This is the master registration list for `zrb <group> <task>` CLI discovery.
# A new task module under `builtin/` must be imported here AND added to
# `__all__` below, or it silently never appears in the CLI (no error).
#
# `llm_chat` is the one name reached through `__getattr__` below, because its
# module builds an `LLMChatTask` out of pydantic and pydantic-ai: importing it
# here would load both on every command, `zrb --help` included.
# `builtin/llm/deferred.py` registers a stand-in the CLI resolves on dispatch.

# `import typing` rather than `from typing import TYPE_CHECKING`: the AST check in
# `test/builtin/test_registration_completeness.py` reads every `from` import here
# as a task that must appear in `__all__`.
import typing

import zrb.builtin.llm.deferred  # noqa: F401 — registers `llm chat` without importing it
from zrb.builtin.config import explain_config
from zrb.builtin.encoding.base64 import decode_base64, encode_base64, validate_base64
from zrb.builtin.encoding.hash import hash_file, hash_hmac, hash_text
from zrb.builtin.encoding.hex import decode_hex, dump_hex, encode_hex
from zrb.builtin.encoding.json import (
    format_json,
    get_json,
    json_to_yaml,
    minify_json,
    validate_json,
    yaml_to_json,
)
from zrb.builtin.encoding.jwt import decode_jwt, encode_jwt, validate_jwt
from zrb.builtin.encoding.md5 import hash_md5, sum_md5, validate_md5
from zrb.builtin.encoding.number import convert_base
from zrb.builtin.encoding.url import decode_url, encode_url, parse_url
from zrb.builtin.generate.case import convert_case, slugify
from zrb.builtin.generate.random import (
    generate_password,
    generate_string,
    generate_token,
    shuffle_values,
    throw_dice,
)
from zrb.builtin.generate.ulid import generate_ulid, validate_ulid
from zrb.builtin.generate.uuid import (
    generate_uuid_v1,
    generate_uuid_v3,
    generate_uuid_v4,
    generate_uuid_v5,
    validate_uuid,
    validate_uuid_v1,
    validate_uuid_v3,
    validate_uuid_v4,
    validate_uuid_v5,
)
from zrb.builtin.git.changelog import generate_changelog
from zrb.builtin.git.commands import (
    get_git_diff,
    git_commit,
    git_pull,
    git_push,
    prune_local_branches,
)
from zrb.builtin.git.subtree import (
    git_add_subtree,
    git_pull_subtree,
    git_push_subtree,
)
from zrb.builtin.http import generate_curl, http_request
from zrb.builtin.llm.please import please
from zrb.builtin.llm.system_prompt import system_prompt
from zrb.builtin.memory import migrate_notes
from zrb.builtin.python import format_python_code
from zrb.builtin.remote import remote_check, remote_run
from zrb.builtin.searxng.start import start_searxng
from zrb.builtin.setup.asdf.asdf import setup_asdf
from zrb.builtin.setup.latex.ubuntu import setup_latex_on_ubuntu
from zrb.builtin.setup.tmux.tmux import setup_tmux
from zrb.builtin.setup.ubuntu import setup_ubuntu
from zrb.builtin.setup.zsh.zsh import setup_zsh
from zrb.builtin.shell.autocomplete.bash import make_bash_autocomplete
from zrb.builtin.shell.autocomplete.fish import make_fish_autocomplete
from zrb.builtin.shell.autocomplete.powershell import make_powershell_autocomplete
from zrb.builtin.shell.autocomplete.subcmd import get_shell_subcommands
from zrb.builtin.shell.autocomplete.zsh import make_zsh_autocomplete
from zrb.builtin.time.cron import parse_cron
from zrb.builtin.time.datetime import epoch_to_iso, iso_to_epoch, now
from zrb.builtin.todo import (
    add_todo,
    archive_todo,
    complete_todo,
    edit_todo,
    list_todo,
    log_todo,
    show_todo,
)

if typing.TYPE_CHECKING:
    # Declares the name for pyright; the runtime import lives in `__getattr__`.
    from zrb.builtin.llm.chat import llm_chat

__all__ = [
    "explain_config",
    "system_prompt",
    "generate_changelog",
    "decode_base64",
    "encode_base64",
    "validate_base64",
    "convert_case",
    "slugify",
    "parse_cron",
    "epoch_to_iso",
    "iso_to_epoch",
    "now",
    "get_git_diff",
    "git_commit",
    "git_pull",
    "git_push",
    "prune_local_branches",
    "git_add_subtree",
    "git_pull_subtree",
    "git_push_subtree",
    "hash_file",
    "hash_hmac",
    "hash_text",
    "decode_hex",
    "dump_hex",
    "encode_hex",
    "generate_curl",
    "http_request",
    "format_json",
    "get_json",
    "json_to_yaml",
    "minify_json",
    "migrate_notes",
    "validate_json",
    "yaml_to_json",
    "decode_jwt",
    "encode_jwt",
    "validate_jwt",
    "llm_chat",
    "please",
    "hash_md5",
    "sum_md5",
    "validate_md5",
    "convert_base",
    "format_python_code",
    "generate_password",
    "generate_string",
    "generate_token",
    "shuffle_values",
    "throw_dice",
    "remote_check",
    "remote_run",
    "start_searxng",
    "setup_asdf",
    "setup_latex_on_ubuntu",
    "setup_tmux",
    "setup_ubuntu",
    "setup_zsh",
    "make_bash_autocomplete",
    "make_fish_autocomplete",
    "make_powershell_autocomplete",
    "get_shell_subcommands",
    "make_zsh_autocomplete",
    "add_todo",
    "archive_todo",
    "complete_todo",
    "edit_todo",
    "list_todo",
    "log_todo",
    "show_todo",
    "generate_ulid",
    "validate_ulid",
    "decode_url",
    "encode_url",
    "parse_url",
    "generate_uuid_v1",
    "generate_uuid_v3",
    "generate_uuid_v4",
    "generate_uuid_v5",
    "validate_uuid",
    "validate_uuid_v1",
    "validate_uuid_v3",
    "validate_uuid_v4",
    "validate_uuid_v5",
]


def __getattr__(name: str):
    """Resolve `llm_chat` on first access (PEP 562).

    `builtin/llm/deferred.py` holds the stand-in registered on the CLI tree;
    `resolve()` imports its module, which is the import this file defers.
    """
    if name != "llm_chat":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    # lazy: zrb.builtin.llm.chat builds an LLMChatTask out of pydantic_ai
    from zrb.builtin.llm.deferred import llm_chat

    return llm_chat.resolve()
