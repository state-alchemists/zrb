"""What a hook source declared, as plain objects.

`HookConfig` names a hook, its events and its type; its `config` is one of the
three kinds — a command, a prompt, or an agent with its own tools and render
policy. `MatcherConfig` narrows which calls a hook applies to. Producing them from JSON,
Python modules, or skill frontmatter belongs to `hook.manager` and `skill_frontmatter`.
"""

from typing import TYPE_CHECKING

from zrb.llm.capabilities.hook.contracts.types import (
    HookEvent,
    HookType,
    MatcherOperator,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from pydantic_ai.models import Model

    from zrb.llm.capabilities.hook.contracts.interface import HookContext
    from zrb.llm.contracts.shared.request_snapshot import RequestSnapshot
    from zrb.llm.contracts.util.history_formatter import TranscriptPolicy


class MatcherConfig:
    def __init__(
        self,
        field: str,
        operator: MatcherOperator,
        value: object,
        case_sensitive: bool = True,
    ):
        self.field = field
        self.operator = operator
        self.value = value
        self.case_sensitive = case_sensitive


class CommandHookConfig:
    def __init__(
        self,
        command: str,
        shell: bool = True,
        working_dir: str | None = None,
        plugin_root: str | None = None,
    ):
        self.command = command
        self.shell = shell
        self.working_dir = working_dir
        # The plugin directory this hook was loaded from, if any — exported to
        # the child process as CLAUDE_PLUGIN_ROOT (`command_runner.create_hook_env`).
        self.plugin_root = plugin_root


class PromptHookConfig:
    def __init__(
        self,
        user_prompt_template: str,
        system_prompt: str | None = None,
        model: str | None = None,
        temperature: float = 0.0,
    ):
        self.user_prompt_template = user_prompt_template
        self.system_prompt = system_prompt
        self.model = model
        self.temperature = temperature


class AgentHookConfig:
    def __init__(
        self,
        system_prompt: str,
        tools: list[str] | None = None,
        model: "str | Model | None" = None,
        auto_approve: bool = False,
        input_note: "Callable[[HookContext], str] | None" = None,
        render_policy: "TranscriptPolicy | Mapping[str, object] | None" = None,
        name: str | None = None,
        output_type: type | None = None,
        read_paths: tuple[str, ...] = (),
        thinking: bool | str | None = None,
        fork: "RequestSnapshot | None" = None,
    ):
        if fork is not None and output_type is not None:
            raise ValueError(
                "A forked hook answers in text: an output type would change the "
                "tool list the fork shares with the turn (ADR-0042)."
            )
        self.system_prompt = system_prompt
        self.tools = tools if tools is not None else []
        self.model = model
        # Per-hook thinking override (`None` inherits `LLM_THINKING`).
        self.thinking = thinking
        # A response schema, for a hook whose answer is one of a few words: an
        # answer that does not fit fails the call instead of arriving as prose
        # nothing can read. `None` keeps the answer a string.
        self.output_type = output_type
        # Registered hook name for per-hook config overrides and `/usage` attribution.
        self.name = name
        # Callable computing dynamic context appended after the event payload.
        self.input_note = input_note
        # Optional transcript rendering policy (`None` uses the default policy).
        self.render_policy = render_policy
        # Hooks run without a UI; `auto_approve` runs their bounded `tools` in yolo mode.
        self.auto_approve = auto_approve
        # Where an auto-approved hook's tools may read. `tools` bounds which
        # tools it calls; this bounds how far they reach — a hook checking a
        # claim declares its turn's own roots, so it sees the file the turn
        # touched and nothing else on the machine.
        self.read_paths = tuple(read_paths)
        # Optional turn request snapshot forked to read the turn from provider cache.
        self.fork = fork


class HookConfig:
    def __init__(
        self,
        name: str,
        events: list[HookEvent],
        type: HookType,
        config: CommandHookConfig | PromptHookConfig | AgentHookConfig,
        description: str | None = None,
        matchers: list[MatcherConfig] | None = None,
        is_async: bool = False,
        enabled: bool = True,
        timeout: int | None = None,
        env: dict[str, str] | None = None,
        priority: int = 0,
    ):
        self.name = name
        self.events = events
        self.type = type
        self.config = config
        self.description = description
        self.matchers = matchers if matchers is not None else []
        self.is_async = is_async
        self.enabled = enabled
        self.timeout = timeout
        self.env = env if env is not None else {}
        self.priority = priority
