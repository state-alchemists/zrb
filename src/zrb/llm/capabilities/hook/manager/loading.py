"""Filesystem loading and config parsing for `HookManager`."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from zrb.config.mixins.llm.core import parse_thinking_level
from zrb.llm.capabilities.hook.contracts.schema import (
    AgentHookConfig,
    CommandHookConfig,
    HookConfig,
    MatcherConfig,
    PromptHookConfig,
)
from zrb.llm.capabilities.hook.contracts.types import (
    HookEvent,
    HookType,
    MatcherOperator,
)
from zrb.llm.capabilities.hook.execution.matcher import CLAUDE_EVENT_MATCHER_FIELDS
from zrb.llm.capabilities.hook.hook_loader import get_plugin_root_for_path
from zrb.util.asset_scanner import scan_files
from zrb.util.load import load_module_from_path

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.contracts.interface import HookCallable

logger = logging.getLogger(__name__)


class HookManagerLoading:
    """Filesystem + format-parsing for HookManager."""

    # Host-class contract: state and methods owned by `HookManager`.
    if TYPE_CHECKING:
        _max_depth: int
        _ignore_dirs: list[str]

        def _hydrate_hook(self, config: HookConfig) -> "HookCallable": ...

        def add_hook(
            self,
            hook: "HookCallable",
            events: list[HookEvent] | None = None,
            config: HookConfig | None = None,
            index: int | None = None,
        ) -> None: ...

    def parse_claude_format(self, data: dict, source: str) -> None:
        """Parse a Claude-nested hook block and register its hooks."""
        for config in self.create_claude_format_configs(data, source):
            hook_callable = self._hydrate_hook(config)
            self.add_hook(hook_callable, config.events, config)
            logger.debug(f"Registered Claude hook '{config.name}' from {source}")

    def parse_and_register(self, data: dict, source: str) -> None:
        """Parse one flat (Zrb-format) hook entry and register it; a malformed one is logged."""
        for config in self._create_flat_configs(data, source):
            self.register_hook_config(config, source=source)

    def create_hook_configs(self, data: object, source: str) -> list[HookConfig]:
        """Parse hook declarations into `HookConfig`s without registering them.

        Accepts a Claude-nested mapping, a flat list of entries, or one flat entry.
        """
        if isinstance(data, dict):
            if isinstance(data.get("hooks"), dict):
                return self.create_claude_format_configs(data, source)
            if "events" in data and "type" in data:
                return self._create_flat_configs(data, source)
            return []
        if isinstance(data, list):
            return self._create_flat_configs(data, source)
        return []

    def create_claude_format_configs(self, data: dict, source: str) -> list[HookConfig]:
        """The `HookConfig`s a Claude-nested hook block declares.

        Shape::

            {
              "hooks": {
                "EventName": [
                  {"matcher": "regex", "hooks": [ ... ]}
                ]
              }
            }

        Unsupported events and unparsable entries are logged and skipped.
        """
        configs: list[HookConfig] = []
        for event_name, matcher_groups in data.get("hooks", {}).items():
            try:
                event = HookEvent.from_claude_string(event_name)
            except ValueError:
                # Claude configs legitimately name events zrb does not emit.
                logger.debug(
                    f"Skipping unsupported event in Claude config: {event_name}"
                )
                continue
            if not isinstance(matcher_groups, list):
                continue
            for group in matcher_groups:
                configs.extend(_create_claude_group_configs(event, group, source))
        return configs

    def register_hook_config(
        self, config: "HookConfig", source: str = "python"
    ) -> "HookCallable | None":
        """Hydrate and register *config*, returning the callable.

        Returns `None` (registering nothing) when `config.enabled` is False.
        """
        if not config.enabled:
            return None
        hook_callable = self._hydrate_hook(config)
        self.add_hook(hook_callable, config.events, config)
        logger.info(f"Registered hook '{config.name}' from {source}")
        return hook_callable

    def _load_from_path(self, path: str | Path) -> None:
        try:
            search_path = Path(path).resolve()
            if search_path.is_file():
                self._load_hook_file(search_path)
            else:
                scan_files(
                    search_path,
                    self._max_depth,
                    self._load_hook_file,
                    ignore_dirs=list(self._ignore_dirs),
                )
        except Exception as e:
            logger.debug(f"Failed to load hooks from {path}: {e}")

    def _load_hook_file(self, item: Path) -> None:
        if item.suffix in [".json", ".yaml", ".yml"]:
            self._load_file(item)
        elif item.name.endswith(".hook.py"):
            self._load_hooks_from_python(item)

    def _load_hooks_from_python(self, file_path: Path) -> None:
        try:
            # Named for the file, so a re-scan replaces the module it loaded
            # last time instead of leaving one more in `sys.modules`.
            digest = hashlib.sha256(str(file_path.resolve()).encode()).hexdigest()[:16]
            module_name = f"zrb_hook_{digest}"
            module = load_module_from_path(module_name, str(file_path))
            if not module:
                return

            if hasattr(module, "register") and callable(module.register):
                module.register(self)
            elif hasattr(module, "register_hooks") and callable(module.register_hooks):
                module.register_hooks(self)
        except Exception as e:
            logger.error(f"Failed to load python hooks from {file_path}: {e}")

    def _load_file(self, file_path: Path) -> None:
        logger.debug(f"Loading hooks from {file_path}")
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                if file_path.suffix == ".json":
                    data = json.load(f)
                else:
                    # lazy: heavy third-party -- yaml is a start-up cost only
                    # a YAML hook file pays
                    import yaml

                    data = yaml.safe_load(f)

            if (
                isinstance(data, dict)
                and "hooks" in data
                and isinstance(data["hooks"], dict)
            ):
                # Claude Code nested format
                self.parse_claude_format(data, str(file_path))
            elif isinstance(data, list):
                # Zrb flat format
                for item in data:
                    self.parse_and_register(item, str(file_path))
            elif isinstance(data, dict):
                if "events" in data and "type" in data:
                    self.parse_and_register(data, str(file_path))

        except Exception as e:
            logger.error(f"Failed to load hooks from {file_path}: {e}")

    def _create_flat_configs(self, data: object, source: str) -> list[HookConfig]:
        """Parse one flat entry or a list of them, logging and skipping a bad one."""
        items: list = data if isinstance(data, list) else [data]
        configs: list[HookConfig] = []
        for item in items:
            try:
                configs.append(self._create_hook_config(item, source))
            except Exception as e:
                logger.error(
                    f"Error registering hook from {source}: {e}", exc_info=True
                )
        return configs

    def _create_hook_config(self, data: dict, source: str | None = None) -> HookConfig:
        name = data["name"]
        events = [HookEvent(e) for e in data["events"]]
        hook_type = HookType(data["type"])

        raw_config = data["config"]
        default_timeout = 30
        config: CommandHookConfig | PromptHookConfig | AgentHookConfig
        if hook_type == HookType.COMMAND:
            config = CommandHookConfig(
                command=raw_config["command"],
                shell=raw_config.get("shell", True),
                working_dir=raw_config.get("working_dir"),
                plugin_root=(
                    get_plugin_root_for_path(source) if source is not None else None
                ),
            )
            default_timeout = 600
        elif hook_type == HookType.PROMPT:
            config = PromptHookConfig(
                user_prompt_template=raw_config["user_prompt_template"],
                system_prompt=raw_config.get("system_prompt"),
                model=raw_config.get("model"),
                temperature=raw_config.get("temperature", 0.0),
            )
            default_timeout = 30
        elif hook_type == HookType.AGENT:
            config = AgentHookConfig(
                system_prompt=raw_config["system_prompt"],
                tools=raw_config.get("tools"),
                model=raw_config.get("model"),
                # A hook has no approval channel to answer a deferred tool call,
                # so a user-configured agent hook that needs its tools to run has
                # to be able to say so here.
                auto_approve=bool(raw_config.get("auto_approve", False)),
                # How this hook's transcript is cut. Each hook reads for its own
                # reason, so the policy belongs to the hook rather than to one
                # number every hook shares.
                render_policy=raw_config.get("render_policy"),
                # The hook's own thinking: a bool, or an effort such as "low",
                # spelled as `ZRB_LLM_THINKING` is, so "false" means off. A
                # value that is neither fails the load here, not every run.
                thinking=_hook_thinking(raw_config.get("thinking")),
            )
            default_timeout = 60
        else:
            raise ValueError(f"Unknown hook type: {hook_type}")

        matchers = []
        for m in data.get("matchers", []):
            matchers.append(
                MatcherConfig(
                    field=m["field"],
                    operator=MatcherOperator(m["operator"]),
                    value=m["value"],
                    case_sensitive=m.get("case_sensitive", True),
                )
            )

        return HookConfig(
            name=name,
            events=events,
            type=hook_type,
            config=config,
            description=data.get("description"),
            matchers=matchers,
            is_async=data.get("async", False),
            enabled=data.get("enabled", True),
            timeout=data.get("timeout", default_timeout),
            env=data.get("env"),
            priority=data.get("priority", 0),
        )


def _create_claude_group_configs(
    event: HookEvent, group: dict, source: str
) -> list[HookConfig]:
    """The configs one `{matcher, hooks}` group of a Claude block declares."""
    matchers: list[MatcherConfig] = []
    pattern = group.get("matcher")
    if pattern:
        field = CLAUDE_EVENT_MATCHER_FIELDS.get(event)
        if field:
            matchers.append(
                MatcherConfig(
                    field=field, operator=MatcherOperator.REGEX, value=pattern
                )
            )
    configs: list[HookConfig] = []
    for hook_def in group.get("hooks", []):
        try:
            config = _create_claude_hook_config(event, hook_def, matchers, source)
        except Exception as e:
            logger.error(f"Error parsing Claude hook in {source}: {e}")
            continue
        if config is not None:
            configs.append(config)
    return configs


def _create_claude_hook_config(
    event: HookEvent, hook_def: dict, matchers: list[MatcherConfig], source: str
) -> HookConfig | None:
    """The config one hook definition declares, or None unless it is `command`."""
    if hook_def.get("type", "command") != "command":
        return None
    return HookConfig(
        name=f"claude_{event.value}_{uuid.uuid4().hex[:8]}",
        events=[event],
        type=HookType.COMMAND,
        config=CommandHookConfig(
            command=hook_def.get("command", ""),
            shell=True,
            working_dir=None,
            plugin_root=get_plugin_root_for_path(source),
        ),
        matchers=matchers,
        is_async=hook_def.get("async", False),
        timeout=hook_def.get("timeout"),
        priority=0,
    )


def _hook_thinking(raw: object) -> "bool | str | None":
    """A hook file's `thinking`, parsed the way the global thinking setting is."""
    if raw is None or isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return parse_thinking_level(raw)
    raise ValueError(f"thinking must be a bool or a string, not {raw!r}")
