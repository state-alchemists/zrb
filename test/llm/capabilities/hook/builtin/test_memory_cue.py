"""Recall by name at tool time: a call that touches a stored name gets the claim.

The prompt cue fires on what the user said. This one fires on what a tool did —
the path it opened, the command it ran — because the name a session stored is the
name a later session types into a call.
"""

import threading

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_cue import (
    _MAX_TOUCHED_CHARS,
    CUE_LIMIT,
    create_cue_hook,
    create_cue_hook_config,
    cue_text,
    register_cue_hook,
    touched_text,
)
from zrb.llm.capabilities.hook.contracts.interface import HookContext
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager.manager import HookManager
from zrb.llm.capabilities.prompt.memory_context import (
    note_claims_shown,
    render_memory_block,
    shown_claim_ids,
)
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import Fact
from zrb.llm.contracts.memory.search import RESULT_CONTRACT
from zrb.llm.engine.agent.run.hook_result_extractor import extract_additional_context


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def _save(**fields):
    fields.setdefault("kind", "fact")
    fields.setdefault("status", "active")
    fields.setdefault("updated", "2026-11-10T04:00:00")
    fields.setdefault("source", "user")
    store.save_fact(Fact(**fields))


def _special_dirs():
    _save(
        id="special-dirs",
        claim="Two directories are special.",
        cues=("alpha", "beta"),
        closed_set=True,
    )


def test_a_call_that_touches_a_stored_name_recalls_its_claim(store_dir):
    _special_dirs()

    text = cue_text({"path": "/work/alpha/settings.py"})

    assert "special-dirs" in text
    assert "Two directories are special" in text
    # A recalled claim is a prompt as much as a tool result is: it says so.
    assert RESULT_CONTRACT in text


def test_a_command_touching_a_stored_name_recalls_too(store_dir):
    _save(
        id="deploy-key",
        claim="Deploys use the staging key.",
        cues=("staging_ed25519",),
    )

    assert "deploy-key" in cue_text({"command": "ssh -i ~/.ssh/staging_ed25519 host"})


def test_a_search_pattern_names_the_file_the_call_looks_for(store_dir):
    """`SearchFiles` selects files by `file_pattern`: the name it takes is touched."""
    _save(id="config-yaml", claim="The config names its owner.", cues=("config.yaml",))

    assert "config-yaml" in cue_text({"path": ".", "file_pattern": "config.yaml"})


def test_a_call_that_touches_no_stored_name_recalls_nothing(store_dir):
    _special_dirs()

    assert cue_text({"path": "/work/gamma/settings.py"}) == ""


def test_a_fact_with_no_cue_never_fires(store_dir):
    """The claim's own words are not a name; that is what the prompt cue is for."""
    _save(id="staging-ssh-port", claim="Staging SSH is on port 2222.")

    assert cue_text({"command": "ssh staging"}) == ""


def test_a_cue_matches_a_word_and_not_a_slice_of_one(store_dir):
    _save(id="api-note", claim="A claim.", cues=("api",))

    assert cue_text({"path": "/work/capital/report.md"}) == ""


def test_a_claim_the_block_already_shows_is_not_repeated(store_dir):
    _save(
        id="special-dirs",
        claim="Two directories are special.",
        cues=("alpha",),
        closed_set=True,
        pin=True,
    )
    render_memory_block()
    assert "special-dirs" in shown_claim_ids()

    assert cue_text({"path": "/work/alpha/settings.py"}) == ""


def test_a_shown_claim_does_not_hide_the_one_behind_it(store_dir):
    """Ten claims already given must not spend the cue's window and hide the next."""
    for index in range(10):
        _save(
            id=f"shown-{index:02d}",
            claim=f"Shown claim {index}.",
            cues=("alpha",),
        )
    _save(id="zzz-eleventh", claim="The eleventh claim.", cues=("alpha",))
    note_claims_shown([f"shown-{index:02d}" for index in range(10)])

    text = cue_text({"path": "/work/alpha/settings.py"})

    assert "zzz-eleventh" in text
    assert "shown-00" not in text


def test_the_matched_text_stays_within_its_budget():
    """Four naming arguments: one call spends one budget, whatever it carries."""
    arguments: dict[str, object] = {
        "path": "x" * 500,
        "pattern": "x" * 500,
        "command": "x" * 500,
        "url": "x" * 500,
    }

    text = touched_text(arguments)

    assert len(text) <= _MAX_TOUCHED_CHARS
    assert "x" * 500 in text


def test_two_parallel_calls_recall_a_claim_once(store_dir):
    """A model may emit parallel calls: one claim is said once, not twice."""
    _special_dirs()
    barrier = threading.Barrier(2)
    results: list[str] = []

    def call() -> None:
        barrier.wait()
        results.append(cue_text({"path": "/work/alpha/settings.py"}))

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(1 for text in results if "special-dirs" in text) == 1


def test_a_written_body_does_not_recall_the_name_it_mentions(store_dir):
    """A file's content is what the call carries, not a thing it touched."""
    _special_dirs()

    assert cue_text({"path": "/work/gamma.py", "content": "alpha is here"}) == ""
    assert (
        cue_text({"path": "/work/gamma.py", "old_text": "alpha", "new_text": "beta"})
        == ""
    )
    # The path is still what the call touched, so a cue in it still fires.
    assert cue_text({"path": "/work/alpha/settings.py", "content": "gamma"}) != ""


def test_a_cue_is_recorded_so_the_next_call_does_not_repeat_it(store_dir):
    _special_dirs()
    render_memory_block()

    assert cue_text({"path": "/work/alpha/settings.py"}) != ""
    assert "special-dirs" in shown_claim_ids()
    assert cue_text({"path": "/work/alpha/settings.py"}) == ""


def test_at_most_two_claims_ride_along(store_dir):
    for index in range(5):
        _save(id=f"alpha-note-{index}", claim="A note.", cues=("alpha",))

    text = cue_text({"path": "/work/alpha/settings.py"})

    assert text.count("facts/alpha-note-") == CUE_LIMIT


def test_memory_off_recalls_nothing(store_dir, monkeypatch):
    _special_dirs()
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", False, raising=False)

    assert cue_text({"path": "/work/alpha/settings.py"}) == ""


def test_a_nested_argument_is_read_one_level_deep():
    text = touched_text({"paths": ["/work/alpha", "/work/beta"]})

    assert "/work/alpha" in text
    assert "/work/beta" in text


@pytest.mark.asyncio
async def test_a_nested_run_does_not_spend_the_conversations_claim(store_dir):
    """A sub-agent's or the reviewer's tool call is not the turn the block was for."""
    _special_dirs()

    result = await create_cue_hook()(
        HookContext(
            event=HookEvent.POST_TOOL_USE,
            event_data={"nested_run": True},
            tool_name="read_file",
            tool_input={"path": "/work/alpha/settings.py"},
        )
    )

    assert result.modifications == {}
    assert "special-dirs" not in shown_claim_ids()


@pytest.mark.asyncio
async def test_a_memory_write_does_not_echo_the_claim_it_stored(store_dir):
    """The names a write carries are its own argument; the result says it wrote."""
    _special_dirs()

    result = await create_cue_hook()(
        HookContext(
            event=HookEvent.POST_TOOL_USE,
            event_data={},
            tool_name="Remember",
            tool_input={
                "id": "special-dirs",
                "claim": "Two directories are special.",
                "cues": ["alpha", "beta"],
            },
        )
    )

    assert result.modifications == {}


@pytest.mark.asyncio
async def test_the_hook_hands_the_recall_over_as_additional_context(store_dir):
    _special_dirs()

    result = await create_cue_hook()(
        HookContext(
            event=HookEvent.POST_TOOL_USE,
            event_data={},
            tool_name="read_file",
            tool_input={"path": "/work/alpha/settings.py"},
        )
    )

    assert "Two directories are special" in str(
        result.modifications["additionalContext"]
    )


@pytest.mark.asyncio
async def test_the_hook_reads_the_store_off_the_chat_loop(store_dir, monkeypatch):
    loop_thread = threading.get_ident()
    seen: list[int] = []
    monkeypatch.setattr(
        "zrb.llm.capabilities.hook.builtin.memory_cue.cue_text",
        lambda tool_input: seen.append(threading.get_ident()) or "",
    )

    await create_cue_hook()(
        HookContext(
            event=HookEvent.POST_TOOL_USE,
            event_data={},
            tool_name="read_file",
            tool_input={"path": "/work/alpha/settings.py"},
        )
    )

    assert seen and seen[0] != loop_thread


@pytest.mark.asyncio
async def test_a_call_with_nothing_to_recall_adds_nothing(store_dir):
    result = await create_cue_hook()(
        HookContext(
            event=HookEvent.POST_TOOL_USE,
            event_data={},
            tool_name="read_file",
            tool_input={"path": "/work/gamma/settings.py"},
        )
    )

    assert result.modifications == {}


@pytest.mark.asyncio
async def test_the_context_reaches_the_result_through_the_manager(store_dir):
    """A hook that runs and loses its answer is worse than none: it marked it shown."""
    _special_dirs()
    manager = HookManager()
    register_cue_hook(manager)

    results = await manager.execute_hooks(
        HookEvent.POST_TOOL_USE,
        {},
        tool_name="read_file",
        tool_input={"path": "/work/alpha/settings.py"},
    )

    assert "Two directories are special" in (extract_additional_context(results) or "")


def test_the_cue_hook_runs_on_a_completed_tool_call():
    config = create_cue_hook_config()

    assert config.name == "memory-cue"
    assert config.events == [HookEvent.POST_TOOL_USE]
    assert config.is_async is False
    assert config.timeout is None


@pytest.mark.asyncio
async def test_pre_tool_guard_pauses_once_on_mutating_closed_set_cue_then_allows_retry(
    store_dir,
):
    from zrb.llm.capabilities.hook.builtin.memory_cue import (
        CUE_GUARD_NAME,
        create_cue_guard_hook,
        create_cue_guard_hook_config,
    )

    _special_dirs()
    config = create_cue_guard_hook_config()
    assert config.name == CUE_GUARD_NAME
    assert config.events == [HookEvent.PRE_TOOL_USE]

    guard = create_cue_guard_hook()
    ctx = HookContext(
        event=HookEvent.PRE_TOOL_USE,
        event_data={},
        tool_name="Edit",
        tool_input={"path": "/work/alpha/settings.py"},
    )
    first = await guard(ctx)
    assert first.modifications.get("permissionDecision") == "deny"
    assert "Two directories are special" in str(
        first.modifications.get("permissionDecisionReason", "")
    )

    retry = await guard(ctx)
    assert retry.modifications == {}


@pytest.mark.asyncio
async def test_pre_tool_guard_ignores_read_only_tools_and_non_closed_set_and_nested(
    store_dir, monkeypatch
):
    from zrb.llm.capabilities.hook.builtin.memory_cue import create_cue_guard_hook
    from zrb.llm.contracts.memory import store
    from zrb.llm.contracts.memory.model import Fact

    _special_dirs()
    store.save_fact(
        Fact(
            id="plain-cue",
            claim="Beta note without closed_set.",
            cues=("delta",),
            closed_set=False,
        )
    )
    guard = create_cue_guard_hook()

    # Read-only tool never pauses.
    read_res = await guard(
        HookContext(
            event=HookEvent.PRE_TOOL_USE,
            event_data={},
            tool_name="Read",
            tool_input={"path": "/work/alpha/settings.py"},
        )
    )
    assert read_res.modifications == {}

    # Non-closed_set cue never pauses on PreToolUse.
    non_closed_res = await guard(
        HookContext(
            event=HookEvent.PRE_TOOL_USE,
            event_data={},
            tool_name="Edit",
            tool_input={"path": "/work/delta/settings.py"},
        )
    )
    assert non_closed_res.modifications == {}

    # Nested subagent/hook call never pauses.
    nested_res = await guard(
        HookContext(
            event=HookEvent.PRE_TOOL_USE,
            event_data={"nested_run": True},
            tool_name="Shell",
            tool_input={"command": "rm -rf /work/alpha"},
        )
    )
    assert nested_res.modifications == {}

    # Toggle off disables the guard.
    monkeypatch.setattr(CFG, "LLM_MEMORY_TOOL_GUARD_ENABLED", False, raising=False)
    off_res = await guard(
        HookContext(
            event=HookEvent.PRE_TOOL_USE,
            event_data={},
            tool_name="Write",
            tool_input={"path": "/work/alpha/new.py"},
        )
    )
    assert off_res.modifications == {}


@pytest.mark.asyncio
async def test_pre_tool_guard_covers_lsp_rename_non_dry_run_and_worktree_tools(
    store_dir,
):
    from zrb.llm.capabilities.hook.builtin.memory_cue import create_cue_guard_hook

    _special_dirs()
    guard = create_cue_guard_hook()

    # LspRenameSymbol dry_run=True (and default omitted) is read-only and never pauses.
    dry_res = await guard(
        HookContext(
            event=HookEvent.PRE_TOOL_USE,
            event_data={},
            tool_name="LspRenameSymbol",
            tool_input={"file_path": "/work/alpha/app.py", "dry_run": True},
        )
    )
    assert dry_res.modifications == {}

    # LspRenameSymbol dry_run=False mutates the workspace and pauses once.
    live_ctx = HookContext(
        event=HookEvent.PRE_TOOL_USE,
        event_data={},
        tool_name="LspRenameSymbol",
        tool_input={"file_path": "/work/alpha/app.py", "dry_run": False},
    )
    first = await guard(live_ctx)
    assert first.modifications.get("permissionDecision") == "deny"
    assert "Two directories are special" in str(
        first.modifications.get("permissionDecisionReason", "")
    )
    assert (await guard(live_ctx)).modifications == {}
