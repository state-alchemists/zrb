"""The any_ui package re-exports the aggregate and its roles."""

import zrb.llm.presentation.ui.any_ui as any_ui
from zrb.llm.presentation.ui.any_ui.display import AnyUIDisplay
from zrb.llm.presentation.ui.any_ui.session import AnyUISession
from zrb.llm.presentation.ui.any_ui.tools import AnyUITools


def test_the_package_reexports_the_roles_that_travel_with_the_aggregate():
    assert any_ui.AnyUIDisplay is AnyUIDisplay
    assert any_ui.AnyUISession is AnyUISession
    assert any_ui.AnyUITools is AnyUITools


def test_the_package_reexports_the_roles_that_live_below_it():
    assert any_ui.AnyUIInput is not None
    assert any_ui.AnyUIPicker is not None
