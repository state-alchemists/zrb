"""Factories for command, prompt, and agent hooks."""

import asyncio
import logging
import subprocess
import time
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
from zrb.llm.capabilities.hook.execution.command_runner import (
    abandon_spawned_process,
    create_hook_env,
    encode_stdin_payload,
    interpret_exit,
    kill_and_reap_off_loop,
    resolve_hook_cwd,
)
from zrb.llm.capabilities.hook.execution.llm_runner import (
    count_tool_calls,
    create_hook_sandbox_policy,
    find_read_boundary_escape,
    parse_hook_output,
    prepare_fork_capability,
    render_prompt_template,
)
from zrb.llm.capabilities.hook.execution.process_io import (
    read_hook_output,
    run_detached,
)
from zrb.llm.capabilities.hook.execution.process_kill import (
    kill_process_tree,
    read_process_group,
    reap_killed_process,
)
from zrb.llm.capabilities.sandbox.state import sandbox_policy
from zrb.llm.contracts.config.model_resolver import resolve_configured_model
from zrb.llm.contracts.shared.agent_runner import create_agent
from zrb.llm.contracts.shared.agent_state import (
    current_nested_run,
    get_current_model,
    get_current_run_scope,
    override_run_scope,
)
from zrb.llm.contracts.shared.request_log import (
    REASON_HOOK,
    record_standalone_requests,
)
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


def create_command_hook(
    config: CommandHookConfig, timeout: float | None = None
) -> HookCallable:
    async def command_hook(context: HookContext) -> HookResult:
        env = create_hook_env(context, plugin_root=config.plugin_root)
        stdin_payload = encode_stdin_payload(context)
        hook_cwd = resolve_hook_cwd(config, context)
        try:
            process = await _spawn_hook_process(config.command, hook_cwd, env)
            return await _collect_command_result(
                process, config, context, stdin_payload, timeout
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
            user_prompt=render_prompt_template(config.user_prompt_template, context),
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
    """Shared execution body for prompt and agent hooks."""
    try:
        model_name = model or get_current_model() or CFG.LLM_MODEL
        if not model_name:
            logger.error(f"No LLM model configured for {kind} hook")
            return HookResult(success=False, output="No LLM model configured")

        refusal = _refuse_read_boundary_escape(kind, tools, read_paths)
        if refusal is not None:
            return refusal

        resolved_model = resolve_configured_model(model_name)
        capabilities, user_prompt, system_prompt, fork_error = prepare_fork_capability(
            fork, resolved_model, tools, user_prompt, system_prompt, kind, logger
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
        return _create_llm_hook_result(result, started_at, hook_name)
    except Exception as e:
        logger.error(f"Error executing {kind} hook: {e}", exc_info=True)
        return HookResult(success=False, output=str(e))


def _refuse_read_boundary_escape(
    kind: str, tools: list | None, read_paths: tuple[str, ...]
) -> HookResult | None:
    escaping = find_read_boundary_escape(tools, read_paths)
    if escaping is None:
        return None
    message = (
        f"'{escaping}' reaches past this hook's read boundary: a command, "
        "a delegate, or a tool that declares no capability reads what the "
        "allow-list does not cover. Drop it, or drop `read_paths` and let "
        "the deployment's sandbox decide."
    )
    logger.error(f"Refusing {kind} hook: {message}")
    return HookResult(success=False, output=message)


def _create_llm_hook_result(result, started_at: float, hook_name: str) -> HookResult:
    output_text, shaped = parse_hook_output(result.output)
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
        tool_calls=count_tool_calls(result),
    )


async def _spawn_hook_process(
    command: str, hook_cwd: str | None, env: dict[str, str]
) -> subprocess.Popen:
    return await run_detached(
        lambda: subprocess.Popen(
            command,
            shell=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=hook_cwd,
            env=env,
            start_new_session=True,
        ),
        name="zrb-hook-spawn",
        on_orphan=abandon_spawned_process,
    )


async def _collect_command_result(
    process: subprocess.Popen,
    config: CommandHookConfig,
    context: HookContext,
    stdin_payload: bytes,
    timeout: float | None,
) -> HookResult:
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
        kill_and_reap_off_loop(process, hook_pgid)
        raise
    process.wait()
    return interpret_exit(
        exit_code=process.returncode,
        output=stdout.decode("utf-8", errors="replace").strip(),
        stderr_output=stderr.decode("utf-8", errors="replace").strip(),
        context=context,
        command=config.command,
        log=logger,
    )


async def _execute_scoped_hook_agent(
    agent: object,
    user_prompt: str,
    read_paths: tuple[str, ...],
    hook_name: str,
):
    token = current_nested_run.set(True)
    try:
        policy = create_hook_sandbox_policy(read_paths)
        with (
            # A hook's agent is a run started inside the run that fired it.
            override_run_scope(parent=get_current_run_scope()),
            sandbox_policy(policy),
            usage_component(COMPONENT_HOOK),
            usage_caller(hook_name),
        ):
            started_at = time.monotonic()
            result = await agent.run(user_prompt)  # type: ignore[attr-defined]
        return started_at, result
    finally:
        current_nested_run.reset(token)
