"""The `zrb llm chat` task: its declaration, and everything it carries.

The inputs are declared here, and so are the tools, approval policies, response
handlers, presentation features and custom commands the task is given before it
is registered under `llm` and at the command root. The task class itself — turns,
sessions, streaming — is `zrb.llm.orchestration.task.chat.task`'s."""

import sys

from zrb.attr.tpl import Tpl
from zrb.builtin.group import llm_group
from zrb.builtin.llm.chat_flags import apply_launch_flags
from zrb.builtin.llm.chat_tool_policy import (
    approve_if_mv_inside_notes_dir,
    approve_if_path_inside_cwd,
    approve_if_path_inside_notes_dir,
    approve_if_path_inside_skill_or_plugin_dir,
    is_path_inside_active_worktree,
    is_path_inside_notes_outside_memory,
)
from zrb.config.config import CFG
from zrb.context.any_context import AnyContext
from zrb.group.task_diagnostics import mark_builtin_task
from zrb.input.bool_input import BoolInput
from zrb.input.str_input import StrInput
from zrb.llm.capabilities.prompt.manager import PromptManager
from zrb.llm.capabilities.prompt.profile import MINIMAL_PROFILE, active_profile
from zrb.llm.capabilities.skill.manager import skill_manager
from zrb.llm.capabilities.tool.delegate import (
    create_delegate_to_agent_tool,
    create_search_agent_tool,
)
from zrb.llm.capabilities.tool.delegate.background import (
    background_delegation_live_context,
    create_get_delegation_result_tool,
)
from zrb.llm.capabilities.tool.delegate.message import (
    create_send_message_to_subagent_tool,
)
from zrb.llm.capabilities.tool.session_message import (
    create_list_sessions_tool,
    create_send_message_to_session_tool,
)
from zrb.llm.capabilities.tool_call import (
    auto_approve,
    read_file_validation_policy,
    replace_in_file_response_handler,
)
from zrb.llm.capabilities.tool_call.tool_policy.replace_in_file_validation import (
    replace_in_file_validation_policy,
)
from zrb.llm.contracts.shared.session_presentation import register_interactive_runner
from zrb.llm.orchestration.common_tools import apply_common_tools
from zrb.llm.orchestration.custom_command import get_skill_custom_command
from zrb.llm.orchestration.custom_command.goal.command import create_goal_commands
from zrb.llm.orchestration.custom_command.todo.command import create_todo_commands
from zrb.llm.orchestration.custom_command.usage.command import create_usage_commands
from zrb.llm.orchestration.task.chat.task import LLMChatTask
from zrb.llm.presentation.camera import enable_camera
from zrb.llm.presentation.dictation import enable_dictation
from zrb.llm.presentation.emotion import enable_emotion
from zrb.llm.presentation.screenshot import enable_screenshot
from zrb.llm.presentation.speech import enable_speech
from zrb.llm.presentation.typed import enable_typed_input
from zrb.llm.presentation.ui.session import run_interactive_session
from zrb.runner.cli import cli


def _get_message(ctx: AnyContext) -> str:
    """`--message`, else whatever was piped in (`echo "..." | zrb llm chat`)."""
    if ctx.input.message or ctx.is_tty or sys.stdin is None:
        return ctx.input.message
    return sys.stdin.read().strip()


llm_chat = LLMChatTask(
    name="chat",
    description="🤖 Chat with your AI Assistant",
    input=[
        StrInput("message", "Message", allow_empty=True, always_prompt=False),
        StrInput("model", "Model", allow_empty=True, always_prompt=False),
        StrInput(
            "session", "Conversation Session", allow_empty=True, always_prompt=False
        ),
        StrInput(
            "yolo",
            "YOLO Mode (true/false or comma-separated tool names, e.g. Write,Edit)",
            default="",
            allow_empty=True,
            always_prompt=False,
        ),
        StrInput("attach", "Attachments", allow_empty=True, always_prompt=False),
        BoolInput(
            "interactive",
            "Interactive Mode",
            # Without a terminal there is nobody to answer the prompt.
            default=lambda ctx: ctx.is_tty,
            allow_empty=True,
            always_prompt=False,
        ),
        StrInput(
            "sandbox",
            "Sandbox Mode (true/false)",
            allow_empty=True,
            always_prompt=False,
        ),
        StrInput(
            "voice",
            "Voice Preset (off/speak/turns/conversation)",
            allow_empty=True,
            always_prompt=False,
        ),
        StrInput(
            "volume",
            "Speech Volume (0-200)",
            allow_empty=True,
            always_prompt=False,
        ),
        StrInput(
            "thinking",
            "Thinking Level (minimal/low/medium/high/xhigh/max/true/false)",
            allow_empty=True,
            always_prompt=False,
        ),
        StrInput(
            "profile",
            "Prompt Profile (minimal/standard/capable/auto)",
            allow_empty=True,
            always_prompt=False,
        ),
        StrInput(
            "memory",
            "Memory (true/false)",
            allow_empty=True,
            always_prompt=False,
        ),
        StrInput(
            "finish-nudge",
            "Finish Nudge (true/false)",
            allow_empty=True,
            always_prompt=False,
        ),
        StrInput(
            "judge",
            "Shell Judge (on/off/auto-approve)",
            allow_empty=True,
            always_prompt=False,
        ),
    ],
    model=Tpl("{ctx.input.model}"),
    yolo=Tpl("{ctx.input.yolo}"),
    message=lambda ctx: _get_message(ctx),
    conversation_name=Tpl("{ctx.input.session}"),
    attachment=lambda ctx: [
        path.strip() for path in ctx.input.attach.split(",") if path.strip()
    ],
    interactive=Tpl("{ctx.input.interactive}"),
    sandbox=lambda ctx: ctx.input.get("sandbox") or None,
    history_processors=[],
    prompt_manager=PromptManager(
        assistant_name=lambda ctx: CFG.LLM_ASSISTANT_NAME,
    ),
)

# A launch flag reaches `CFG` before the session and its hooks are built.
llm_chat.before_session = apply_launch_flags

# This command is the only one that offers the interactive UI; a chat run any
# other way is one-shot and never asks for it.
register_interactive_runner(run_interactive_session)

# Storage-only: nothing resolves (and `pydantic_ai` does not load) until the
# first agent build.
apply_common_tools(llm_chat)


_PATH_APPROVERS = (
    approve_if_path_inside_cwd,
    is_path_inside_active_worktree,
    approve_if_path_inside_notes_dir,
    approve_if_path_inside_skill_or_plugin_dir,
)


def _create_path_auto_approvals():
    approvals = [
        auto_approve(tool_name, approver)
        for tool_name in ("Read", "LS", "Glob", "Grep")
        for approver in _PATH_APPROVERS
    ]
    # AnalyzeFile stays out of skill and plugin directories.
    approvals += [
        auto_approve("AnalyzeFile", approver) for approver in _PATH_APPROVERS[:3]
    ]
    return approvals


def _tool_factory(tool, defer_loading: bool = True):
    """Wrap a tool and optionally defer loading its schema."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import Tool

    return Tool(tool, defer_loading=defer_loading)


# Delegate tools, main agent only (sub-agents filter on
# `zrb_is_delegate_tool`). The `minimal` profile drops delegation. All four load
# eagerly: `GetDelegationResult` and `SendMessageToSubagent` are the follow-ups
# of `DelegateToAgent`, and a search to reveal them changes the tools block,
# which drops the provider's prefix cache for the whole history.
def _delegate_tool_factory(ctx):
    # Resolved from this run's model: `/model` and the task's `model=` can pick a
    # small model while the global default is capable.
    if active_profile(llm_chat.get_model(ctx)) == MINIMAL_PROFILE:
        return []
    return [
        _tool_factory(create_delegate_to_agent_tool(), defer_loading=False),
        _tool_factory(create_search_agent_tool(), defer_loading=False),
        _tool_factory(create_get_delegation_result_tool(), defer_loading=False),
        _tool_factory(create_send_message_to_subagent_tool(), defer_loading=False),
    ]


llm_chat.append_tool_factory(_delegate_tool_factory)


# Messaging other chat sessions on this machine, main agent only (ADR-0183, ADR-0187):
# the receiving side is the terminal chat's inbox watcher. Eager for the same
# reason as the delegate tools: the feature is on by default, and revealing
# either tool by search rewrites the tools block mid-turn.
def _session_message_tool_factory(ctx):
    if not CFG.LLM_SESSION_MESSAGE_ENABLED:
        return []
    return [
        _tool_factory(create_list_sessions_tool(), defer_loading=False),
        _tool_factory(create_send_message_to_session_tool(), defer_loading=False),
    ]


llm_chat.append_tool_factory(_session_message_tool_factory)

llm_chat.prompt_manager.add_live_context(
    "background_delegations", background_delegation_live_context
)

llm_chat.prepend_response_handler(replace_in_file_response_handler)

# Tool approval policies; sub-agents inherit them via the
# `RunScope`'s tool confirmation.
llm_chat.prepend_tool_policy(
    # bash_safe_command_policy is registered by apply_common_tools, alongside the
    # shell tools it guards.
    replace_in_file_validation_policy,
    read_file_validation_policy,
    *_create_path_auto_approvals(),
    auto_approve("Write", is_path_inside_notes_outside_memory),
    auto_approve("Edit", is_path_inside_notes_outside_memory),
    auto_approve("RM", is_path_inside_notes_outside_memory),
    auto_approve("MV", approve_if_mv_inside_notes_dir),
    auto_approve("WebSearch"),
    auto_approve("WebFetch"),
    auto_approve("ActivateSkill"),
    auto_approve("SearchSkill"),
    # AskUserQuestion auto-approves itself everywhere.
    auto_approve("DelegateToAgent"),
    # Sub-agents' own tool calls still route their approvals to the user.
    auto_approve("SearchAgent"),
    auto_approve("GetDelegationResult"),
    auto_approve("EnterPlanMode"),
    # ExitPlanMode is absent: PLAN_MODE_POLICY asks, so the user approves the
    # plan. MonitorProcess only polls/waits; kill still asks, and starting a
    # background command goes through Shell's policy.
    auto_approve("MonitorProcess"),
    auto_approve("LspFindDefinition"),
    auto_approve("LspFindReferences"),
    auto_approve("LspGetDiagnostics"),
    auto_approve("LspGetDocumentSymbols"),
    auto_approve("LspGetWorkspaceSymbols"),
    auto_approve("LspGetHoverInfo"),
    auto_approve("LspListServers"),
    auto_approve("TodoWrite"),
    auto_approve("TodoRead"),
    # LspRenameSymbol is absent: dry_run=False edits files.
    auto_approve("ListWorktrees"),
)

# Each reads its settings when a session starts, so zrb_init.py may change
# them after this import.
enable_camera(llm_chat)
enable_screenshot(llm_chat)
enable_dictation(llm_chat)
enable_speech(llm_chat)
enable_emotion(llm_chat)
enable_typed_input(llm_chat)

llm_chat.append_custom_command(get_skill_custom_command(skill_manager))
llm_chat.append_custom_command(create_usage_commands)
llm_chat.append_custom_command(create_goal_commands)
llm_chat.append_custom_command(create_todo_commands)

# `zrb.builtin` registers a `LazyTask` stand-in for this task, and the snapshot
# `zrb/__main__.py` takes at import time holds the stand-in's identity.
mark_builtin_task(llm_chat)
llm_group.add_task(llm_chat)
cli.add_task(llm_chat)
