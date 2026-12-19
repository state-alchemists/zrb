"""Companion-file discovery and formatting for skills."""

import os
from pathlib import Path

from zrb.util.asset_scanner import IGNORE_DIRS

# A skill's bundled files are a handful; the bound is for a directory that is
# really a checkout.
_MAX_COMPANION_DEPTH = 5
_MAX_COMPANION_FILES = 200


def discover_companion_files(skill_path: str) -> list[str]:
    """Discover companion files recursively for dedicated-directory skills.

    Only for ``SKILL.md``/``SKILL.py``; flat ``*.skill.md`` files share a directory.
    """
    skill_file = Path(skill_path)
    if skill_file.name not in ("SKILL.md", "SKILL.py"):
        return []
    skill_dir = skill_file.parent
    if not skill_dir.is_dir():
        return []
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(skill_dir):
        directory = Path(dirpath)
        depth = len(directory.relative_to(skill_dir).parts)
        # Skip what a scan skips (`.git`, `node_modules`, `.venv`...), and stop
        # descending: a skill directory must not cost an unbounded walk.
        dirnames[:] = (
            []
            if depth >= _MAX_COMPANION_DEPTH
            else sorted(
                d for d in dirnames if not d.startswith(".") and d not in IGNORE_DIRS
            )
        )
        for name in sorted(filenames):
            file_path = directory / name
            if name in ("SKILL.md", "SKILL.py") or not file_path.is_file():
                continue
            found.append(file_path.relative_to(skill_dir).as_posix())
            if len(found) >= _MAX_COMPANION_FILES:
                return sorted(found)
    return sorted(found)


def format_companion_file_lines(companion_files: list[str]) -> list[str]:
    """Format companion file paths into lines grouped by directory (empty for none)."""
    if not companion_files:
        return []
    groups: dict[str, list[str]] = {}
    standalone: list[str] = []
    for f in companion_files:
        parts = f.split("/")
        if len(parts) > 1:
            group = parts[0]
            groups.setdefault(group, []).append(f)
        else:
            standalone.append(f)
    lines = [""]
    lines.append("Companion files available in this directory:")
    for f in sorted(standalone):
        lines.append(f"  {f}")
    for group in sorted(groups):
        lines.append(f"  {group}/")
        for f in sorted(groups[group]):
            lines.append(f"    {f.split('/', 1)[1]}")
    return lines
