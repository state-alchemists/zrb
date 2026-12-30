"""Write `docs/contributing/feature-index.md`: every source file, per feature.

A feature here is split across layers: dictation has files under `presentation/`,
`contracts/`, `config/mixins/` and `builtin/`, and the hand-written maps can only
sample it. This script lists every file under `src/zrb` that a feature's patterns
match, grouped by layer, so "show me every file for feature X" has one answer that
cannot go stale. `test/architecture/test_feature_index.py` regenerates the page in
memory and fails when the checked-in copy differs, or when a feature matches no file.

    python scripts/build_feature_index.py

A feature is a name, a one-line description and regular expressions searched (not
matched from the start) against each path relative to `src/zrb`, written with `/`.
A file may belong to several features. Choose patterns that name the feature, not
a word it happens to share with another.

A feature may also name `wired_by`: regular expressions for the identifiers that
switch it on from elsewhere (`enable_dictation` in `builtin/llm/chat.py`). A `.py`
file outside the feature is listed apart, as "Wired in elsewhere", when its syntax
tree imports or calls a name a pattern matches: it wires the feature in rather than
implements it. A mention in a comment, a docstring or a string constant does not
count, and neither does a definition.
"""

from __future__ import annotations

import ast
import functools
import os
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "zrb"
OUTPUT = ROOT / "docs" / "contributing" / "feature-index.md"
REGENERATE_COMMAND = "python scripts/build_feature_index.py"

# Directories under which `llm/` paths are grouped by their second component too:
# `llm/` holds the five layers, and a path states its layer.
LAYERED_TOP_LEVEL = "llm"
TOP_LEVEL_GROUP = "(top level)"


@dataclass(frozen=True)
class Feature:
    """One feature: what to call it, what it is, and which paths are its files."""

    name: str
    description: str
    patterns: tuple[str, ...]
    wired_by: tuple[str, ...] = ()


FEATURES: tuple[Feature, ...] = (
    Feature(
        "Dictation",
        "Speech-to-text chat input: microphone capture, backends, barge-in and the face page's remote microphone.",
        (r"dictation", r"barge_in", r"remote_microphone", r"multimodal_audio"),
        wired_by=(r"\benable_dictation\b",),
    ),
    Feature(
        "Speech",
        "Replies read aloud: text-to-speech backends, playback, and the audio helpers dictation shares.",
        (
            r"presentation/speech/",
            r"speech_(repair|structured)",
            r"mixins/llm/speech",
            r"contracts/util/(spoken|audio_|portaudio)",
            r"remote_output_stream",
        ),
        wired_by=(r"\benable_speech\b",),
    ),
    Feature(
        "Voice backends",
        "The Pipecat STT/TTS service registry that dictation and speech select their backend from.",
        (r"presentation/voice/", r"mixins/llm/voice"),
    ),
    Feature(
        "Emotion",
        "The reply's and the prompt's emotion, fired as a hook for the face page.",
        (r"emotion",),
        wired_by=(r"\benable_emotion\b",),
    ),
    Feature(
        "Camera and screenshot",
        "The `/photo` and `/screenshot` chat inputs and their capture backends.",
        (r"presentation/(camera|screenshot)/", r"mixins/llm/(camera|screenshot)"),
        wired_by=(r"\benable_(camera|screenshot)\b",),
    ),
    Feature(
        "Typed input",
        "A line typed on the face page's text box, delivered to the chat as a user turn.",
        (r"presentation/typed/", r"face_server/remote_typed"),
        wired_by=(r"\benable_typed_input\b",),
    ),
    Feature(
        "Memory",
        "The persistent store behind Remember, Forget and SearchMemory, its recall and its reviewer.",
        (r"memory",),
    ),
    Feature(
        "Compaction and summarizing",
        "Two-tier conversation summarization, idle compaction and the verbatim archive.",
        (
            r"engine/summarizer/",
            r"engine/agent/summarizer",
            r"shared/markdown/(conversational|message)_summarizer",
            r"compaction",
            r"verbatim_archive",
            r"mixins/llm/summarization",
        ),
    ),
    Feature(
        "History manager",
        "Conversation persistence, naming, edits and repair of stored messages.",
        (
            r"capabilities/history_manager/",
            r"contracts/util/history_",
            r"orchestration/task/history",
            r"mixins/llm/history",
            r"runner/chat/chat_session_history",
        ),
    ),
    Feature(
        "Transcript search",
        "Search every recorded conversation for an exchange the derived store does not hold, read from the transcript files on the call.",
        (r"transcript_search", r"tool/transcript\.py"),
    ),
    Feature(
        "Hooks",
        "Claude-compatible lifecycle hooks, and the built-in hooks (finish nudge, memory) that use them.",
        (
            r"capabilities/hook/",
            r"mixins/hooks",
            r"engine/agent/(hook_agent|tool_hooks)",
            r"hook_result_extractor",
        ),
    ),
    Feature(
        "Sub-agents and delegation",
        "Sub-agent definitions, discovery, live sessions, the delegate tools and parallel fan-out.",
        (
            r"orchestration/subagent/",
            r"capabilities/tool/delegate/",
            r"shared/(sub_agent_build|subagent_turn|delegation_api)",
            r"subagent_session_naming",
            r"resumed_session",
            r"\.agent\.md$",
        ),
    ),
    Feature(
        "Approval and permissions",
        "Tool-call approval channels, the permission ruleset, tool policies and the shell judge.",
        (
            r"approval",
            r"permission",
            r"tool_policy",
            r"shell_judge",
            r"judge_(state|note)",
            r"read_only_",
            r"ui/default/confirmation",
            r"ui/base/confirmation_state",
        ),
    ),
    Feature(
        "Sandbox",
        "The opt-in filesystem sandbox: policy, state and the bwrap and seatbelt back ends.",
        (r"capabilities/sandbox/", r"mixins/llm/sandbox"),
    ),
    Feature(
        "Snapshots and rewind",
        "Filesystem snapshots of a turn's changes and the `/rewind` commands that restore them.",
        (
            r"capabilities/snapshot/",
            r"mixins/llm/snapshot",
            r"rewind_commands",
            r"ui/turn_snapshot",
        ),
    ),
    Feature(
        "Worktrees",
        "Git worktree arguments for tools and the isolated worktrees a fan-out child works in.",
        (r"worktree", r"fan_out_isolation", r"delegate/git_probe"),
    ),
    Feature(
        "LSP",
        "Language-server clients and the tools that query them.",
        (r"capabilities/lsp/",),
    ),
    Feature(
        "MCP",
        "Model Context Protocol servers surfaced as agent tools; one module owns it.",
        (r"mcp",),
    ),
    Feature(
        "Live context",
        "Per-turn context blocks (git state, background work) delivered into the prompt.",
        (r"live_context", r"live_delivery"),
    ),
    Feature(
        "Turn trace and request log",
        "What a turn did and what each request looked like, kept for debugging.",
        (
            r"turn_trace",
            r"tracked_spans",
            r"request_(log|shape|snapshot)",
        ),
    ),
    Feature(
        "Usage accounting",
        "Token and tool usage per model and component, logged per turn and shown by `/usage`.",
        (r"usage_log", r"custom_command/usage/"),
    ),
    Feature(
        "Prompt composition",
        "The system prompt: manager, profiles, personas and the text sections it reads by name.",
        (
            r"capabilities/prompt/",
            r"shared/prompt_text",
            r"shared/markdown/(persona|principle|profile|workflow|example)",
            r"mixins/llm/prompt",
            r"builtin/llm/system_prompt",
        ),
    ),
    Feature(
        "Skills",
        "Skill discovery, activation and the built-in skills that ship with zrb.",
        (
            r"capabilities/skill/",
            r"capabilities/tool/skill\.py",
            r"custom_command/skill_command_factory",
            r"llm_plugin/(core_)?skills/",
        ),
    ),
    Feature(
        "Slash commands",
        "Commands that answer without the model (`/usage`, `/goal`, `/todo`) and slash-command expansion.",
        (r"orchestration/custom_command/", r"mixins/llm/ui_commands"),
    ),
    Feature(
        "Goals and finish nudge",
        "The `/goal` objective, its badge and store, and the hook that nudges the agent to finish.",
        (r"goal", r"finish_nudge"),
    ),
    Feature(
        "Session messaging",
        "Messaging between separate chat sessions on one machine, and switching between them.",
        (
            r"session_message",
            r"capabilities/session_switch",
        ),
    ),
    Feature(
        "Terminal UI",
        "The prompt_toolkit chat TUI: application, layout, completion, keybindings and panels.",
        (r"presentation/ui/default/",),
    ),
    Feature(
        "Web chat runner",
        "The chat session over HTTP and server-sent events, and the chat web page.",
        (r"runner/chat/", r"web_route/chat_page/"),
    ),
    Feature(
        "Face page",
        "The page that streams the agent's face, microphone, speaker and text box to a browser.",
        (r"face_server", r"page_transport"),
    ),
    Feature(
        "Web search and browsing",
        "Search back ends, page opening and the browser tools, with their guards and settings.",
        (
            r"capabilities/tool/web/",
            r"capabilities/tool/search_tool",
            r"mixins/internet_search",
            r"mixins/llm/(browser|search)",
            r"builtin/searxng/",
        ),
    ),
    Feature(
        "Remote hosts",
        "`Host` and `Target` inventories and the fan-out executor behind `zrb remote`.",
        (r"^remote/", r"^cmd/remote", r"^builtin/remote"),
    ),
)


def source_files() -> list[str]:
    """Every file under `src/zrb`, relative to it, with `/` separators, sorted."""
    paths: list[str] = []
    for directory, subdirectories, names in os.walk(SRC):
        subdirectories[:] = [d for d in subdirectories if d != "__pycache__"]
        for name in names:
            if name.startswith(".") or name.endswith(".pyc"):
                continue
            paths.append((Path(directory) / name).relative_to(SRC).as_posix())
    return sorted(paths)


def files_of(feature: Feature, files: list[str]) -> list[str]:
    """The files any of the feature's patterns matches, in the order given."""
    compiled = [re.compile(pattern) for pattern in feature.patterns]
    return [path for path in files if any(rx.search(path) for rx in compiled)]


def wiring_of(feature: Feature, files: list[str], implementing: list[str]) -> list[str]:
    """The `.py` files outside *implementing* that import or call a `wired_by` identifier."""
    if not feature.wired_by:
        return []
    compiled = [re.compile(pattern) for pattern in feature.wired_by]
    own = set(implementing)
    root = SRC
    return [
        path
        for path in files
        if path.endswith(".py")
        and path not in own
        and any(
            rx.search(name) for name in _wired_names_for(root, path) for rx in compiled
        )
    ]


@functools.lru_cache(maxsize=None)
def _wired_names_for(root: Path, path: str) -> frozenset[str]:
    """Cached `wired_names` per `(root, path)` so repeated feature scans parse once."""
    return frozenset(wired_names((root / path).read_text(encoding="utf-8")))


def wired_names(source: str) -> set[str]:
    """The names *source* imports or calls; comments, docstrings and strings are not code."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(alias.name.rsplit(".", 1)[-1] for alias in node.names)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                names.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                names.add(node.func.attr)
    return names


def group_of(path: str) -> str:
    """The layer a file sits in: `llm/<layer>`, else its top-level directory."""
    parts = path.split("/")
    if len(parts) == 1:
        return TOP_LEVEL_GROUP
    if parts[0] == LAYERED_TOP_LEVEL and len(parts) > 2:
        return "/".join(parts[:2])
    return parts[0]


def render(features: tuple[Feature, ...] = FEATURES) -> str:
    """The whole page, deterministic for a given source tree and feature list."""
    files = source_files()
    matched = {feature.name: files_of(feature, files) for feature in features}
    lines = [
        "🔖 [Documentation Home](../README.md) > [Contributing](./) > Feature Index",
        "",
        "# Feature Index",
        "",
        f"Generated by `{REGENERATE_COMMAND}` from the feature list in that script. Do not edit this page by hand: `test/architecture/test_feature_index.py` fails when it differs from the generator's output, and the fix is to run the command and commit the result.",
        "",
        "Every file under `src/zrb/` that implements a feature, grouped by layer. Paths are relative to `src/zrb/`. A file can appear under more than one feature. For where a directory sits in the tree, use the [Code Map](code-map.md); for a symptom, the [Change Map](../architecture/change-map.md).",
        "",
        "| Feature | Files | What it is |",
        "| --- | --- | --- |",
    ]
    for feature in features:
        anchor = _anchor(feature.name)
        count = len(matched[feature.name])
        lines.append(
            f"| [{feature.name}](#{anchor}) | {count} | {feature.description} |"
        )
    for feature in features:
        paths = matched[feature.name]
        lines += ["", f"## {feature.name}", "", feature.description, ""]
        lines.append(f"{len(paths)} files.")
        groups: dict[str, list[str]] = {}
        for path in paths:
            groups.setdefault(group_of(path), []).append(path)
        for group in sorted(groups):
            lines += ["", f"**{group}** ({len(groups[group])})", ""]
            lines += [f"- `{path}`" for path in groups[group]]
        wiring = wiring_of(feature, files, paths)
        if wiring:
            lines += ["", f"**Wired in elsewhere** ({len(wiring)})", ""]
            lines += [f"- `{path}`" for path in wiring]
    lines += ["", "---", "", lines[0], ""]
    return "\n".join(lines)


def _anchor(heading: str) -> str:
    """The GitHub anchor of a `## heading`: lower-case, spaces to hyphens."""
    return re.sub(r"[^a-z0-9 -]", "", heading.lower()).replace(" ", "-")


def main() -> None:
    """Write the page."""
    OUTPUT.write_text(render(), encoding="utf-8", newline="\n")
    print(f"Feature index written to {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
