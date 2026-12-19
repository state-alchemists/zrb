"""Finding the skills on disk and reading them into `Skill` objects.

Scans the builtin `core_skills/`, the user's config directories, the project from root
to cwd, plugin and extra directories, and reads `SKILL.md` frontmatter or a `SKILL.py`
module into a `Skill`. Manual registrations survive a scan. The collection they land in
is `skill.registry`; how a skill is rendered into a prompt is `prompt.claude`'s job.
"""

import hashlib
import os
import weakref
from collections.abc import Callable
from pathlib import Path

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.manager import hook_manager
from zrb.llm.capabilities.hook.skill_frontmatter import (
    apply_skill_frontmatter_hooks,
    finish_skill_scan,
    start_skill_scan,
)
from zrb.llm.capabilities.skill.registry import SkillRegistry, skill_registry
from zrb.llm.capabilities.skill.util import discover_companion_files
from zrb.util.asset_scanner import IGNORE_DIRS, scan_files
from zrb.util.dir_search import (
    BUILTIN_PLUGIN_DIR,
    get_upward_dirs,
    scan_plugin_dirs,
    split_config_dir_patterns,
)
from zrb.util.frontmatter import parse_frontmatter
from zrb.util.load import load_module_from_path
from zrb.util.markdown import get_first_heading


class Skill:
    """A skill loaded from a SKILL.md or SKILL.py file (Claude Code frontmatter spec)."""

    def __init__(
        self,
        name: str,
        path: str,
        description: str,
        model_invocable: bool = True,
        user_invocable: bool = True,
        argument_hint: str | None = None,
        allowed_tools: list[str] | None = None,
        model: str | None = None,
        context: str | None = None,
        agent: str | None = None,
        content: str | None = None,
        content_factory: Callable[[], str] | None = None,
        companion_files: list[str] | None = None,
        preload: list[str] | None = None,
    ):
        """Define a skill programmatically: `skill_registry.add_skill(Skill(...))`.

        Args:
            name: Display name, and the `/slash-command` that invokes it.
            path: Directory the skill was loaded from. Resolves
                `companion_files` and any relative path in the content; pass the
                directory the skill should read relative to.
            description: What the skill is for. This is what the model matches
                on when deciding to activate it, so describe the *work*, not the
                topic.
            model_invocable: Whether the model may activate it on its own.
                False makes it user-invocable only.
            user_invocable: Whether it appears in the `/` menu.
            argument_hint: Placeholder shown in autocomplete, e.g. `"[filename]"`.
            allowed_tools: Tool names usable without permission while the skill
                is active, e.g. `["Read", "Grep"]`.
            model: Model override applied while the skill runs.
            context: Where it runs. `"fork"` runs it in a sub-agent instead of
                the current context.
            agent: Agent type to use when `context` forks, e.g. `"Explore"`.
            content: The skill body. Mutually exclusive with `content_factory`.
            content_factory: Callable returning the body, for content that must
                be built at activation time rather than at registration.
            companion_files: Paths, relative to `path`, that the skill's content
                refers to and that travel with it.
            preload: Skill names whose bodies render with this skill, ahead of
                its own. A dependency loads in the same response, so activating
                it costs no extra round trip.
        """
        self.name = name
        self.path = path
        self.description = description
        self.model_invocable = model_invocable
        self.user_invocable = user_invocable
        self.argument_hint = argument_hint
        self.allowed_tools = allowed_tools or []
        self.model = model
        self.context = context
        self.agent = agent
        self.content = content
        self.content_factory = content_factory
        self.companion_files = companion_files or []
        self.preload = preload or []


_built_managers: "weakref.WeakSet[SkillManager]" = weakref.WeakSet()
"""Every manager this process built, alive as long as someone holds it."""


def remember_skill_manager(manager: "SkillManager") -> None:
    """Record a manager a skill can be activated from.

    A supplied `SkillManager` reaches the model through
    `create_activate_skill_tool` or `get_skill_custom_command`, and compaction
    asks whether a name is real before re-attaching its body: a manager it has
    never heard of would make a body the model was given look invented.
    Every construction path is covered because the manager registers itself.
    """
    _built_managers.add(manager)


class SkillManager:
    """Discover and resolve skills against a `SkillRegistry`.

    Manual `add_skill`/`set_skills` registrations survive a later scan.
    """

    def __init__(
        self,
        root_dir: str = ".",
        search_dirs: list[str | Path] | None = None,
        max_depth: int = 2,
        ignore_dirs: list[str] | None = None,
        registry: SkillRegistry | None = None,
    ):
        """Create a skill manager over *registry*.

        Args:
            root_dir: Directory the project-level search starts from.
            search_dirs: Explicit directories to scan, replacing the defaults
                derived from `root_dir`.
            max_depth: How many directory levels below each search directory to
                descend.
            ignore_dirs: Directory names skipped while scanning.
            registry: The canonical `SkillRegistry` to read and write. A fresh
                registry is created when `None`, giving an isolated view.
        """
        self._registry = registry if registry is not None else SkillRegistry()
        self._root_dir = root_dir
        self._search_dirs = search_dirs
        self._max_depth = max_depth
        self._ignore_dirs = IGNORE_DIRS if ignore_dirs is None else ignore_dirs
        self._scanned = False
        self._scan_results: dict[str, Skill] = {}
        # Every manager is a possible source of an activation, and compaction
        # asks this set before it re-attaches a body (see `has_skill`).
        remember_skill_manager(self)

    @property
    def registry(self) -> SkillRegistry:
        """The canonical collection this manager reads and writes."""
        return self._registry

    @property
    def search_dirs(self) -> list[str | Path]:
        """Directories scanned for skills, in priority order (override or defaults)."""
        if self._search_dirs is not None:
            return list(self._search_dirs)
        return self._default_search_dirs()

    @search_dirs.setter
    def search_dirs(self, value: list[str | Path] | None) -> None:
        self._search_dirs = value
        self._scanned = False

    def reload(self):
        """Force re-scan skills. Use after CFG changes or skill file updates.

        Manual registrations survive; only the discovered layer is refreshed.
        """
        self._scanned = False
        self._registry.clear_discovered()
        self._ensure_scanned()

    def scan(self, search_dirs: list[str | Path] | None = None) -> list[Skill]:
        """Discover skills on disk, replacing anything previously discovered.

        Manually-registered skills are kept; a manual registration wins a
        name collision with a discovered one.

        Args:
            search_dirs: Directories to scan. Defaults to `self.search_dirs`.

        Returns:
            Every skill in the effective collection, in discovery order.
        """
        self._registry.clear_discovered()
        self._scan_results = {}
        target_search_dirs = (
            search_dirs if search_dirs is not None else self.search_dirs
        )
        # Only the manager over the process's registry may say which skills
        # exist: bounding the pass drops the hooks of every skill it did not
        # find, so an isolated manager's scan would wipe the process's hooks.
        owns_hooks = self._registry is skill_registry
        if owns_hooks:
            start_skill_scan()
        try:
            # Later directories override earlier ones on a name collision.
            for search_dir in target_search_dirs:
                self._scan_dir(Path(search_dir), max_depth=self._max_depth)
        finally:
            if owns_hooks:
                finish_skill_scan()
        self._registry.set_discovered(list(self._scan_results.values()))
        self._scanned = True
        return self.get_skills()

    _SKILL_ASSET = "skills"
    _PLUGIN_ASSET = "plugins"
    _SYNCED_ASSET = "synced"

    def add_skill(self, skill: Skill):
        """Manually register a skill. Survives a later scan/reload."""
        self._registry.add_skill(skill)

    def remove_skill(self, name: str) -> None:
        """Drop a skill by name from the collection (manual and discovered)."""
        self._ensure_scanned()
        self._registry.remove_skill(name)

    def set_skills(self, skills):
        """Replace the whole collection with *skills*.

        *skills* may be a list of `Skill` or a deferred callable returning
        one. Like `add_skill`, this registration survives a later scan.
        """
        self._registry.set_skills(skills)

    def get_skills(self) -> list[Skill]:
        """Return all skills, scanning lazily on first call."""
        self._ensure_scanned()
        return self._registry.get_skills()

    def get_skill(self, name: str) -> Skill | None:
        """Look up one skill by registry key, own name, or path; None if absent."""
        self._ensure_scanned()
        return self._registry.get_skill(name)

    def get_skill_content(self, name: str) -> str | None:
        """Return a skill's instruction text, or None if the skill is unknown."""
        self._ensure_scanned()
        skill = self.get_skill(name)
        if not skill:
            return None

        if skill.content:
            return skill.content

        if skill.content_factory:
            try:
                return skill.content_factory()
            except Exception as e:
                return f"Error executing skill factory: {e}"

        try:
            # `utf-8-sig` drops a leading BOM; a BOM in a `SKILL.md` would
            # otherwise hide its opening `---` and silently skip frontmatter.
            with open(skill.path, "r", encoding="utf-8-sig") as f:
                return f.read()
        except Exception as e:
            return f"Error reading skill file: {e}"

    def _default_search_dirs(self) -> list[str | Path]:
        """Compute the default skill search directories in priority order.

        `scan` lets a later directory override an earlier one, so the list
        runs low → high:
        1. Builtin (always included, lowest priority)
        2. User home (~/.claude/, ~/.zrb/)
        3. Project traversal (filesystem root → cwd for each config dir name)
        4. Plugins from configured plugin dirs
        5. Base search directories
        6. Extra direct skill directories
        7. The root directory itself
        """
        search_dirs: list[str | Path] = []
        search_dirs.extend(self._get_builtin_dirs())
        search_dirs.extend(self._get_home_search_dirs())
        search_dirs.extend(self._get_project_search_dirs())
        search_dirs.extend(self._get_plugin_search_dirs())
        search_dirs.extend(self._get_base_search_dirs())
        search_dirs.extend(self._get_extra_skill_dirs())
        search_dirs.append(Path(self._root_dir))
        return search_dirs

    def _ensure_scanned(self):
        """Auto-scan on first access if not already scanned."""
        if not self._scanned:
            self.scan()

    def _collect_skill_and_plugin_dirs(self, root: Path) -> list[Path]:
        """Collect ``skills/``, ``skills/synced/*`` and plugin ``skills/`` under *root*.

        Synced skills come before ``skills/`` itself: the scan lets a later
        directory override an earlier one, and a skill the user wrote must beat
        the same name downloaded from claude.ai.
        """
        dirs: list[Path] = []
        skill_path = root / self._SKILL_ASSET
        if skill_path.exists() and skill_path.is_dir():
            dirs.extend(self._collect_synced_skill_dirs(skill_path))
            dirs.append(skill_path)
        dirs.extend(self._collect_plugin_skill_dirs(root / self._PLUGIN_ASSET))
        return dirs

    def _collect_synced_skill_dirs(self, skills_dir: Path) -> list[Path]:
        """``skills/synced/*`` — the claude.ai downloads, one bucket deep.

        Claude Code writes them to ``synced/<bucket>/<name>/SKILL.md``, one level
        below what the default scan reaches, so it stops at the bucket and no
        synced skill is ever loaded. Each bucket is scanned as its own root,
        which also covers a bucket-less ``synced/<name>/SKILL.md``. The walk is
        bounded by the number of buckets, not by the size of the tree.
        """
        synced_dir = skills_dir / self._SYNCED_ASSET
        if not synced_dir.is_dir():
            return []
        try:
            return [
                item
                for item in sorted(synced_dir.iterdir())
                if item.is_dir() and not item.name.startswith(".")
            ]
        except OSError:
            CFG.LOGGER.warning(
                f"Failed to scan synced skills: {synced_dir}", exc_info=True
            )
            return []

    def _collect_plugin_skill_dirs(self, plugins_dir: Path) -> list[Path]:
        """Each plugin's ``skills/`` directory under *plugins_dir*."""
        if not (plugins_dir.exists() and plugins_dir.is_dir()):
            return []
        dirs: list[Path] = []
        for plugin_dir in scan_plugin_dirs(plugins_dir):
            skill_path = plugin_dir / self._SKILL_ASSET
            if skill_path.exists() and skill_path.is_dir():
                dirs.append(skill_path)
        return dirs

    def _get_home_search_dirs(self) -> list[Path]:
        """User home directories — ~/.claude/, ~/.zrb/, and any absolute root."""
        dirs: list[Path] = []
        if not CFG.LLM_SEARCH_HOME_ENABLED:
            return dirs
        home = Path.home()
        names, roots = split_config_dir_patterns(CFG.LLM_CONFIG_DIR_NAMES)
        for root in [home / name for name in names] + roots:
            if root.exists() and root.is_dir():
                dirs.extend(self._collect_skill_and_plugin_dirs(root))
        return dirs

    def _get_project_search_dirs(self) -> list[Path]:
        """Project directories — walk root → cwd looking for config dir names.

        An absolute root is not repeated here: it belongs to the home tier, and
        appending it after a project's own dirs would let it win collisions the
        project is meant to win.
        """
        dirs: list[Path] = []
        if not CFG.LLM_SEARCH_PROJECT_ENABLED:
            return dirs
        names, _ = split_config_dir_patterns(CFG.LLM_CONFIG_DIR_NAMES)
        for project_dir in self._get_upward_dirs():
            for name in names:
                root = project_dir / name
                if root.exists() and root.is_dir():
                    dirs.extend(self._collect_skill_and_plugin_dirs(root))
        return dirs

    def _get_plugin_search_dirs(self) -> list[Path]:
        """Plugins from configured ``LLM_PLUGIN_DIRS``."""
        dirs: list[Path] = []
        for plugin_path_str in CFG.LLM_PLUGIN_DIRS:
            dirs.extend(self._collect_plugin_skill_dirs(Path(plugin_path_str)))
        return dirs

    def _get_base_search_dirs(self) -> list[Path]:
        """Base search directories and their plugins."""
        dirs: list[Path] = []
        for root_str in CFG.LLM_BASE_SEARCH_DIRS:
            root = Path(root_str)
            if root.exists() and root.is_dir():
                dirs.extend(self._collect_skill_and_plugin_dirs(root))
        return dirs

    def _get_extra_skill_dirs(self) -> list[Path]:
        """Extra direct skill directories."""
        dirs: list[Path] = []
        for dir_str in CFG.LLM_EXTRA_SKILL_DIRS:
            dir_path = Path(dir_str)
            if dir_path.exists() and dir_path.is_dir():
                dirs.append(dir_path)
        return dirs

    def _get_builtin_dirs(self) -> list[Path]:
        """Builtin skill directories: ``core_skills/`` always, ``skills/`` when
        ``CFG.LLM_BUILTIN_SKILLS_ENABLED``; missing paths are skipped."""
        base = BUILTIN_PLUGIN_DIR
        dirs: list[Path] = [base / "core_skills"]
        if CFG.LLM_BUILTIN_SKILLS_ENABLED:
            dirs.append(base / "skills")
        return [d for d in dirs if d.exists() and d.is_dir()]

    def _get_upward_dirs(self) -> list[Path]:
        """Directories from filesystem root down to ``root_dir``, in that order."""
        return get_upward_dirs(self._root_dir)

    def _scan_dir(self, directory: Path, max_depth: int):
        try:
            scan_files(
                Path(directory),
                max_depth,
                self._handle_skill_file_found,
                self._ignore_dirs,
            )
        except Exception:
            CFG.LOGGER.warning(f"Failed to scan directory: {directory}", exc_info=True)

    def _handle_skill_file_found(self, item: Path) -> None:
        full_path = str(item)
        if item.name == "SKILL.py" or item.name.endswith(".skill.py"):
            self._load_skill_from_python(full_path)
        elif item.name == "SKILL.md" or item.name.endswith(".skill.md"):
            self._load_skill_from_markdown(full_path)

    def _load_skill_from_python(self, full_path: str):
        try:
            # Named for the file, so a re-scan replaces the module it loaded
            # last time instead of leaving one more in `sys.modules`.
            digest = hashlib.sha256(str(Path(full_path).resolve()).encode())
            module_name = f"zrb_skill_{digest.hexdigest()[:16]}"
            module = load_module_from_path(module_name, full_path)
            if not module:
                return

            skill_obj = None
            if hasattr(module, "skill"):
                skill_obj = getattr(module, "skill")
            elif hasattr(module, "SKILL"):
                skill_obj = getattr(module, "SKILL")
            if not isinstance(skill_obj, Skill) and callable(
                getattr(module, "get_skill", None)
            ):
                skill_obj = module.get_skill()
            if isinstance(skill_obj, Skill):
                skill_obj.companion_files = discover_companion_files(full_path)
                self._scan_results[skill_obj.name] = skill_obj
        except Exception as e:
            CFG.LOGGER.warning(f"Failed to load Python skill from {full_path}: {e}")

    def _load_skill_from_markdown(self, full_path: str):
        try:
            # `utf-8-sig` drops a leading BOM; a BOM in a `SKILL.md` would
            # otherwise hide its opening `---` and silently skip frontmatter.
            with open(full_path, "r", encoding="utf-8-sig") as f:
                content = f.read()
            fields = _parse_skill_frontmatter(content, full_path)
            # Precedence: frontmatter `name`, then the first H1, then the
            # containing directory's name.
            name = (
                fields.pop("name", None)
                or get_first_heading(content)
                or os.path.basename(os.path.dirname(full_path))
            )
            # A later scan directory overrides an earlier one with this name.
            self._scan_results[name] = Skill(
                name=name,
                path=full_path,
                content=content,
                companion_files=discover_companion_files(full_path),
                **fields,
            )
        except Exception as e:
            CFG.LOGGER.warning(f"Failed to load Markdown skill from {full_path}: {e}")


skill_manager = SkillManager(registry=skill_registry)


def has_skill(name: str) -> bool:
    """True when a skill *name* can be activated in this process.

    The global registry answers first; every other manager this process built
    answers after it. Weak references, so a manager built for one call does not
    keep its skills resolvable for the process's lifetime.
    """
    if skill_manager.get_skill(name) is not None:
        return True
    return any(manager.get_skill(name) is not None for manager in list(_built_managers))


def _parse_skill_frontmatter(content: str, full_path: str) -> dict:
    """The `Skill` fields a markdown skill's YAML frontmatter declares.

    Malformed frontmatter yields defaults rather than dropping the skill; `name`
    is present only when the frontmatter set it.
    """
    fields: dict = {
        "description": "No description",
        "model_invocable": True,
        "user_invocable": True,
        "argument_hint": None,
        "allowed_tools": [],
        "model": None,
        "context": None,
        "agent": None,
        "preload": [],
    }
    # A leading BOM is metadata, not content: tolerate it here too, so a caller
    # that read the file as plain UTF-8 still gets its frontmatter.
    content = content.removeprefix("\ufeff")
    if not content.startswith("---"):
        return fields
    try:
        frontmatter, _ = parse_frontmatter(content)
    except Exception:
        CFG.LOGGER.warning(
            f"Failed to parse YAML frontmatter in {full_path}", exc_info=True
        )
        return fields
    try:
        if "name" in frontmatter:
            fields["name"] = frontmatter["name"]
        fields["description"] = frontmatter.get("description", fields["description"])
        fields["model_invocable"] = not frontmatter.get(
            "disable-model-invocation", False
        )
        fields["user_invocable"] = frontmatter.get("user-invocable", True)
        fields["argument_hint"] = frontmatter.get("argument-hint")
        fields["allowed_tools"] = _parse_allowed_tools(frontmatter.get("allowed-tools"))
        fields["preload"] = _parse_name_list(frontmatter.get("preload"))
        for key in ("model", "context", "agent"):
            fields[key] = frontmatter.get(key)
        apply_skill_frontmatter_hooks(hook_manager, frontmatter.get("hooks"), full_path)
    except Exception:
        CFG.LOGGER.warning(
            f"Failed to parse YAML frontmatter in {full_path}", exc_info=True
        )
    return fields


def _parse_allowed_tools(raw: "str | list[str] | None") -> list[str]:
    """`allowed-tools` as a list, from either a comma-separated string or a list."""
    if isinstance(raw, str):
        return [tool.strip() for tool in raw.split(",")]
    if isinstance(raw, list):
        return raw
    return []


def _parse_name_list(raw: "str | list[str] | None") -> list[str]:
    """`preload` as a list of skill names, from a comma-separated string or a list."""
    if isinstance(raw, str):
        return [name.strip() for name in raw.split(",") if name.strip()]
    if isinstance(raw, list):
        return [str(name).strip() for name in raw if str(name).strip()]
    return []
