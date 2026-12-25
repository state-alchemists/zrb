"""`docs/llm/plugin-api.md` names every export a plugin can import.

A name in a facade's `__all__` is a promise; a plugin author finds it in the
page or does not find it at all. The page is the reference for the surface, so
a name added to `zrb.plugin`, `zrb.plugin.ui` or `zrb.plugin.media` without a
word in it fails here, in the diff that added it.
"""

import re
from pathlib import Path

import pytest

import zrb.plugin
import zrb.plugin.media
import zrb.plugin.ui

PAGE = Path(__file__).parents[2] / "docs" / "llm" / "plugin-api.md"
FACADES = [zrb.plugin, zrb.plugin.ui, zrb.plugin.media]


def _mentions(text: str, name: str) -> bool:
    """Whether *name* appears as a whole word, not inside a longer identifier."""
    return re.search(rf"(?<![\w.]){re.escape(name)}(?!\w)", text) is not None


def test_the_page_exists():
    assert PAGE.is_file()


@pytest.mark.parametrize("facade", FACADES, ids=lambda module: module.__name__)
def test_every_exported_name_is_documented(facade):
    text = PAGE.read_text(encoding="utf-8")

    missing = [name for name in facade.__all__ if not _mentions(text, name)]

    assert not missing, (
        f"docs/llm/plugin-api.md does not mention {missing}, exported by "
        f"{facade.__name__}. Add them to the page in the same change."
    )


def test_the_name_matcher_wants_a_whole_word():
    assert _mentions("use `tag(fn)` here", "tag")
    assert not _mentions("a stage of the run", "tag")
    assert not _mentions("zrb.llm.tagger", "tag")
