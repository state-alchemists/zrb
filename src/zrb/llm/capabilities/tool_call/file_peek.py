"""When an approval-time check may open a file the call names.

A tool policy or an argument formatter runs before the call reaches
`sandbox_gate`, so a check that opens the file itself would answer for a path
the sandbox is about to refuse: "old_text not found", "file not found" or a diff
is an oracle on a credential file the model may not read. A check asks
`is_peek_blocked` first and, when it is `True`, steps aside; the gate then
gives the refusal. `MAX_PEEK_FILE_BYTES` keeps those same checks from loading a
huge file into memory just to preview an edit.
"""

from __future__ import annotations

from zrb.llm.capabilities.sandbox import (
    check_read,
    check_write,
    get_effective_sandbox_policy,
)

#: The largest file an approval-time check reads whole.
MAX_PEEK_FILE_BYTES = 10 * 1024 * 1024


def is_peek_blocked(abs_path: str, *, write: bool = False) -> bool:
    """Whether the sandbox forbids *abs_path*, so no check may look inside it.

    *write* is for a call that also writes the file (`Edit`, `Write`): a path it
    may read but not write is blocked as well.
    """
    policy = get_effective_sandbox_policy()
    if not policy.enabled:
        return False
    if check_read(abs_path, policy) is not None:
        return True
    return write and check_write(abs_path, policy) is not None
