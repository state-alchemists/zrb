"""The page transport is registered for the whole process, so every test under
`presentation` runs with none of its own.

A registration outlives the test that made it, and the next test in the same
worker would read the page it registered. Clearing it before and after is what
keeps one file's fake page out of the next file's `None`.
"""

import pytest

from zrb.llm.presentation.page_transport import use_page_transport


@pytest.fixture(autouse=True)
def _no_page_transport_of_your_own():
    use_page_transport(None)
    yield
    use_page_transport(None)
