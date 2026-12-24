"""Which bare executable names exist on ``$PATH``: one listing per directory."""

import os


def find_names_on_path(wanted: set[str]) -> set[str]:
    """Which bare names in *wanted* plausibly exist on ``$PATH`` (normcase-d).

    A loose prefilter for ``shutil.which`` (``gopls`` matches ``gopls.exe``):
    a false positive costs one ``which`` call, a false negative hides a server.
    Searches where ``which`` would: unset ``$PATH`` means ``CS_PATH`` plus
    ``os.defpath``; ``PATH=""`` means nowhere (bpo-35755); an empty entry means
    the cwd. A listing error other than missing/not-a-dir returns every name.
    """
    search_path = _resolve_search_path()
    if not search_path:
        return set()
    targets = {os.path.normcase(name) for name in wanted}
    found: set[str] = set()
    seen: set[str] = set()
    for entry in search_path.split(os.pathsep):
        directory = entry or os.curdir
        if directory in seen:
            continue
        seen.add(directory)
        try:
            names = os.listdir(directory)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return targets
        for name in names:
            name = os.path.normcase(name)
            if name in targets:
                found.add(name)
                continue
            stem = os.path.splitext(name)[0]
            if stem in targets:
                found.add(stem)
    return found


def _resolve_search_path() -> str:
    search_path = os.environ.get("PATH")
    if search_path is not None:
        return search_path
    try:
        configured_default = os.confstr("CS_PATH")
    except (AttributeError, ValueError):
        configured_default = None
    return os.pathsep.join(
        dict.fromkeys(filter(None, (configured_default, os.defpath)))
    )
