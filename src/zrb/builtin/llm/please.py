"""The `zrb llm please` task: turn a request into a shell command.

The model's answer is reduced to the command inside it — code fences stripped —
and copied to the clipboard so it can be read before it is run. Nothing here runs
it."""

import os
import platform
import re
import time

from zrb.builtin.group import llm_group
from zrb.config.helper import get_current_shell
from zrb.context.any_context import AnyContext
from zrb.input.str_input import StrInput
from zrb.runner.cli import cli
from zrb.task.make_task import make_task
from zrb.util.cli.style import stylize_faint, stylize_green, stylize_red, stylize_yellow
from zrb.util.clipboard import copy_text
from zrb.util.platform import is_wsl

SYSTEM_PROMPT = """
You translate a user's intent into a single shell command.
Respond with the command ONLY. No explanation, no markdown, no code fences.
Prefer built-in commands available on the platform and shell the message names.
If no single command carries out the whole intent, or the intent is unclear,
respond with nothing: the command goes to the clipboard to be run as the whole
answer, so a partial one is worse than none.
""".strip()


@make_task(
    name="please",
    input=[
        StrInput(
            name="message",
            description="Natural language request",
            prompt="What do you want to do?",
        ),
        StrInput(
            name="model",
            description="LLM model",
            allow_empty=True,
            always_prompt=False,
        ),
    ],
    description=(
        "🙏 Translate natural language into a shell command "
        "and copy it to the clipboard"
    ),
    group=llm_group,
)
async def please(ctx: AnyContext) -> str:
    ctx.print(stylize_faint(f"🤔 Thinking about: {ctx.input.message}"))
    # lazy: pydantic_ai is a heavy extra — `please` sits on `cli` for every run,
    # and a run that never calls it should not carry the agent stack.
    from zrb.llm.contracts.config.model_resolver import resolve_configured_small_model
    from zrb.llm.contracts.shared.request_log import (
        REASON_PLEASE,
        record_standalone_requests,
    )
    from zrb.llm.contracts.shared.usage_log import (
        COMPONENT_OTHER,
        get_elapsed_ms,
        record_agent_usage,
    )
    from zrb.llm.engine.agent import create_agent

    model = str(ctx.input.model).strip() or resolve_configured_small_model()
    agent = create_agent(model=model, system_prompt=SYSTEM_PROMPT, yolo=True)
    started_at = time.monotonic()
    result = await agent.run(create_user_message(str(ctx.input.message)))
    record_agent_usage(
        result,
        component=COMPONENT_OTHER,
        duration_ms=get_elapsed_ms(started_at),
    )
    record_standalone_requests(result, REASON_PLEASE, component=COMPONENT_OTHER)
    command = strip_code_fences(str(result.output))
    if command == "":
        ctx.print(stylize_red("❌ No single command does that; try a narrower request"))
        return ""
    _show_and_copy(ctx, command)
    return command


def strip_code_fences(text: str) -> str:
    """Strip markdown code fences and surrounding backticks from LLM output."""
    stripped = text.strip()
    match = re.fullmatch(r"```[\w+-]*\n?(.*?)\n?```", stripped, re.DOTALL)
    if match is not None:
        stripped = match.group(1).strip()
    return stripped.strip("`").strip()


def create_user_message(message: str) -> str:
    """Compose the user message containing intent and runtime context."""
    return "\n".join(
        [
            "Environment:",
            f"- Platform: {get_platform_description()}",
            f"- Shell: {get_current_shell()}",
            f"- Working directory: {os.getcwd()}",
            "",
            f"Intent: {message}",
        ]
    )


def get_platform_description() -> str:
    system = platform.system()
    if system == "Darwin":
        return "macOS"
    if system == "Windows":
        return "Windows"
    if is_wsl():
        return "Linux (WSL, Windows commands available via interop)"
    return "Linux"


def _show_and_copy(ctx: AnyContext, command: str) -> None:
    ctx.print(stylize_yellow(command))
    if copy_text(command):
        ctx.print(stylize_green("📋 Copied to clipboard"))
    else:
        ctx.print(
            stylize_red(
                "❗ Could not access clipboard, please copy the command manually"
            )
        )


# Both `zrb llm please` and `zrb please` work.
cli.add_task(please)
