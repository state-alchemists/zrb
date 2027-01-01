"""The directories a `SkillManager` scans by default, in priority order."""

import os
from pathlib import Path

from zrb.config.config import CFG
from zrb.util.dir_search import (
    BUILTIN_PLUGIN_DIR,
    get_upward_dirs,
    scan_plugin_dirs,
    split_config_dir_patterns,
)

_SKILL_ASSET = "skills"
_PLUGIN_ASSET = "plugins"
_SYNCED_ASSET = "synced"


def get_default_skill_search_dirs(root_dir: str | Path) -> list[str | Path]:
    """Compute the default skill search directories in priority order.

    A scan lets a later directory override an earlier one, so the list
    runs low → high:
    1. Builtin (always included, lowest priority)
    2. User home (~/.claude/, ~/.zrb/)
    3. Project traversal (filesystem root → cwd for each config dir name)
    4. Plugins from configured plugin dirs
    5. Base search directories
    6. Extra direct skill directories
    7. The root directory itself

    A directory two tiers both reach is deduplicated by canonical path
    (resolving symlinks and relative segments) keeping the last — highest
    priority — occurrence so explicit tiers (``LLM_PLUGIN_DIRS``,
    ``LLM_BASE_SEARCH_DIRS``, ``LLM_EXTRA_SKILL_DIRS``, ``root_dir``) win over
    lower tiers while a home directory passed during project traversal still
    lands ahead of the project itself.
    """
    search_dirs: list[str | Path] = []
    search_dirs.extend(_get_builtin_dirs())
    search_dirs.extend(_get_home_dirs())
    search_dirs.extend(_get_project_dirs(root_dir))
    search_dirs.extend(_get_plugin_dirs())
    search_dirs.extend(_get_base_dirs())
    search_dirs.extend(_get_extra_dirs())
    search_dirs.append(Path(root_dir))
    return _dedupe_keep_last(search_dirs)


def _canonical_path(path: str | Path) -> Path:
    try:
        return Path(path).resolve()
    except OSError:
        return Path(os.path.abspath(path))


def _dedupe_keep_last(paths: list[str | Path]) -> list[str | Path]:
    """Deduplicate *paths* by canonical path, keeping each directory's last slot."""
    deduped: dict[Path, str | Path] = {}
    for path in paths:
        key = _canonical_path(path)
        deduped.pop(key, None)
        deduped[key] = path
    return list(deduped.values())


def _get_builtin_dirs() -> list[Path]:
    """Builtin skill directories: ``core_skills/`` always, ``skills/`` when
    ``CFG.LLM_BUILTIN_SKILLS_ENABLED``; missing paths are skipped."""
    base = BUILTIN_PLUGIN_DIR
    dirs: list[Path] = [base / "core_skills"]
    if CFG.LLM_BUILTIN_SKILLS_ENABLED:
        dirs.append(base / "skills")
    return [d for d in dirs if d.exists() and d.is_dir()]


def _get_home_dirs() -> list[Path]:
    """User home directories — ~/.claude/, ~/.zrb/, and any absolute root."""
    dirs: list[Path] = []
    if not CFG.LLM_SEARCH_HOME_ENABLED:
        return dirs
    home = Path.home()
    names, roots = split_config_dir_patterns(CFG.LLM_CONFIG_DIR_NAMES)
    for root in [home / name for name in names] + roots:
        if root.exists() and root.is_dir():
            dirs.extend(_collect_skill_and_plugin_dirs(root))
    return dirs


def _get_project_dirs(root_dir: str | Path) -> list[Path]:
    """Project directories — walk root → cwd looking for config dir names.

    An absolute root is not repeated here: it belongs to the home tier, and
    appending it after a project's own dirs would let it win collisions the
    project is meant to win.
    """
    dirs: list[Path] = []
    if not CFG.LLM_SEARCH_PROJECT_ENABLED:
        return dirs
    names, _ = split_config_dir_patterns(CFG.LLM_CONFIG_DIR_NAMES)
    for project_dir in get_upward_dirs(root_dir):
        for name in names:
            root = project_dir / name
            if root.exists() and root.is_dir():
                dirs.extend(_collect_skill_and_plugin_dirs(root))
    return dirs


def _get_plugin_dirs() -> list[Path]:
    """Plugins from configured ``LLM_PLUGIN_DIRS``."""
    dirs: list[Path] = []
    for plugin_path_str in CFG.LLM_PLUGIN_DIRS:
        dirs.extend(_collect_plugin_skill_dirs(Path(plugin_path_str)))
    return dirs


def _get_base_dirs() -> list[Path]:
    """Base search directories and their plugins."""
    dirs: list[Path] = []
    for root_str in CFG.LLM_BASE_SEARCH_DIRS:
        root = Path(root_str)
        if root.exists() and root.is_dir():
            dirs.extend(_collect_skill_and_plugin_dirs(root))
    return dirs


def _get_extra_dirs() -> list[Path]:
    """Extra direct skill directories."""
    dirs: list[Path] = []
    for dir_str in CFG.LLM_EXTRA_SKILL_DIRS:
        dir_path = Path(dir_str)
        if dir_path.exists() and dir_path.is_dir():
            dirs.append(dir_path)
    return dirs


def _collect_skill_and_plugin_dirs(root: Path) -> list[Path]:
    """Collect ``skills/``, ``skills/synced/*`` and plugin ``skills/`` under *root*.

    Synced skills come before ``skills/`` itself: the scan lets a later
    directory override an earlier one, and a skill the user wrote must beat
    the same name downloaded from claude.ai.
    """
    dirs: list[Path] = []
    skill_path = root / _SKILL_ASSET
    if skill_path.exists() and skill_path.is_dir():
        dirs.extend(_collect_synced_skill_dirs(skill_path))
        dirs.append(skill_path)
    dirs.extend(_collect_plugin_skill_dirs(root / _PLUGIN_ASSET))
    return dirs


def _collect_synced_skill_dirs(skills_dir: Path) -> list[Path]:
    """``skills/synced/*`` — the claude.ai downloads, one bucket deep.

    Claude Code writes them to ``synced/<bucket>/<name>/SKILL.md``, one level
    below what the default scan reaches, so it stops at the bucket and no
    synced skill is ever loaded. Each bucket is scanned as its own root,
    which also covers a bucket-less ``synced/<name>/SKILL.md``. The walk is
    bounded by the number of buckets, not by the size of the tree.
    """
    synced_dir = skills_dir / _SYNCED_ASSET
    if not synced_dir.is_dir():
        return []
    try:
        return [
            item
            for item in sorted(synced_dir.iterdir())
            if item.is_dir() and not item.name.startswith(".")
        ]
    except OSError:
        CFG.LOGGER.warning(f"Failed to scan synced skills: {synced_dir}", exc_info=True)
        return []


def _collect_plugin_skill_dirs(plugins_dir: Path) -> list[Path]:
    """Each plugin's ``skills/`` directory under *plugins_dir*."""
    if not (plugins_dir.exists() and plugins_dir.is_dir()):
        return []
    dirs: list[Path] = []
    for plugin_dir in scan_plugin_dirs(plugins_dir):
        skill_path = plugin_dir / _SKILL_ASSET
        if skill_path.exists() and skill_path.is_dir():
            dirs.append(skill_path)
    return dirs
