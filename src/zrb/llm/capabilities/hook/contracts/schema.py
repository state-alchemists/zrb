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
        # the child process as CLAUDE_PLUGIN_ROOT (creator.py::_create_hook_env).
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
                "tool list the fork shares with the turn (ADR-0155)."
            )
        self.system_prompt = system_prompt
        self.tools = tools if tools is not None else []
        self.model = model
        # The hook's own thinking level, in the vocabulary of `LLM_THINKING`:
        # `True`/`False`, or an effort from "minimal" to "xhigh". `None` leaves
        # the global `LLM_THINKING` in force. A built-in's key
        # (`LLM_HOOK_<NAME>_THINKING`) beats this value; a hook file's JSON
        # sets it.
        self.thinking = thinking
        # A hook whose answer is one of a few words says so in a shape rather
        # than in its prompt and a regex: the model answers through a schema, so
        # an answer that does not fit is a failed call the gate can see, not
        # prose nothing can read. `None` keeps the answer a string.
        self.output_type = output_type
        # The name this hook is registered under, when the config was built for a
        # built-in: it is how a deployment reaches that hook's transcript cut by
        # name (`LLM_HOOK_<NAME>_TOOL_RETURN_HEAD_CHARS`). A hook file says its
        # cut in `render_policy` instead and leaves this unset.
        self.name = name
        # Added after the event's own payload, because what a hook needs to know
        # can be the state of a file rather than the event: a config is built once
        # and outlives many turns, so a note is a function of the context and the
        # store, never a string fixed at registration.
        self.input_note = input_note
        # How this hook's event is rendered into its opening prompt, when the
        # hook knows better than the default in `engine/agent/hook_agent.py`: a
        # reviewer that writes memories needs the turn whole, a judge reading a
        # claim needs the arguments more than the returns. `None` takes that
        # default. A hook file's JSON gives it as an object, one key per policy
        # field, so the cut stays with the hook that needs it.
        self.render_policy = render_policy
        # A hook runs without a UI and outside the approval cascade, so a tool
        # call it makes is deferred and never runs. `auto_approve` runs the
        # hook's agent with yolo, safe only because `tools` bounds its surface.
        self.auto_approve = auto_approve
        # The paths this hook's tools may read, and empty for no extra boundary.
        # `auto_approve` is what makes this worth naming: a hook's `Read` is not
        # put to the user, so `tools` bounds *which* tools it calls and this
        # bounds *where* they reach. A hook that reads to check a claim declares
        # the turn's own reach — the roots its turn could write — so it can see
        # the file the turn touched and nothing else on the machine. Binding it
        # turns the sandbox on for this hook alone; the deployment's deny-read
        # list still refuses first.
        self.read_paths = tuple(read_paths)
        # The turn's last request, for a hook that continues it instead of
        # quoting the turn (ADR-0155): the provider reads the conversation from
        # its cache. The hook then runs on the turn's model under the turn's
        # system prompt, tools and settings, and `system_prompt` arrives as the
        # last user message, after the event. Only `tools` run.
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
