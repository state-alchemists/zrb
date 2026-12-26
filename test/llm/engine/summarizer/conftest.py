"""A compaction forks the conversation's last request; most tests here are about
what happens to the summary once it is written, so `forked_summary` (in
`test/llm/conftest.py`) stands in for the fork. `test_summary_fork.py` opts out
and exercises the real fork against a fake endpoint.
"""

import pytest

#: The opt-out: a test file that records real requests and forks them.
_REAL_FORK_FILES = {"test_summary_fork.py", "test_summary_fork_pruned.py"}


@pytest.fixture(autouse=True)
def _stand_in_for_the_fork(request):
    if request.node.path.name not in _REAL_FORK_FILES:
        request.getfixturevalue("forked_summary")
