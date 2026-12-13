"""The todo.txt task record: its fields, and the validation they carry.

A priority is one uppercase letter, and a completion date needs a creation
date beside it. The extra length a task's project, context and key/value text
adds is measured here so a rendered row can reserve room. Parsing the format is
`todo/parser`'s.
"""

import datetime
import re


class TodoTaskModel:
    def __init__(
        self,
        description: str,
        priority: str | None = "D",
        completed: bool = False,
        projects: list[str] | None = None,
        contexts: list[str] | None = None,
        keyval: dict[str, str] | None = None,
        creation_date: datetime.date | None = None,
        completion_date: datetime.date | None = None,
    ):
        if priority is not None and not re.match(r"^[A-Z]$", priority):
            raise ValueError(
                f"Invalid priority {priority!r}: must be a single uppercase "
                "letter A-Z, e.g. 'A' for todo.txt's highest priority."
            )
        if completion_date and not creation_date:
            raise ValueError(
                "creation_date must be specified if completion_date is set."
            )
        self.priority = priority
        self.completed = completed
        self.description = description
        self.projects = projects if projects is not None else []
        self.contexts = contexts if contexts is not None else []
        self.keyval = keyval if keyval is not None else {}
        self.creation_date = creation_date
        self.completion_date = completion_date

    def get_additional_info_length(self):
        """Length of the `+project`, `@context` and `key:value` text this task appends."""
        results = []
        for project in self.projects:
            results.append(f"+{project}")
        for context in self.contexts:
            results.append(f"@{context}")
        for key, val in self.keyval.items():
            results.append(f"{key}:{val}")
        return len(", ".join(results))
