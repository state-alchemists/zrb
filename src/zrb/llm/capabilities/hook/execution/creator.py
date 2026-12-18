"""Factories for command, prompt, and agent hooks."""

import asyncio
import json
import logging
import os
import signal
import subprocess
import threading
import time
from dataclasses import replace
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.interface import (
    HookCallable,
    HookContext,
    HookResult,
)
from zrb.llm.capabilities.hook.contracts.schema import (
    CommandHookConfig,
    PromptHookConfig,
)
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.execution.process_io import (
    read_hook_output,
    run_detached,
)
from zrb.llm.capabilities.hook.execution.process_kill import (
    kill_process_tree,
    read_process_group,
    reap_killed_process,
)
from zrb.llm.capabilities.permission.capability import Capability, tool_capability
from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
from zrb.llm.capabilities.sandbox.state import (
    get_effective_sandbox_policy,
    sandbox_policy,
)
from zrb.llm.contracts.config.model_resolver import resolve_configured_model
from zrb.llm.contracts.shared.agent_runner import create_agent
from zrb.llm.contracts.shared.agent_state import current_nested_run, get_current_model
from zrb.llm.contracts.shared.request_log import (
    REASON_HOOK,
    record_standalone_requests,
)
from zrb.llm.contracts.shared.tool_resolver import resolved_tool_name
from zrb.llm.contracts.shared.usage_log import (
    COMPONENT_HOOK,
    get_elapsed_ms,
    record_agent_usage,
    usage_caller,
    usage_component,
)

if TYPE_CHECKING:
    from pydantic_ai.models import Model

    from zrb.llm.contracts.shared.request_snapshot import RequestSnapshot

logger = logging.getLogger(__name__)

# Events for which Claude Code injects a command hook's plain stdout into the
# model context. For these, when a hook emits unstructured text (not the JSON
# control protocol), that text is treated as additionalContext so a simple
# `echo "..."` hook behaves the same as in Claude Code.
_STDOUT_CONTEXT_EVENTS = frozenset(
    {HookEvent.SESSION_START, HookEvent.USER_PROMPT_SUBMIT}
)

# Per-value cap for injected CLAUDE_* env vars. The OS rejects an exec whose
# combined args+environment exceed ARG_MAX (and a single var over MAX_ARG_STRLEN,
# ~128 KiB). event_data can carry the whole message history, so the cap stays
# well under that. stdin does not carry event_data, so a command hook can only rely
# on the HookContext fields.
_MAX_HOOK_ENV_BYTES = 16384

# Context fields exported as CLAUDE_<FIELD>, for hooks that read the environment
# rather than the stdin payload.
_ENV_CONTEXT_FIELDS = (
    "tool_name",
    "tool_input",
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


def create_command_hook(
    config: CommandHookConfig, timeout: float | None = None
) -> HookCallable:
    async def command_hook(context: HookContext) -> HookResult:
        env = _create_hook_env(context, plugin_root=config.plugin_root)
        stdin_payload = _encode_stdin_payload(context)
        hook_cwd = _resolve_hook_cwd(config, context)
        try:
            # A plain Popen in a thread, not asyncio.create_subprocess_shell:
            # cancelling the asyncio version mid-init can leave `_pipes`
            # entries None, and `_wait()` then hangs forever (CPython bug).
            process = await run_detached(
                lambda: subprocess.Popen(
                    config.command,
                    shell=True,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=hook_cwd,
                    env=env,
                    # Own session/process group so the whole tree can be killed
                    # on timeout — see process_kill.kill_process_tree. POSIX-only;
                    # silently ignored on Windows, where psutil handles children.
                    start_new_session=True,
                ),
                name="zrb-hook-spawn",
                # Cancellation can land while the thread is still inside Popen;
                # this caller then never receives the child, so the thread hands
                # it back here instead of leaving it running.
                on_orphan=_abandon_spawned_process,
            )
            # Derived from process.pid, not queried — see
            # process_kill.read_process_group for why sampling it via
            # getpgid() here would race the child's own setsid().
            hook_pgid = read_process_group(process)
            try:
                stdout, stderr = await asyncio.wait_for(
                    run_detached(
                        lambda: read_hook_output(process, stdin_payload),
                        name="zrb-hook-io",
                    ),
                    timeout=timeout,
                )
            except asyncio.TimeoutError:
                kill_process_tree(process, hook_pgid)
                await run_detached(
                    lambda: reap_killed_process(process, hook_pgid),
                    name="zrb-hook-reap",
                )
                logger.warning(
                    f"Command hook timed out after {timeout}s and was killed: "
                    f"{config.command[:60]}"
                )
                return HookResult(
                    success=False,
                    output=f"Command hook timed out after {timeout}s",
                )
            except asyncio.CancelledError:
                _kill_and_reap_off_loop(process, hook_pgid)
                raise
            # The output is read once the child exits, and left for this to
            # reap, so `returncode` is set without waiting.
            process.wait()

            return _interpret_exit(
                exit_code=process.returncode,
                output=stdout.decode("utf-8", errors="replace").strip(),
                stderr_output=stderr.decode("utf-8", errors="replace").strip(),
                context=context,
                command=config.command,
            )

        except Exception as e:
            logger.error(f"Error executing command hook: {e}")
            return HookResult(success=False, output=str(e))

    return command_hook


def create_prompt_hook(config: PromptHookConfig, name: str = "") -> HookCallable:
    async def prompt_hook(context: HookContext) -> HookResult:
        """Run an LLM with the configured prompt template and return its output."""
        return await run_llm_hook(
            kind="prompt",
            model=config.model,
            system_prompt=config.system_prompt or "",
            user_prompt=_render_prompt_template(config.user_prompt_template, context),
            hook_name=name,
        )

    return prompt_hook


async def run_llm_hook(
    kind: str,
    model: "str | Model | None",
    system_prompt: str,
    user_prompt: str,
    tools: list | None = None,
    auto_approve: bool = False,
    output_type: type | None = None,
    read_paths: tuple[str, ...] = (),
    hook_name: str = "",
    thinking: bool | str | None = None,
    fork: "RequestSnapshot | None" = None,
) -> HookResult:
    """Shared body of the prompt and agent hooks.

    They differ only in where their two prompts (and, for agent hooks, tools)
    come from; *kind* names the one in play for log messages.

    *auto_approve* runs the agent with yolo. A hook has no approval channel, so
    without it a tool call comes back as a deferred request and never executes.

    *output_type* answers the hook in a shape instead of in prose. The retry
    budget is the one `create_agent` already takes (`LLM_TOOL_MAX_RETRIES`), so
    a reply that does not fit the shape is asked for again rather than lost: an
    output type with no retry turns one bad reply into a failed call.

    *read_paths* is where this hook's tools may read. Empty leaves the policy in
    force alone; a list is the hook's own boundary, bound around the run, so an
    auto-approved tool call is answered by the boundary instead of by nobody.

    *hook_name* is the name the hook is registered under, written onto the
    summed line and the request rows alike so `/usage` can say which hook spent
    the tokens instead of pooling every hook under one `hook_agent` row. Empty
    leaves both unnamed.

    *thinking* is this hook's own thinking level, as `LLM_THINKING` spells it.
    `None` sends no setting, so the global default `create_agent` applies stays
    in force; any value, `False` included, overrides it for this run alone.

    *fork* is the turn's last request, continued instead of quoted (ADR-0116).
    The run then sends the turn's system prompt, tools and settings, so
    *thinking* is the turn's; *system_prompt* is the task and follows
    *user_prompt* as the last user message. A model that is not the one the
    turn ran on fails the hook: its prompts were written for the turn's
    conversation, and without the fork they would judge nothing.
    """
    try:
        model_name = model or get_current_model() or CFG.LLM_MODEL
        if not model_name:
            logger.error(f"No LLM model configured for {kind} hook")
            return HookResult(success=False, output="No LLM model configured")

        escaping = _escapes_read_boundary(tools, read_paths)
        if escaping is not None:
            message = (
                f"'{escaping}' reaches past this hook's read boundary: a command, "
                "a delegate, or a tool that declares no capability reads what the "
                "allow-list does not cover. Drop it, or drop `read_paths` and let "
                "the deployment's sandbox decide."
            )
            logger.error(f"Refusing {kind} hook: {message}")
            return HookResult(success=False, output=message)

        resolved_model = resolve_configured_model(model_name)
        capabilities, user_prompt, system_prompt, fork_error = _prepare_fork_capability(
            fork, resolved_model, tools, user_prompt, system_prompt, kind
        )
        if fork_error is not None:
            return fork_error

        agent = create_agent(
            model=resolved_model,
            system_prompt=system_prompt,
            tools=tools or [],
            resolve_model=False,
            yolo=auto_approve,
            capabilities=capabilities,
            **({"output_type": output_type} if output_type else {}),
            **(
                {"model_settings": {"thinking": thinking}}
                if thinking is not None
                else {}
            ),
        )
        started_at, result = await _execute_scoped_hook_agent(
            agent, user_prompt, read_paths, hook_name
        )

        output_text, shaped = _hook_output(result.output)
        record_agent_usage(
            result,
            component=COMPONENT_HOOK,
            hook=hook_name,
            duration_ms=get_elapsed_ms(started_at),
        )
        record_standalone_requests(
            result, REASON_HOOK, component=COMPONENT_HOOK, hook=hook_name
        )
        return HookResult(
            success=True,
            output=output_text,
            modifications=shaped,
            tool_calls=_count_tool_calls(result),
        )
    except Exception as e:
        logger.error(f"Error executing {kind} hook: {e}", exc_info=True)
        return HookResult(success=False, output=str(e))


def _prepare_fork_capability(
    fork: "RequestSnapshot | None",
    resolved_model: "str | Model | None",
    tools: list | None,
    user_prompt: str,
    system_prompt: str,
    kind: str,
) -> tuple[list[object], str, str, HookResult | None]:
    """Attach `ForkRequest` and fold *system_prompt* into *user_prompt* when forking."""
    if fork is None:
        return [], user_prompt, system_prompt, None
    # lazy: heavy third-party — pydantic_ai's capability base.
    from zrb.llm.contracts.shared.request_snapshot import (
        ForkRequest,
        describe_fork_mismatch,
    )

    mismatch = describe_fork_mismatch(fork, resolved_model)
    if mismatch is not None:
        logger.error(f"Refusing {kind} hook fork: {mismatch}")
        return (
            [],
            user_prompt,
            system_prompt,
            HookResult(success=False, output=f"Cannot fork: {mismatch}"),
        )
    merged_prompt = f"{user_prompt}\n\n{system_prompt}".strip()
    return [ForkRequest(fork, _fork_reminder(tools))], merged_prompt, "", None


async def _execute_scoped_hook_agent(
    agent: object,
    user_prompt: str,
    read_paths: tuple[str, ...],
    hook_name: str,
):
    """Run *agent* marked as a nested hook run with sandbox and usage attribution."""
    token = current_nested_run.set(True)
    try:
        policy = _hook_sandbox_policy(read_paths)
        with (
            sandbox_policy(policy),
            usage_component(COMPONENT_HOOK),
            usage_caller(hook_name),
        ):
            started_at = time.monotonic()
            result = await agent.run(user_prompt)  # type: ignore[attr-defined]
        return started_at, result
    finally:
        current_nested_run.reset(token)


def _count_tool_calls(result: object) -> int:
    """Count `ToolCallPart` entries produced by a hook agent run."""
    # lazy: heavy third-party — pydantic_ai's message types.
    from zrb.llm.engine.agent.types import ToolCallPart

    return sum(
        1
        for message in result.new_messages()  # type: ignore[attr-defined]
        for part in getattr(message, "parts", [])
        if isinstance(part, ToolCallPart)
    )


def _abandon_spawned_process(process: subprocess.Popen) -> None:
    """Kill a child whose spawn landed after the caller stopped waiting."""
    _kill_and_reap_off_loop(process, read_process_group(process))


def _kill_and_reap_off_loop(process: subprocess.Popen, pgid: int | None) -> None:
    """Kill a hook child and reap it on its own thread.

    Called while the awaiting task is being cancelled, so it may not await
    anything, and the reap blocks until the child exits.
    """
    kill_process_tree(process, pgid)
    threading.Thread(
        target=reap_killed_process,
        args=(process, pgid),
        name="zrb-hook-reap",
        daemon=True,
    ).start()


def _create_hook_env(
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


def _set_bounded_env(env: dict[str, str], key: str, value: str) -> None:
    """Set *key* unless it would blow the exec arg+env limit — see _create_hook_env."""
    if len(value) <= _MAX_HOOK_ENV_BYTES:
        env[key] = value


def _encode_stdin_payload(context: HookContext) -> bytes:
    """Encode the Claude-shaped JSON payload sent to hook stdin."""
    claude_payload = context.to_claude_json()
    try:
        return json.dumps(claude_payload).encode()
    except (TypeError, ValueError):
        # Tool args/results may carry non-serializable objects. Fall back to a
        # minimal payload so stdin-driven hooks can still route on event.
        return json.dumps(
            {"hook_event_name": claude_payload.get("hook_event_name")}
        ).encode()


def _resolve_hook_cwd(config: CommandHookConfig, context: HookContext) -> str | None:
    """The directory to run the hook in, or None to inherit the parent's.

    A "~" is expanded (the OS does not, unlike a shell) and a missing
    directory falls back to inheriting, so a display-formatted or stale cwd
    never fails the hook with ``[Errno 2]``.
    """
    raw_cwd = config.working_dir or context.cwd
    if not raw_cwd:
        return None
    expanded = os.path.expanduser(raw_cwd)
    return expanded if os.path.isdir(expanded) else None


def _interpret_exit(
    exit_code: int | None,
    output: str,
    stderr_output: str,
    context: HookContext,
    command: str,
) -> HookResult:
    """Convert a hook's exit code and streams into a `HookResult`."""
    if exit_code == 2:
        return _blocked_result(output, stderr_output)
    if exit_code == 0:
        return _success_result(output, context)
    if exit_code is not None and exit_code < 0:
        return _signal_result(exit_code, command)
    return _failure_result(exit_code, output, stderr_output)


def _json_object(output: str) -> dict | None:
    """*output* parsed as a JSON object, or None when it is anything else."""
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _blocked_result(output: str, stderr_output: str) -> HookResult:
    """Build the result for exit code 2, preserving the block reason."""
    # Claude Code format: {"decision": "block", "reason": "...", ...}
    control = _json_object(output)
    modifications = control or {}

    # Only treat stdout as the reason when it was NOT a JSON control object (a
    # JSON object without a reason key keeps the default).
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
    }
    blocking_modifications.update(modifications)
    return HookResult(
        success=False,
        output=output,
        should_stop=True,
        modifications=blocking_modifications,
    )


def _success_result(output: str, context: HookContext) -> HookResult:
    """Build a success result, parsing JSON control output when present."""
    modifications: dict[str, object] = dict(_json_object(output) or {})

    if output and not modifications and context.event in _STDOUT_CONTEXT_EVENTS:
        modifications["additionalContext"] = output

    return HookResult(success=True, output=output, modifications=modifications)


def _signal_result(exit_code: int, command: str) -> HookResult:
    """A negative return code — the child was killed by a signal.

    POSIX reports -N for signal N. This is almost always the terminal delivering
    SIGINT (-2, Ctrl+C) or SIGTERM (-15) to the whole process group during
    interrupt/teardown, not the hook failing. Treating it as a quiet non-failure
    keeps a normal Ctrl+C from reporting a "Command hook failed" error.
    """
    sig_num = -exit_code
    try:
        sig_name = signal.Signals(sig_num).name
    except ValueError:
        sig_name = f"signal {sig_num}"
    logger.debug(f"Command hook interrupted by {sig_name}: {command[:60]}")
    return HookResult(
        success=False,
        output=f"Command hook interrupted by {sig_name}",
    )


def _failure_result(
    exit_code: int | None, output: str, stderr_output: str
) -> HookResult:
    """Any other non-zero exit — a genuine hook failure."""
    error_msg = f"Command failed with exit code {exit_code}"
    if stderr_output:
        error_msg += f": {stderr_output}"
    elif output:
        error_msg += f": {output}"
    logger.error(f"Command hook failed: {error_msg}")
    return HookResult(success=False, output=error_msg)


def _render_prompt_template(template: str, context: HookContext) -> str:
    """Substitute ``{{field}}`` placeholders from *context*'s scalar fields."""
    for field_name in dir(context):
        if field_name.startswith("_"):
            continue
        field_value = getattr(context, field_name)
        if isinstance(field_value, (str, int, float, bool)):
            placeholder = f"{{{{{field_name}}}}}"
            if placeholder in template:
                template = template.replace(placeholder, str(field_value))
    return template


def _hook_sandbox_policy(read_paths: tuple[str, ...]) -> SandboxPolicy | None:
    """The boundary a hook's tools run under, or ``None`` for the ambient one.

    No list is no change: the policy in force — the deployment's, or the
    session's own switch — decides, exactly as it does for the turn that fired
    the hook.

    A list is the answer to a question nobody asked. The hook runs with
    ``auto_approve``, so its tool calls never reach a user, and a read may not
    reach past what the list names. The sandbox is switched on for this run even
    where the deployment leaves its chats uncontained: a boundary a config can
    silently undo is not a boundary. The deny-read roots are inherited unchanged
    — they are the floor, and a hook reading inside the project still may not
    read a key kept in it.
    """
    if not read_paths:
        return None
    return replace(
        get_effective_sandbox_policy(),
        enabled=True,
        read_paths=tuple(read_paths),
    )


def _escapes_read_boundary(
    tools: list | None, read_paths: tuple[str, ...]
) -> str | None:
    """The first tool that reaches past a read list, or ``None``.

    `read_paths` is enforced where a path is an argument: the file tools ask
    `check_read`, and the OS sandbox around a command knows its writable roots
    and its deny list but not this list. A command reads whatever it is allowed
    to read, and a delegate runs tools of its own under the same gap, so a hook
    that names a list may not keep either — announcing a boundary that a shell
    walks around is worse than having none, because a reader trusts it.

    A tool declaring no capability is refused for the same reason from the other
    end. The gate judges the path arguments it recognises, and a plugin or an MCP
    server spells its own, so `UNKNOWN` reads as "may open whatever it likes" —
    the one thing the list exists to prevent.
    """
    if not read_paths:
        return None
    refusing = (Capability.EXECUTE, Capability.DELEGATE, Capability.UNKNOWN)
    for tool in tools or []:
        if tool_capability(tool) in refusing:
            return getattr(tool, "__name__", str(tool))
    return None


def _hook_output(output: object) -> tuple[str, dict]:
    """The hook's answer as text, and as an object when it arrived shaped.

    A hook that names an `output_type` is answered through a schema, so what
    comes back is already validated: `modifications` carries it whole, and the
    text beside it is the same object as JSON — a hook that reads `.output` and
    one that reads `.modifications` then agree on what the model said.

    A hook that names none is answered in prose, and a reply that happens to be
    a JSON object has always reached `modifications` that way; both paths end
    in the same place so a caller never has to ask which kind of hook it ran.
    """
    dumped = getattr(output, "model_dump", None)
    if callable(dumped):
        value = dumped()
        if isinstance(value, dict):
            return json.dumps(value, default=str), value
    text = str(output)
    return text, _parse_json_object(text)


def _parse_json_object(text: str) -> dict:
    """*text* as a dict when it is a JSON object, else an empty dict."""
    stripped = text.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return {}
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _fork_reminder(tools: list | None) -> str:
    """What a forked hook is told when it calls a tool it does not hold."""
    names = [name for name in map(resolved_tool_name, tools or []) if name]
    allowed = (
        f"You may call only {', '.join(names)}." if names else "You may call no tool."
    )
    return (
        f"{allowed} Your one task is the one the last user message gives; "
        "answer it and nothing else."
    )
