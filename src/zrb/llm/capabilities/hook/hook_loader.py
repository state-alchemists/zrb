"""Where hook declarations are looked for, in priority order.

Plugin directories first, then the user's global config, then each project
directory from root to cwd, then `CFG.HOOKS_DIRS`; duplicates are dropped and the
first occurrence wins. `get_plugin_root_for_path` names the plugin a discovered
file came from, exported to it as `CLAUDE_PLUGIN_ROOT`. Reading and parsing what
these paths hold is `hook.manager`'s job.
"""

import logging
from pathlib import Path

from zrb.config.config import CFG
from zrb.util.dir_search import (
    BUILTIN_PLUGIN_DIR,
    get_upward_dirs,
    split_config_dir_patterns,
)

logger = logging.getLogger(__name__)


def get_search_directories() -> list[str | Path]:
    """Get all hook search directories/files in priority order.

    Priority (high → low):
    0. Default plugin (llm_plugin) + user plugins
    1. User global config (~/.claude/, ~/.zrb/)
    2. Project directories (root → cwd)
    3. Custom directories from CFG.HOOKS_DIRS
    """
    dirs: list[str | Path] = []
    dirs.extend(_get_plugin_hook_dirs())
    dirs.extend(_get_home_hook_dirs())
    dirs.extend(_get_project_hook_dirs())
    dirs.extend(_get_custom_hook_dirs())
    return _dedup_paths(dirs)


def get_plugin_root_for_path(path: str | Path) -> str | None:
    """The plugin directory *path* was discovered under, or `None`.

    Exported to plugin hooks as `CLAUDE_PLUGIN_ROOT`, as Claude Code does.
    """
    try:
        resolved = Path(path).resolve()
    except Exception:
        return None
    candidates = [BUILTIN_PLUGIN_DIR] + [Path(p) for p in CFG.LLM_PLUGIN_DIRS]
    for root in candidates:
        try:
            resolved_root = root.resolve()
        except Exception:
            continue
        if resolved == resolved_root or resolved_root in resolved.parents:
            return str(resolved_root)
    return None


def _zrb_dir_name() -> str:
    """The Zrb config directory name, read lazily from CFG."""
    return f".{CFG.ROOT_GROUP_NAME}"


def _dedup_paths(paths: list[str | Path]) -> list[str | Path]:
    """Drop duplicate paths (by resolved path), keeping the first occurrence.

    ``$HOME`` is reached by both the home tier and the project upward-walk.
    """
    seen: set[str] = set()
    unique: list[str | Path] = []
    for path in paths:
        try:
            key = str(Path(path).resolve())
        except Exception:
            # Broken symlink or permission error: dedup on the literal.
            key = str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def _collect_hook_paths(base_dir: Path) -> list[str | Path]:
    """Hook config under *base_dir*, for every configured config dir name.

    A name in ``LLM_CONFIG_DIR_NAMES`` is looked for under *base_dir*: the Zrb
    one is read as ``hooks.json`` / ``hooks/``, every other as Claude Code's
    config directory. The Zrb directory is always read, listed or not — it is
    zrb's own, not the user's to switch off.
    """
    names, _ = split_config_dir_patterns(CFG.LLM_CONFIG_DIR_NAMES)
    zrb_name = _zrb_dir_name()
    paths: list[str | Path] = []
    for name in names:
        root = base_dir / name
        if name == zrb_name:
            paths.extend(_collect_zrb_hook_paths(root))
        else:
            paths.extend(_collect_claude_hook_paths(root))
    if zrb_name not in names:
        paths.extend(_collect_zrb_hook_paths(base_dir / zrb_name))
    return paths


def _collect_claude_hook_paths(root: Path) -> list[str | Path]:
    """Claude Code's hook config directly under *root*.

    *root* is the Claude config directory itself — ``~/.claude``, or whatever
    ``$CLAUDE_CONFIG_DIR`` points at.
    """
    paths: list[str | Path] = []
    hooks_file = root / "hooks.json"
    if hooks_file.is_file():
        paths.append(hooks_file)
    hooks_dir = root / "hooks"
    if hooks_dir.is_dir():
        paths.append(hooks_dir)
    # Claude Code also registers hooks under a "hooks" key in settings*.json
    # (where tools like peon-ping install themselves); other keys are ignored.
    for settings_name in ("settings.json", "settings.local.json"):
        settings_file = root / settings_name
        if settings_file.is_file():
            paths.append(settings_file)
    return paths


def _collect_zrb_hook_paths(root: Path) -> list[str | Path]:
    """Zrb's own ``hooks.json`` and ``hooks/`` directly under *root*."""
    paths: list[str | Path] = []
    hooks_file = root / "hooks.json"
    if hooks_file.is_file():
        paths.append(hooks_file)
    hooks_dir = root / "hooks"
    if hooks_dir.is_dir():
        paths.append(hooks_dir)
    return paths


def _get_plugin_hook_dirs() -> list[str | Path]:
    """Default plugin (llm_plugin) and user plugin hook directories."""
    paths: list[str | Path] = []

    default_plugin_path = BUILTIN_PLUGIN_DIR
    if default_plugin_path.exists() and default_plugin_path.is_dir():
        hooks_path = default_plugin_path / "hooks"
        if hooks_path.exists() and hooks_path.is_dir():
            paths.append(hooks_path)
        hooks_file = default_plugin_path / "hooks.json"
        if hooks_file.exists() and hooks_file.is_file():
            paths.append(hooks_file)

    for plugin_path_str in CFG.LLM_PLUGIN_DIRS:
        plugin_path = Path(plugin_path_str)
        if plugin_path.exists() and plugin_path.is_dir():
            hooks_path = plugin_path / "hooks"
            if hooks_path.exists() and hooks_path.is_dir():
                paths.append(hooks_path)
            hooks_file = plugin_path / "hooks.json"
            if hooks_file.exists() and hooks_file.is_file():
                paths.append(hooks_file)

    return paths


def _get_home_hook_dirs() -> list[str | Path]:
    """User global config — ~/.claude/, ~/.zrb/, and any absolute config root."""
    try:
        paths = _collect_hook_paths(Path.home())
        _, roots = split_config_dir_patterns(CFG.LLM_CONFIG_DIR_NAMES)
        for root in roots:
            paths.extend(_collect_claude_hook_paths(root))
        return paths
    except Exception:
        # Hook discovery must never abort startup (e.g. HOME unset).
        logger.warning("Failed to search global hook directories", exc_info=True)
        return []


def _get_project_hook_dirs() -> list[str | Path]:
    """Project directories — walk root → cwd looking for hook configs."""
    try:
        paths: list[str | Path] = []
        for project_dir in get_upward_dirs(Path.cwd()):
            paths.extend(_collect_hook_paths(project_dir))
        return paths
    except Exception:
        logger.warning("Failed to search project hook directories", exc_info=True)
        return []


def _get_custom_hook_dirs() -> list[str | Path]:
    """Custom directories from ``CFG.HOOKS_DIRS``."""
    return [Path(d) for d in CFG.HOOKS_DIRS]
