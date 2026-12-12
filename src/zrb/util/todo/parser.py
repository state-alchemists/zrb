"""todo.txt format: parsing, serialization, and TodoTaskModel selection."""

from __future__ import annotations

import datetime
import re

from zrb.util.file import read_file, write_file
from zrb.util.string.name import get_random_name
from zrb.util.todo.model import TodoTaskModel

TODO_TXT_PATTERN = re.compile(
    r"^(?:(?P<status>x)\s+)?"  # Completion mark, which must end at a space
    r"(?:\((?P<priority>[A-Z])\)\s+)?"  # Optional priority (e.g., '(A)')
    r"(?P<date1>\d{4}-\d{2}-\d{2})?\s*"  # Optional first date
    r"(?P<date2>\d{4}-\d{2}-\d{2})?\s*"  # Optional second date
    r"(?P<description>.*?)$"  # Main description
)


def cascade_todo_task(todo_task: "TodoTaskModel"):
    """Populate default `creation_date` and `keyval['id']` if missing."""
    if todo_task.creation_date is None:
        todo_task.creation_date = datetime.date.today()
    if "id" not in todo_task.keyval:
        todo_task.keyval["id"] = get_random_name()
    return todo_task


def select_todo_task(
    todo_list: list["TodoTaskModel"], keyword: str
) -> "TodoTaskModel | None":
    """Pick a todo task by ID or description: exact match first, then partial."""
    k = keyword.lower().strip()
    # An empty keyword is contained in every id and description; selecting on
    # it would complete whichever task happens to come first.
    if k == "":
        return None
    for todo_task in todo_list:
        if k == todo_task.keyval.get("id", "").lower().strip():
            return todo_task
    for todo_task in todo_list:
        if k == todo_task.description.lower().strip():
            return todo_task
    for todo_task in todo_list:
        if k in todo_task.keyval.get("id", "").lower().strip():
            return todo_task
    for todo_task in todo_list:
        if k in todo_task.description.lower().strip():
            return todo_task
    return None


def load_todo_list(todo_file_path: str) -> list["TodoTaskModel"]:
    """Load and sort todo tasks from a todo.txt file."""
    todo_lines = read_file(todo_file_path).strip().split("\n")
    todo_list: list["TodoTaskModel"] = []
    for todo_line in todo_lines:
        todo_line = todo_line.strip()
        if todo_line == "":
            continue
        todo_list.append(line_to_todo_task(todo_line))
    todo_list.sort(
        key=lambda task: (
            task.completed,
            task.priority if task.priority else "Z",
            task.projects[0] if task.projects else "zzz",
            task.creation_date if task.creation_date else datetime.date.max,
        )
    )
    return todo_list


def save_todo_list(todo_file_path: str, todo_list: list["TodoTaskModel"]):
    """Serialize and write `todo_list` to `todo_file_path`."""
    write_file(
        todo_file_path, [todo_task_to_line(todo_task) for todo_task in todo_list]
    )


def line_to_todo_task(line: str) -> "TodoTaskModel":
    """Parse a single todo.txt line into a `TodoTaskModel`."""

    match = TODO_TXT_PATTERN.match(line)
    if not match:
        raise ValueError(f"Invalid todo.txt line: {line}")
    groups = match.groupdict()
    is_completed = groups["status"] == "x"
    date1 = _parse_date(groups["date1"])
    date2 = _parse_date(groups["date2"])
    completion_date, creation_date = None, None
    if date2 is None:
        creation_date = date1
    else:
        completion_date = date1
        creation_date = date2

    raw_description = groups["description"] or ""
    description, projects, contexts, keyval = _split_description(raw_description)
    return TodoTaskModel(
        priority=groups["priority"],
        completed=is_completed,
        description=description,
        projects=projects,
        contexts=contexts,
        keyval=keyval,
        creation_date=creation_date,
        completion_date=completion_date,
    )


def _parse_date(date_str: str | None) -> datetime.date | None:
    """Parse a YYYY-MM-DD string. Returns None if `date_str` is None."""
    if date_str:
        return datetime.date.fromisoformat(date_str)
    return None


def _split_description(
    description_text: str,
) -> tuple[str, list[str], list[str], dict[str, str]]:
    """Separate todo.txt tags from a description, keeping the rest as text.

    A tag is a whole whitespace-delimited token: `+project` and `@context` must
    open one, and a `key:value` pair needs a non-numeric key and a value that
    does not open with `//`. Text such as `C++`, `Bob@example.com` or `10:30` is
    not a tag, so it stays in the description and survives a round trip.
    """
    projects: list[str] = []
    contexts: list[str] = []
    keyval: dict[str, str] = {}
    kept_spans: list[tuple[int, int]] = []
    for token_match in re.finditer(r"\S+", description_text):
        token = token_match.group()
        if token.startswith("+") and len(token) > 1:
            projects.append(token[1:])
        elif token.startswith("@") and len(token) > 1:
            contexts.append(token[1:])
        elif _is_keyval_token(token):
            key, val = token.split(":", 1)
            keyval[key] = val
        else:
            kept_spans.append(token_match.span())
    return _join_kept_text(description_text, kept_spans), projects, contexts, keyval


def _join_kept_text(description_text: str, kept_spans: list[tuple[int, int]]) -> str:
    """Rebuild the description around the tags cut out of `description_text`.

    The text's own spacing is kept, so an intentional double space survives a
    save. A gap that held a removed tag collapses to a single space, because
    `todo_task_to_line` writes the tags back at the end of the line.
    """
    if len(kept_spans) == 0:
        return ""
    first_start, first_end = kept_spans[0]
    parts = [description_text[first_start:first_end]]
    for previous_span, current_span in zip(kept_spans, kept_spans[1:]):
        gap = description_text[previous_span[1] : current_span[0]]
        parts.append(gap if gap.strip() == "" else " ")
        parts.append(description_text[current_span[0] : current_span[1]])
    return "".join(parts)


def _is_keyval_token(token: str) -> bool:
    """Whether `token` is a `key:value` pair rather than description text.

    A bare number before the colon reads as a time of day, and a value opening
    with `//` reads as the host of a URL; neither is a key/value pair.
    """
    if ":" not in token:
        return False
    key, val = token.split(":", 1)
    if key == "" or val == "":
        return False
    if key.isdigit():
        return False
    return not val.startswith("//")


def todo_task_to_line(task: "TodoTaskModel") -> str:
    """Serialize a `TodoTaskModel` back to its todo.txt line."""
    parts = []
    if task.completed:
        parts.append("x")
    if task.priority:
        parts.append(f"({task.priority})")
    if task.completion_date:
        parts.append(task.completion_date.isoformat())
    if task.creation_date:
        parts.append(task.creation_date.isoformat())
    parts.append(task.description)
    for project in task.projects:
        parts.append(f"+{project}")
    for context in task.contexts:
        parts.append(f"@{context}")
    for key, val in task.keyval.items():
        parts.append(f"{key}:{val}")
    return " ".join(parts)
