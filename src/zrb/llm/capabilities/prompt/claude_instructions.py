"""Inlining of instruction files (`AGENTS.md` and friends) into the project context.

Files are inlined most specific first under a byte budget. A file that only
points at another (`@AGENTS.md`) is skipped when its target is in the prompt.
"""

import os
import re
import stat
from pathlib import Path

from zrb.llm.contracts.util.prompt import get_path_references, neutralize_references

# Below this much room an inlined stub teaches nothing; list the file instead.
_MIN_INLINE_BYTES = 512

# How many pointer files a chain may cross before it counts as unresolved.
# A chain that long is a broken layout, not a route to rules. Treating it as
# unresolved keeps the pointer inlined, which costs a line and never loses the
# only route.
MAX_POINTER_DEPTH = 16


def inline_instructions(
    sources: list[Path], max_bytes: int
) -> tuple[list[str], set[Path], dict[Path, Path]]:
    """Inline instruction files until *max_bytes* is spent.

    Walks *sources* most specific first and stops at the first file that does not
    fit: a broader file is never inlined past a dropped narrower one, because
    that would hand the model parent-directory rules while withholding the rules
    for the directory it is editing. A budget too small to inline the nearest
    file therefore inlines nothing and lists everything.

    A file that is only a pointer (`CLAUDE.md` holding `@AGENTS.md`) is skipped
    when its target is in the prompt: what it names arrives in the target's own
    block, and its own bytes are all it contributes. A pointer whose target the
    budget drops is kept, because it is then the only route to those rules. The
    plan is taken with every pointer skipped, so skipping one can be what lets
    its target fit. A cycle names no file and can never be a route, so it is
    skipped too.

    The plan is the roomiest walk there is, so a pointer the plan kept can still
    cost its target when it comes back: every claim is checked against the final
    walk, and a pointer whose target fell out is inlined instead of described
    (`_walk_with_skips`).

    Returns the rendered blocks, the paths they cover, and the pointer files
    mapped to the file the prompt actually carries, not to the next hop.
    """
    texts = {path: _read_instruction_bytes(path, max_bytes) for path in sources}
    decoded = {path: text.decode("utf-8", "replace") for path, text in texts.items()}
    pointers = [path for path in sources if _is_pure_pointer(decoded[path])]
    next_hop = {
        path.resolve(): [
            _resolve_reference_path(match.group("path"), path.parent)
            for match in get_path_references(decoded[path])
        ]
        for path in pointers
    }
    _, without_pointers = _walk_instructions(
        sources, texts, max_bytes, skip=frozenset(pointers)
    )
    covered = {path.resolve() for path in without_pointers}
    skipped = _select_skippable_pointers(pointers, next_hop, covered)
    blocks, inlined, skipped = _walk_with_skips(sources, texts, max_bytes, skipped)
    return blocks, inlined, _resolve_pointer_targets(skipped)


def _read_instruction_bytes(path: Path, max_bytes: int) -> bytes:
    """At most *max_bytes* + 1 bytes of the file, or ``b""`` when it cannot be read.

    The read is bounded, not the whole file: the budget is the most any one file
    may contribute, so bytes past it can never reach the prompt and reading them
    first would let a large or hostile instruction file exhaust memory before
    the budget was ever consulted. One byte over is enough to tell "fits" from
    "is longer" — which is all the walk needs to know.

    The descriptor is opened with ``O_NOFOLLOW`` and judged by ``fstat``, so the
    file that was checked is the file that is read: a path swapped for a symlink
    between the listing and the read opens nothing. A hardlink is not a symlink
    and cannot be refused from the path alone, so a file with more than one link
    is declined instead — ``AGENTS.md`` hardlinked to a key is that key's bytes.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return b""
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            return b""
        return os.read(descriptor, max(max_bytes, 0) + 1)
    except OSError:
        return b""
    finally:
        os.close(descriptor)


def _is_pure_pointer(text: str) -> bool:
    """Whether *text* is nothing but `@path` references.

    A file whose whole content is `@AGENTS.md` is a pointer, not rules. Inlined,
    it would add a section header and a de-referenced path beside the target's
    own block, teaching the model nothing the listing does not already say — so
    the walk skips it, as long as skipping it costs no rules. See
    `inline_instructions`.
    """
    body = text.strip()
    if not body:
        return False
    matches = get_path_references(body)
    if not matches:
        return False
    return not _without_references(body, matches).strip()


def _without_references(body: str, matches: list[re.Match]) -> str:
    """*body* with every reference cut out, so the prose around them can be judged."""
    kept: list[str] = []
    cursor = 0
    for match in matches:
        kept.append(body[cursor : match.start()])
        cursor = match.end()
    kept.append(body[cursor:])
    return "".join(kept)


def _resolve_reference_path(reference: str, directory: Path) -> Path | None:
    """The file *reference* names, read from *directory* or from the cwd.

    Both bases are tried: a sibling `@AGENTS.md` is what the file means, while
    `expand_prompt` resolves against the cwd. The first base that lands on an
    existing file wins; a reference that lands nowhere keeps the directory's
    answer, which no plan's inlined set can contain.
    """
    expanded = Path(os.path.expanduser(reference))
    candidates: list[Path] = []
    for base in (directory, Path.cwd()):
        try:
            candidates.append((base / expanded).resolve())
        except OSError:
            continue
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0] if candidates else None


def _walk_instructions(
    sources: list[Path],
    texts: dict[Path, bytes],
    max_bytes: int,
    skip: frozenset[Path],
) -> tuple[list[str], set[Path]]:
    """Render the instruction blocks the byte budget admits, ignoring *skip*.

    Accounting is on the bytes read rather than on the decoded string: decoding
    and re-encoding can change the count — a replacement character costs three
    bytes where the cut multibyte tail cost one — and the budget is a promise
    about bytes.
    """
    blocks: list[str] = []
    inlined: set[Path] = set()
    remaining = max(max_bytes, 0)
    for path in sources:
        raw = texts.get(path, b"")
        if not raw.strip() or path in skip:
            continue
        note = ""
        if len(raw) <= remaining:
            body = raw.decode("utf-8", "replace")
            remaining -= len(raw)
        elif not inlined and remaining >= _MIN_INLINE_BYTES:
            # The most specific file is truncated rather than dropped: its rules
            # are the ones the next edit will violate.
            body = raw[:remaining].decode("utf-8", "ignore").rstrip()
            note = "\n[TRUNCATED — the file is longer than the prompt budget; read it for the rest.]"
            remaining = 0
        else:
            break
        blocks.append(
            f"#### Instructions from: `{path}`\n\n"
            f"{neutralize_references(body)}{note}"
        )
        inlined.add(path)
    return blocks, inlined


def _select_skippable_pointers(
    pointers: list[Path],
    next_hop: dict[Path, list[Path | None]],
    covered: set[Path],
) -> dict[Path, Path]:
    """The pointers whose rules the prompt already carries, and the file each names.

    Skipping is only safe when every branch the walk followed ends in a file the
    prompt holds. A branch cut short by `MAX_POINTER_DEPTH` is still a route to
    rules, so its pointer is kept whole rather than skipped for the branches that
    did resolve. A cycle names no file and can never be a route, so it is skipped
    and reported against its first hop.
    """
    skipped: dict[Path, Path] = {}
    for path in pointers:
        hops = next_hop[path.resolve()]
        leaves, cyclic, unresolved = _find_leaf_targets(
            path.resolve(), next_hop, frozenset()
        )
        if unresolved:
            continue
        if leaves and leaves <= covered:
            skipped[path] = sorted(leaves)[0]
        elif cyclic and hops and hops[0] is not None:
            skipped[path] = hops[0]
    return skipped


def _find_leaf_targets(
    target: Path,
    next_hop: dict[Path, list[Path | None]],
    seen: frozenset[Path],
    depth: int = 0,
) -> tuple[set[Path], bool, bool]:
    """Every file *target* reaches, whether the chain circles back, and whether it was cut short.

    A pointer to a pointer has no content of its own, so what it finally names is
    what the prompt would have to carry. A cycle reaches nothing: it names no
    file and can never be a route to rules. A chain deeper than
    `MAX_POINTER_DEPTH` is *unresolved* rather than empty — the difference
    matters, because a pointer naming two files, one of them in the prompt and
    one at the end of a chain this walk did not follow, may not be skipped: the
    branch that was not followed is still a route to rules.
    """
    hops = next_hop.get(target)
    if hops is None:
        return {target}, False, False
    if target in seen:
        return set(), True, False
    if depth >= MAX_POINTER_DEPTH:
        return set(), False, True
    leaves: set[Path] = set()
    cyclic = False
    for hop in hops:
        if hop is None:
            # A reference that resolves nowhere: this pointer is the only route
            # to whatever it names, so it has to stay inlined.
            return {target}, False, False
        deeper, loop, unresolved = _find_leaf_targets(
            hop, next_hop, seen | {target}, depth + 1
        )
        if unresolved:
            return set(), cyclic, True
        leaves |= deeper
        cyclic = cyclic or loop
    return leaves, cyclic, False


def _walk_with_skips(
    sources: list[Path],
    texts: dict[Path, bytes],
    max_bytes: int,
    skipped: dict[Path, Path],
) -> tuple[list[str], set[Path], dict[Path, Path]]:
    """Render the blocks, dropping a skip the final budget did not honour.

    The skip set is decided against the roomiest walk there is — the one that
    drops *every* pointer. A pointer the plan kept can still cost its target
    once it comes back: a more specific pointer whose reference resolves nowhere
    spends the bytes the plan had counted on the target, and the target falls
    out. A pointer left under a "points at" note would then name rules the prompt
    does not carry, so the claim goes, the pointer's own line comes back, and the
    walk runs again. Each pass removes at least one claim, so it ends.

    A claim naming another skipped pointer is a cycle: it never reaches a file the
    prompt could hold, and the listing already drops its note
    (`_resolve_pointer_targets`).
    """
    while True:
        blocks, inlined = _walk_instructions(
            sources, texts, max_bytes, skip=frozenset(skipped)
        )
        honoured = {
            pointer: target
            for pointer, target in skipped.items()
            if target in skipped or target in inlined
        }
        if len(honoured) == len(skipped):
            return blocks, inlined, honoured
        skipped = honoured


def _resolve_pointer_targets(pointers: dict[Path, Path]) -> dict[Path, Path]:
    """Each pointer mapped to the file the prompt carries, following the chain.

    `CLAUDE.md -> @GEMINI.md -> @AGENTS.md` is two hops, and a listing that named
    the middle file would claim something is inlined when it is not. A chain
    that circles back has no terminal file, so the pointer keeps its skip — its
    content is a reference either way — but loses its note rather than naming a
    file the prompt does not hold. A chain longer than `MAX_POINTER_DEPTH` is not
    followed either: the walk that decided the skip already treats that length as
    broken, and this walk must not be the one place that trusts it.
    """
    next_hop = {path.resolve(): target for path, target in pointers.items()}
    terminal: dict[Path, Path] = {}
    for start, first in pointers.items():
        target = _follow_pointer_chain(start, first, next_hop)
        if target is not None:
            terminal[start] = target
    return terminal


def _follow_pointer_chain(
    start: Path, first: Path, next_hop: dict[Path, Path]
) -> Path | None:
    """The file the chain from *start* ends on, or ``None`` for a cycle or a too-long chain."""
    seen = {start.resolve()}
    target: Path = first
    for _ in range(MAX_POINTER_DEPTH):
        here = target.resolve()
        if here in seen:
            return None
        seen.add(here)
        hop = next_hop.get(here)
        if hop is None:
            return target
        target = hop
    return None
