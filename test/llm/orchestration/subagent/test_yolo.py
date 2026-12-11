from unittest.mock import MagicMock, patch

import pytest

from zrb.llm.orchestration.subagent.yolo import create_yolo_inheritance_checker


def test_yolo_inheritance_current_yolo_true():
    with patch(
        "zrb.llm.contracts.shared.agent_state.get_current_yolo", return_value=True
    ):
        checker = create_yolo_inheritance_checker()
        assert checker() is True


def test_yolo_inheritance_via_ui_yolo():
    with (
        patch(
            "zrb.llm.contracts.shared.agent_state.get_current_yolo", return_value=False
        ),
        patch("zrb.llm.contracts.shared.agent_state.get_current_ui") as mock_get_ui,
    ):

        mock_ui = MagicMock()
        mock_ui.input = mock_ui.tools = mock_ui
        mock_ui.yolo = True
        mock_get_ui.return_value = mock_ui

        checker = create_yolo_inheritance_checker()
        assert checker() is True


def test_yolo_inheritance_via_ui_yolo_false():
    with (
        patch(
            "zrb.llm.contracts.shared.agent_state.get_current_yolo", return_value=False
        ),
        patch("zrb.llm.contracts.shared.agent_state.get_current_ui") as mock_get_ui,
    ):

        mock_ui = MagicMock()
        mock_ui.input = mock_ui.tools = mock_ui
        mock_ui.yolo = False
        mock_get_ui.return_value = mock_ui

        checker = create_yolo_inheritance_checker()
        assert checker() is False


def test_yolo_inheritance_default_false():
    with (
        patch(
            "zrb.llm.contracts.shared.agent_state.get_current_yolo", return_value=False
        ),
        patch("zrb.llm.contracts.shared.agent_state.get_current_ui", return_value=None),
    ):

        checker = create_yolo_inheritance_checker()
        assert checker() is False


def test_yolo_inheritance_ui_exception():
    with (
        patch(
            "zrb.llm.contracts.shared.agent_state.get_current_yolo", return_value=False
        ),
        patch(
            "zrb.llm.contracts.shared.agent_state.get_current_ui",
            side_effect=Exception("error"),
        ),
    ):

        checker = create_yolo_inheritance_checker()
        assert checker() is False


def test_yolo_inheritance_frozenset_matches_tool():
    """Selective YOLO: tool name in frozenset → auto-approved."""
    with patch(
        "zrb.llm.contracts.shared.agent_state.get_current_yolo",
        return_value=frozenset({"Read", "Write"}),
    ):
        checker = create_yolo_inheritance_checker()
        mock_tool = type("Tool", (), {"name": "Read"})()
        assert checker(mock_tool) is True


def test_yolo_inheritance_frozenset_no_match():
    """Selective YOLO: tool name NOT in frozenset → not auto-approved."""
    with patch(
        "zrb.llm.contracts.shared.agent_state.get_current_yolo",
        return_value=frozenset({"Read", "Write"}),
    ):
        checker = create_yolo_inheritance_checker()
        mock_tool = type("Tool", (), {"name": "Bash"})()
        assert checker(mock_tool) is False


def test_yolo_inheritance_frozenset_no_tool_def():
    """Selective YOLO with no tool_def → False (can't determine tool name)."""
    with patch(
        "zrb.llm.contracts.shared.agent_state.get_current_yolo",
        return_value=frozenset({"Read"}),
    ):
        checker = create_yolo_inheritance_checker()
        assert checker() is False


def test_yolo_inheritance_frozenset_is_definitive_over_ui():
    """Selective YOLO is definitive: a tool absent from the frozenset is NOT
    auto-approved even when the UI's `yolo` is truthy. A non-empty frozenset is
    itself truthy, so falling through to the UI would auto-approve tools the
    selection never listed."""
    with (
        patch(
            "zrb.llm.contracts.shared.agent_state.get_current_yolo",
            return_value=frozenset({"Write"}),
        ),
        patch("zrb.llm.contracts.shared.agent_state.get_current_ui") as mock_get_ui,
    ):
        mock_ui = type("UI", (), {"yolo": True})()
        mock_get_ui.return_value = mock_ui
        checker = create_yolo_inheritance_checker()
        mock_tool = type("Tool", (), {"name": "Read"})()
        assert checker(mock_tool) is False


def test_yolo_inheritance_reads_the_policy_capability_from_the_registry():
    """The policy can key a rule by capability, so the checker reads the
    registered name → capability map the same way the cascade does."""
    from zrb.llm.capabilities.permission import Capability, PermissionPolicy, Rule
    from zrb.llm.engine.agent.run.tool_capabilities import register_tool_capabilities

    policy = PermissionPolicy((Rule(Capability.EDIT.value, "deny"),))
    register_tool_capabilities({"Write": Capability.EDIT})
    with (
        patch(
            "zrb.llm.engine.agent.run.skip_approval.get_effective_policy",
            return_value=policy,
        ),
        patch(
            "zrb.llm.contracts.shared.agent_state.get_current_yolo",
            return_value=False,
        ),
    ):
        checker = create_yolo_inheritance_checker()
        mock_tool = type("Tool", (), {"name": "Write"})()
        assert checker(mock_tool, {"path": "notes.txt"}) is True
