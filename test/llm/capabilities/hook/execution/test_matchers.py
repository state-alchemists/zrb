import json
from unittest.mock import MagicMock, patch

import pytest

from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager


def _create_mock_cfg():
    "Create mock config for tests."
    mock_cfg = MagicMock()
    mock_cfg.ROOT_GROUP_NAME = "zrb"
    mock_cfg.LLM_PLUGIN_DIRS = []
    mock_cfg.HOOKS_DIRS = []
    return mock_cfg


@pytest.fixture
def hook_manager():
    mock_cfg = _create_mock_cfg()
    with patch("zrb.llm.capabilities.hook.manager.execution.CFG", mock_cfg):
        return HookManager(search_dirs=[])


async def check_match(tmp_path, matchers, context_data):
    "Helper to verify if matchers work using public scan + execute_hooks."
    hook_dir = tmp_path / "hooks"
    if hook_dir.exists():
        import shutil

        shutil.rmtree(hook_dir)
    hook_dir.mkdir()

    hook_file = hook_dir / "test.json"
    hook_content = [
        {
            "name": "test-hook",
            "events": ["SessionStart"],
            "type": "command",
            "config": {"command": "echo matched"},
            "matchers": matchers,
        }
    ]
    with open(hook_file, "w") as f:
        json.dump(hook_content, f)

    mock_cfg = _create_mock_cfg()
    with patch("zrb.llm.capabilities.hook.manager.execution.CFG", mock_cfg):
        manager = HookManager(search_dirs=[])
        manager.scan(search_dirs=[str(hook_dir)])

        data_to_pass = context_data.copy()
        event_data = data_to_pass.pop("event_data", None)

        results = await manager.execute_hooks(
            HookEvent.SESSION_START, event_data, **data_to_pass
        )

        for result in results:
            if result.message != "Skipped due to matchers":
                return True
    return False


@pytest.mark.asyncio
async def test_evaluate_matchers_equals(tmp_path):

    matchers = [{"field": "event_data.tool", "operator": "equals", "value": "bash"}]
    assert (
        await check_match(tmp_path, matchers, {"event_data": {"tool": "bash"}}) is True
    )

    matchers = [{"field": "event_data.tool", "operator": "equals", "value": "python"}]
    assert (
        await check_match(tmp_path, matchers, {"event_data": {"tool": "bash"}}) is False
    )


def test_session_end_matcher_field_is_source():
    "SessionEnd gains Claude-compatible matcher support, filtering on `source`."
    from zrb.llm.capabilities.hook.contracts.types import HookEvent
    from zrb.llm.capabilities.hook.execution.matcher import CLAUDE_EVENT_MATCHER_FIELDS

    assert CLAUDE_EVENT_MATCHER_FIELDS[HookEvent.SESSION_END] == "source"


def test_notification_matcher_field_is_notification_type():
    "Claude matches Notification hooks on `notification_type` (e.g."
    from zrb.llm.capabilities.hook.contracts.types import HookEvent
    from zrb.llm.capabilities.hook.execution.matcher import CLAUDE_EVENT_MATCHER_FIELDS

    assert CLAUDE_EVENT_MATCHER_FIELDS[HookEvent.NOTIFICATION] == "notification_type"


@pytest.mark.asyncio
async def test_evaluate_matchers_source_field(tmp_path):
    "A matcher on the `source` field (used by SessionStart/SessionEnd) selects"
    matchers = [{"field": "source", "operator": "equals", "value": "other"}]
    assert await check_match(tmp_path, matchers, {"source": "other"}) is True
    assert await check_match(tmp_path, matchers, {"source": "logout"}) is False


@pytest.mark.asyncio
async def test_evaluate_matchers_not_equals(tmp_path):

    matchers = [
        {"field": "event_data.tool", "operator": "not_equals", "value": "python"}
    ]
    assert (
        await check_match(tmp_path, matchers, {"event_data": {"tool": "bash"}}) is True
    )

    matchers = [{"field": "event_data.tool", "operator": "not_equals", "value": "bash"}]
    assert (
        await check_match(tmp_path, matchers, {"event_data": {"tool": "bash"}}) is False
    )


@pytest.mark.asyncio
async def test_evaluate_matchers_contains(tmp_path):

    matchers = [{"field": "prompt", "operator": "contains", "value": "world"}]
    assert await check_match(tmp_path, matchers, {"prompt": "hello world"}) is True

    matchers = [{"field": "prompt", "operator": "contains", "value": "mars"}]
    assert await check_match(tmp_path, matchers, {"prompt": "hello world"}) is False


@pytest.mark.asyncio
async def test_evaluate_matchers_starts_with(tmp_path):

    matchers = [{"field": "prompt", "operator": "starts_with", "value": "hello"}]
    assert await check_match(tmp_path, matchers, {"prompt": "hello world"}) is True

    matchers = [{"field": "prompt", "operator": "starts_with", "value": "world"}]
    assert await check_match(tmp_path, matchers, {"prompt": "hello world"}) is False


@pytest.mark.asyncio
async def test_evaluate_matchers_ends_with(tmp_path):

    matchers = [{"field": "prompt", "operator": "ends_with", "value": "world"}]
    assert await check_match(tmp_path, matchers, {"prompt": "hello world"}) is True

    matchers = [{"field": "prompt", "operator": "ends_with", "value": "hello"}]
    assert await check_match(tmp_path, matchers, {"prompt": "hello world"}) is False


@pytest.mark.asyncio
async def test_evaluate_matchers_regex(tmp_path):

    matchers = [
        {"field": "prompt", "operator": "regex", "value": "error: .* not found"}
    ]
    assert (
        await check_match(tmp_path, matchers, {"prompt": "error: file not found"})
        is True
    )

    matchers = [{"field": "prompt", "operator": "regex", "value": "^success"}]
    assert (
        await check_match(tmp_path, matchers, {"prompt": "error: file not found"})
        is False
    )


@pytest.mark.asyncio
async def test_evaluate_matchers_glob(tmp_path):

    matchers = [{"field": "tool_name", "operator": "glob", "value": "*.py"}]
    assert await check_match(tmp_path, matchers, {"tool_name": "script.py"}) is True

    matchers = [{"field": "tool_name", "operator": "glob", "value": "*.js"}]
    assert await check_match(tmp_path, matchers, {"tool_name": "script.py"}) is False


@pytest.mark.asyncio
async def test_evaluate_matchers_case_sensitivity(tmp_path):

    matchers = [
        {
            "field": "prompt",
            "operator": "equals",
            "value": "hello world",
            "case_sensitive": False,
        }
    ]
    assert await check_match(tmp_path, matchers, {"prompt": "Hello World"}) is True

    matchers = [
        {
            "field": "prompt",
            "operator": "equals",
            "value": "hello world",
            "case_sensitive": True,
        }
    ]
    assert await check_match(tmp_path, matchers, {"prompt": "Hello World"}) is False


@pytest.mark.asyncio
async def test_evaluate_matchers_nested_field_missing(tmp_path):

    matchers = [
        {"field": "event_data.missing_key", "operator": "equals", "value": "value"}
    ]
    assert await check_match(tmp_path, matchers, {"event_data": {}}) is False


@pytest.mark.asyncio
async def test_tool_name_alias_claude_name_matches_zrb_tool(tmp_path):
    "A Claude-style matcher keyed on the Claude tool name fires on the zrb tool"
    bash_matcher = [{"field": "tool_name", "operator": "equals", "value": "Bash"}]
    assert await check_match(tmp_path, bash_matcher, {"tool_name": "Shell"}) is True

    task_matcher = [{"field": "tool_name", "operator": "equals", "value": "Task"}]
    assert (
        await check_match(tmp_path, task_matcher, {"tool_name": "DelegateToAgent"})
        is True
    )


@pytest.mark.asyncio
async def test_tool_name_alias_does_not_overmatch(tmp_path):
    "The alias only adds the mapped Claude name(s); an unrelated tool name is"
    bash_matcher = [{"field": "tool_name", "operator": "equals", "value": "Bash"}]
    assert await check_match(tmp_path, bash_matcher, {"tool_name": "Read"}) is False

    assert await check_match(tmp_path, bash_matcher, {"tool_name": "Bash"}) is True


@pytest.mark.asyncio
async def test_tool_name_alias_ignored_for_not_equals(tmp_path):
    "NOT_EQUALS is an exclusion filter, so the alias is not expanded: excluding"
    matcher = [{"field": "tool_name", "operator": "not_equals", "value": "Bash"}]

    assert await check_match(tmp_path, matcher, {"tool_name": "Shell"}) is True
    assert await check_match(tmp_path, matcher, {"tool_name": "Bash"}) is False


@pytest.mark.asyncio
async def test_evaluate_matchers_multiple(tmp_path):

    matchers = [
        {"field": "tool_name", "operator": "equals", "value": "bash"},
        {"field": "prompt", "operator": "contains", "value": "rm"},
    ]
    assert (
        await check_match(tmp_path, matchers, {"tool_name": "bash", "prompt": "rm -rf"})
        is True
    )

    matchers = [
        {"field": "tool_name", "operator": "equals", "value": "bash"},
        {"field": "prompt", "operator": "contains", "value": "safe_command"},
    ]
    assert (
        await check_match(tmp_path, matchers, {"tool_name": "bash", "prompt": "rm -rf"})
        is False
    )


class TestHookEventFromClaudeString:
    "Tests for HookEvent.from_claude_string class method."

    def test_exact_match(self):
        "Test direct enum value lookup."
        from zrb.llm.capabilities.hook.contracts.types import HookEvent

        result = HookEvent.from_claude_string("SessionStart")
        assert result == HookEvent.SESSION_START

    def test_case_insensitive_fallback(self):
        "Test case-insensitive fallback when exact match fails."
        from zrb.llm.capabilities.hook.contracts.types import HookEvent

        result = HookEvent.from_claude_string("SESSIONSTART")
        assert result == HookEvent.SESSION_START

    def test_unknown_value_raises(self):
        "Test that unknown values raise ValueError."
        from zrb.llm.capabilities.hook.contracts.types import HookEvent

        with pytest.raises(ValueError, match="Unknown hook event"):
            HookEvent.from_claude_string("NonExistentEvent")


class TestMatcherOperatorFromClaudePattern:
    "Tests for MatcherOperator.from_claude_pattern class method."

    def test_wildcard_returns_glob(self):
        "Test that '*' returns GLOB."
        from zrb.llm.capabilities.hook.contracts.types import MatcherOperator

        assert MatcherOperator.from_claude_pattern("*") == MatcherOperator.GLOB

    def test_empty_string_returns_glob(self):
        "Test that empty string returns GLOB."
        from zrb.llm.capabilities.hook.contracts.types import MatcherOperator

        assert MatcherOperator.from_claude_pattern("") == MatcherOperator.GLOB

    def test_glob_pattern_returns_glob(self):
        "Test that patterns with wildcards return GLOB."
        from zrb.llm.capabilities.hook.contracts.types import MatcherOperator

        assert MatcherOperator.from_claude_pattern("*.py") == MatcherOperator.GLOB
        assert MatcherOperator.from_claude_pattern("file?.txt") == MatcherOperator.GLOB

    def test_regex_pattern_with_anchor_returns_regex(self):
        "Test that anchored patterns return REGEX."
        from zrb.llm.capabilities.hook.contracts.types import MatcherOperator

        assert MatcherOperator.from_claude_pattern("^start") == MatcherOperator.REGEX
        assert MatcherOperator.from_claude_pattern("end$") == MatcherOperator.REGEX

    def test_dot_star_in_pattern_returns_glob_due_to_star(self):
        "Test that patterns with '.*' return GLOB (star is checked first)."
        from zrb.llm.capabilities.hook.contracts.types import MatcherOperator

        assert MatcherOperator.from_claude_pattern("foo.*bar") == MatcherOperator.GLOB

    def test_plain_string_returns_equals(self):
        "Test that plain strings return EQUALS."
        from zrb.llm.capabilities.hook.contracts.types import MatcherOperator

        assert MatcherOperator.from_claude_pattern("bash") == MatcherOperator.EQUALS
        assert (
            MatcherOperator.from_claude_pattern("exact_match") == MatcherOperator.EQUALS
        )
