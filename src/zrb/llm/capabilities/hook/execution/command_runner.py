"""Subprocess environment, stdin encoding, and exit-code interpretation for command hooks."""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import threading

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.schema import CommandHookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.execution.process_kill import (
    kill_process_tree,
    read_process_group,
    reap_killed_process,
)

# Events for which plain command stdout is injected as additionalContext.
_STDOUT_CONTEXT_EVENTS = frozenset(
    {HookEvent.SESSION_START, HookEvent.USER_PROMPT_SUBMIT}
)

# Per-value cap for injected CLAUDE_* env vars to stay well below OS ARG_MAX.
_MAX_HOOK_ENV_BYTES = 16384

_ENV_CONTEXT_FIELDS = (
    "tool_name",
    "tool_input",
    "error",
    "prompt",
    "command_name",
    "command_args",
    "command_handled",
    "message",
    "title",
    "notification_type",
    "last_assistant_message",
    "agent_id",
    "teammate_name",
    "task_id",
    "emotion",
    "emotion_source",
)


def parse_json_object(text: str) -> dict | None:
    """Return *text* parsed as a JSON object dict, or ``None`` otherwise."""
    stripped = text.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return None
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def create_hook_env(
    context: HookContext, plugin_root: str | None = None
) -> dict[str, str]:
    """Build the size-bounded ``CLAUDE_*`` environment for a hook child."""
    env = os.environ.copy()
    env["CLAUDE_HOOK_EVENT"] = str(context.event.value)
    env["CLAUDE_HOOK_EVENT_NAME"] = context.hook_event_name or str(context.event.value)
    env["CLAUDE_CWD"] = context.cwd or ""
    env["CLAUDE_TRANSCRIPT_PATH"] = context.transcript_path or ""
    env["CLAUDE_PERMISSION_MODE"] = context.permission_mode
    env["CLAUDE_PROJECT_DIR"] = context.cwd or os.getcwd()
    env["CLAUDE_PLUGIN_ROOT"] = plugin_root or ""
    env["CLAUDE_CODE_REMOTE"] = "true" if context.metadata.get("remote") else "false"
    try:
        if context.event_data is not None:
            _set_bounded_env(env, "CLAUDE_EVENT_DATA", json.dumps(context.event_data))
        else:
            env["CLAUDE_EVENT_DATA"] = "null"
    except (TypeError, ValueError):
        _set_bounded_env(env, "CLAUDE_EVENT_DATA", str(context.event_data))
    for field in _ENV_CONTEXT_FIELDS:
        value = getattr(context, field, None)
        if value is None:
            continue
        encoded = json.dumps(value) if isinstance(value, dict) else str(value)
        _set_bounded_env(env, f"CLAUDE_{field.upper()}", encoded)
    return env


def encode_stdin_payload(context: HookContext) -> bytes:
    """Encode the Claude-shaped JSON payload sent to hook stdin."""
    claude_payload = context.to_claude_json()
    try:
        return json.dumps(claude_payload).encode()
    except (TypeError, ValueError):
        return json.dumps(
            {"hook_event_name": claude_payload.get("hook_event_name")}
        ).encode()


def resolve_hook_cwd(config: CommandHookConfig, context: HookContext) -> str | None:
    """Return the hook working directory if it exists, else ``None`` to inherit."""
    raw_cwd = config.working_dir or context.cwd
    if not raw_cwd:
        return None
    expanded = os.path.expanduser(raw_cwd)
    return expanded if os.path.isdir(expanded) else None


def interpret_exit(
    exit_code: int | None,
    output: str,
    stderr_output: str,
    context: HookContext,
    command: str,
    log: logging.Logger,
) -> HookResult:
    """Convert a hook's exit code and streams into a `HookResult`."""
    if exit_code == 2:
        return _create_blocked_result(output, stderr_output)
    if exit_code == 0:
        return _create_success_result(output, context)
    if exit_code is not None and exit_code < 0:
        return _create_signal_result(exit_code, command, log)
    return _create_failure_result(exit_code, output, stderr_output, log)


def abandon_spawned_process(process: subprocess.Popen) -> None:
    """Kill a child whose spawn landed after the caller stopped waiting."""
    kill_and_reap_off_loop(process, read_process_group(process))


def kill_and_reap_off_loop(process: subprocess.Popen, pgid: int | None) -> None:
    """Kill a hook child and reap it on a background thread without awaiting."""
    kill_process_tree(process, pgid)
    threading.Thread(
        target=reap_killed_process,
        args=(process, pgid),
        name="zrb-hook-reap",
        daemon=True,
    ).start()


def _set_bounded_env(env: dict[str, str], key: str, value: str) -> None:
    if len(value) <= _MAX_HOOK_ENV_BYTES:
        env[key] = value


def _create_blocked_result(output: str, stderr_output: str) -> HookResult:
    control = parse_json_object(output)
    modifications = control or {}
    plain_stdout = None if control is not None else (output or None)
    reason = (
        modifications.get("reason")
        or stderr_output
        or plain_stdout
        or "Blocked by hook"
    )
    blocking_modifications = {
        "decision": "block",
        "reason": reason,
        "exit_code": 2,
        **modifications,
    }
    return HookResult(
        success=False,
        output=output,
        should_stop=True,
        modifications=blocking_modifications,
    )


def _create_success_result(output: str, context: HookContext) -> HookResult:
    modifications: dict[str, object] = dict(parse_json_object(output) or {})
    if output and not modifications and context.event in _STDOUT_CONTEXT_EVENTS:
        modifications["additionalContext"] = output
    return HookResult(success=True, output=output, modifications=modifications)


def _create_signal_result(
    exit_code: int, command: str, log: logging.Logger
) -> HookResult:
    sig_num = -exit_code
    try:
        sig_name = signal.Signals(sig_num).name
    except ValueError:
        sig_name = f"signal {sig_num}"
    log.debug(f"Command hook interrupted by {sig_name}: {command[:60]}")
    return HookResult(
        success=False,
        output=f"Command hook interrupted by {sig_name}",
    )


def _create_failure_result(
    exit_code: int | None, output: str, stderr_output: str, log: logging.Logger
) -> HookResult:
    error_msg = f"Command failed with exit code {exit_code}"
    if stderr_output:
        error_msg += f": {stderr_output}"
    elif output:
        error_msg += f": {output}"
    log.error(f"Command hook failed: {error_msg}")
    return HookResult(success=False, output=error_msg)
