"""Where hooks come from, and which manager a caller reaches.

`HookManager` is assembled from three parts: this module owns construction and
the registry surface every caller uses to add, replace and scan hooks;
`HookManagerLoading` parses the three on-disk formats; `HookManagerExecution`
runs the chain an event applies to; `HookManagerBackground` spawns and settles
the hooks that must not hold the turn.
"""

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import cast

from zrb.llm.capabilities.hook.agent_hook_registry import get_agent_hook_builder
from zrb.llm.capabilities.hook.builtin.finish_nudge import register_finish_nudge_hook
from zrb.llm.capabilities.hook.builtin.memory_recall import register_recall_hook
from zrb.llm.capabilities.hook.builtin.memory_reviewer import (
    register_memory_reviewer_hook,
)
from zrb.llm.capabilities.hook.builtin.memory_week import register_week_note_hook
from zrb.llm.capabilities.hook.contracts.interface import (
    HookCallable,
    HookContext,
    HookResult,
)
from zrb.llm.capabilities.hook.contracts.schema import (
    AgentHookConfig,
    CommandHookConfig,
    HookConfig,
    PromptHookConfig,
)
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.hook.execution.executor import (
    ThreadPoolHookExecutor,
    get_hook_executor,
)
from zrb.llm.capabilities.hook.execution.matcher import evaluate_matchers
from zrb.llm.capabilities.hook.hook_loader import (
    get_search_directories as _get_search_directories,
)
from zrb.llm.capabilities.hook.manager.background import HookManagerBackground
from zrb.llm.capabilities.hook.manager.execution import HookManagerExecution
from zrb.llm.capabilities.hook.manager.loading import HookManagerLoading
from zrb.llm.capabilities.hook.registry import HookRegistry, hook_registry
from zrb.llm.capabilities.hook.skill_frontmatter import register_skill_frontmatter_hooks
from zrb.llm.contracts.shared.agent_state import get_current_hook_manager

logger = logging.getLogger(__name__)

_IGNORE_DIRS: list[str] = []


class HookManager(HookManagerLoading, HookManagerExecution, HookManagerBackground):
    def __init__(
        self,
        search_dirs: list[str | Path] | None = None,
        max_depth: int = 1,
        ignore_dirs: list[str] | None = None,
        registry: HookRegistry | None = None,
    ):
        """Discover, register, and run lifecycle hooks.

        Args:
            search_dirs: Hook definition directories.
            max_depth: Directory levels to scan.
            ignore_dirs: Directory names to skip.
            registry: Registry to use; a new one is created when omitted.
        """
        self._registry = registry if registry is not None else HookRegistry()
        self._executor: ThreadPoolHookExecutor = get_hook_executor()
        # Seeded on every instance, not just the singleton: a chat run's Stop
        # event fires on a fresh per-run `HookManager()`, which never sees the
        # singleton's registrations. File-backed hooks need no seeding because
        # every manager re-scans the filesystem.
        self._hook_factories: list[Callable[[HookManager], None]] = [
            register_memory_reviewer_hook,
            register_recall_hook,
            register_week_note_hook,
            register_finish_nudge_hook,
            register_skill_frontmatter_hooks,
        ]
        self._max_depth = max_depth
        self._ignore_dirs = _IGNORE_DIRS if ignore_dirs is None else ignore_dirs
        self._search_dirs: list[str | Path] | None = search_dirs
        self._loaded: bool = False
        # Strong refs: asyncio keeps only weak references to tasks.
        self._background_tasks: set[asyncio.Task] = set()
        # Lets shutdown() find each pending task's configured timeout.
        self._background_task_hook: dict[asyncio.Task, HookCallable] = {}
        # Created lazily inside the running loop (see _run_background_hook).
        self._bg_semaphore: asyncio.Semaphore | None = None

    @property
    def registry(self) -> HookRegistry:
        """The canonical hook collection this manager reads and writes."""
        return self._registry

    @property
    def search_dirs(self) -> list[str | Path]:
        """Directories scanned for hook files, in precedence order.

        The explicit override passed at construction (or set here), or the
        standard project and user locations when none was given. Assigning
        invalidates the load, so the next access rescans — which is how a
        caller points an already-constructed manager somewhere else (an empty
        list being the way to say "discover nothing").
        """
        if self._search_dirs is not None:
            return list(self._search_dirs)
        return self._default_search_dirs()

    @search_dirs.setter
    def search_dirs(self, value: list[str | Path] | None) -> None:
        self._search_dirs = value
        self._loaded = False

    def reload(self):
        """Force re-scan hooks. Use after CFG changes or hook file updates."""
        self._loaded = False
        self._registry.clear()
        self._ensure_loaded()

    def add_hook(
        self,
        hook: HookCallable,
        events: list[HookEvent] | None = None,
        config: HookConfig | None = None,
        index: int | None = None,
    ):
        """Register a global hook or one restricted to *events*.

        *index* picks a slot in the list instead of the end — `0` ahead of what is already
        there. See `HookRegistry.add_hook` for what that does and does not guarantee.
        """
        self._registry.add_hook(hook, events, config, index)

    def remove_hook(self, hook: HookCallable) -> None:
        """Unregister *hook* from every event and the global list."""
        self._registry.remove_hook(hook)

    def remove_event_hooks(self, event: HookEvent) -> None:
        """Unregister every hook for *event* (global hooks untouched)."""
        self._registry.remove_event_hooks(event)

    def set_hooks(
        self,
        event: HookEvent,
        hooks: list[HookCallable],
        configs: dict[HookCallable, HookConfig] | None = None,
    ) -> None:
        """Replace the hook list for *event* — a clean-slate swap.

        *configs* maps each hook to its `HookConfig`, repopulating the
        registry's config bookkeeping for the new set.
        """
        self._registry.set_hooks(event, hooks, configs)

    def add_hook_factory(self, factory: Callable[["HookManager"], None]):
        """Register *factory*, called on every load/reload so it can register
        hooks conditionally (e.g. on config) rather than unconditionally at
        construction time."""
        self._hook_factories.append(factory)

    def scan(self, search_dirs: list[str | Path] | None = None):
        """Scan default or supplied directories without clearing manual hooks."""
        self._scan_and_load(search_dirs)
        self._loaded = True

    def _ensure_loaded(self):
        """Lazy load hooks on first access. No-op if already loaded."""
        if not self._loaded:
            self._scan_and_load()
            self._loaded = True

    def _scan_and_load(self, search_dirs: list[str | Path] | None = None):
        """Run the hook factories, then load hooks from *search_dirs*.

        Existing registrations are kept. The factories run here because the
        lazy path (`_ensure_loaded`) is the only one a normal chat session
        takes.
        """
        for factory in self._hook_factories:
            factory(self)
        for search_dir in self.search_dirs if search_dirs is None else search_dirs:
            self._load_from_path(search_dir)

    def _default_search_dirs(self) -> list[str | Path]:
        """Directories searched for hook definitions, in precedence order.

        Project-level locations come before user-level ones, so a project hook
        overrides a home-directory hook of the same name.
        """
        return _get_search_directories()

    def _hydrate_hook(self, config: HookConfig) -> HookCallable:
        """Convert a `HookConfig` into a matcher-aware callable."""
        inner_hook = self._select_inner_hook(config)
        self._registry.record_config(config.name, config)
        return self._wrap_with_matchers(inner_hook, config)

    def _select_inner_hook(self, config: HookConfig) -> HookCallable:
        """Build the callable for `config.type` (command/prompt/agent), or a
        logging placeholder for anything else."""
        # lazy: zrb internal (heavy via transitive). Deferring this and
        # agent/hook_agent.py's matching import keeps hook.creator out of
        # zrb.llm.engine.agent's eager import closure; hoisting either puts it back.
        from zrb.llm.capabilities.hook.execution.creator import (
            create_command_hook,
            create_prompt_hook,
        )

        if config.type == HookType.COMMAND:
            return create_command_hook(
                cast("CommandHookConfig", config.config), config.timeout
            )
        if config.type == HookType.PROMPT:
            return create_prompt_hook(
                cast("PromptHookConfig", config.config), config.name
            )
        if config.type == HookType.AGENT:
            builder = get_agent_hook_builder()
            if builder is not None:
                return builder(cast("AgentHookConfig", config.config), config.name)

            async def unavailable_hook(context: HookContext) -> HookResult:
                logger.warning(
                    f"Agent-type hook '{config.name}' skipped: zrb.llm.engine.agent was "
                    "never imported in this process."
                )
                return HookResult(success=False, output="Agent hooks unavailable")

            return unavailable_hook

        async def placeholder_hook(context: HookContext) -> HookResult:
            logger.warning(
                f"Executing placeholder for hook '{config.name}' (Type: {config.type})."
            )
            return HookResult(success=True, output=f"Placeholder for {config.name}")

        return placeholder_hook

    def _wrap_with_matchers(
        self, inner_hook: HookCallable, config: HookConfig
    ) -> HookCallable:
        """Wrap *inner_hook* with matcher evaluation."""

        async def hook_with_matchers(context: HookContext) -> HookResult:
            if not evaluate_matchers(config.matchers, context):
                logger.debug(
                    f"Hook '{config.name}' skipped due to matcher evaluation failure"
                )
                return HookResult(success=True, output="Skipped due to matchers")

            return await inner_hook(context)

        return hook_with_matchers


# Module-level singleton - lightweight, hooks loaded on first execute_hooks() call
hook_manager = HookManager(registry=hook_registry)


def get_run_hook_manager() -> HookManager:
    """Return the current run's hook manager, or the process-wide manager."""
    return get_current_hook_manager() or hook_manager
