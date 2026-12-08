"""The session goal store: the completion contract the finish gate holds a turn to.

The finish nudge reads a turn with a fresh-context judge and guesses whether the
job was finished. A goal writes the criterion down once, so the gate can
continue an unfinished turn from a stated fact instead of paying a model to
invent one, and so the judge that still runs compares against the same words.

One goal per session lives at ``~/.zrb/llm-goals/{session}.json``, mirroring the
todo store. The record sits here, below both `tool/` and `hook/`, because the
two capabilities share it and neither may own the other's copy.

A goal is a contract, not a plan: the objective, the observable condition that
says it is done, and the rounds spent holding the turn to it.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Literal, TypedDict, cast

from zrb.context.any_context import zrb_print
from zrb.util.string.conversion import to_safe_filename

GoalStatus = Literal["open", "complete", "blocked"]
GoalUpdate = Literal["complete", "blocked", "resume"]

DEFAULT_GOAL_SESSION = "default"
DEFAULT_GOAL_ROUNDS = 3
MIN_GOAL_ROUNDS = 1
MAX_GOAL_ROUNDS = 8

# Hex characters of the session digest in a goal file's name. Twelve is 48 bits:
# two distinct sessions cannot land on one file by accident, and the name stays
# short enough to read.
_GOAL_FILE_DIGEST_SIZE = 12

_GOAL_STATUSES: tuple[GoalStatus, ...] = ("open", "complete", "blocked")


class Goal(TypedDict):
    """One session's completion contract, as it is stored.

    `rounds_used` counts the turns the finish gate already continued for this
    goal, not the tool calls made while it was open: it is the budget the gate
    spends before it hands the verdict back to the judge.
    """

    objective: str
    done_when: str
    status: GoalStatus
    max_rounds: int
    rounds_used: int
    blocked_reason: str
    created_at: str
    updated_at: str


class GoalManager:
    """Singleton holding one goal per session, persisted to disk."""

    _instance: GoalManager | None = None
    _goals: dict[str, Goal]  # session_name -> goal
    _goal_dir: Path

    def __new__(cls) -> GoalManager:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._goals = {}
            cls._instance._goal_dir = Path.home() / ".zrb" / "llm-goals"
        return cls._instance

    @property
    def goal_dir(self) -> Path:
        """Directory goal files are persisted under."""
        return self._goal_dir

    @goal_dir.setter
    def goal_dir(self, value: Path) -> None:
        self._goal_dir = value

    @property
    def goals(self) -> dict[str, Goal]:
        """The in-memory per-session goal cache."""
        return self._goals

    @goals.setter
    def goals(self, value: dict[str, Goal]) -> None:
        self._goals = value

    def get_goal(self, session_name: str) -> Goal | None:
        """Get a session's goal (loading from disk if uncached), or None."""
        session_name = normalize_goal_session(session_name)
        if session_name in self._goals:
            return self._goals[session_name]

        goal_file = self.get_goal_file(session_name)
        if goal_file.exists():
            try:
                with open(goal_file, "r", encoding="utf-8") as f:
                    goal = _as_goal(json.load(f))
                if goal is None:
                    zrb_print(
                        f"Warning: Ignoring an unreadable goal for {session_name}.",
                        plain=True,
                    )
                    return None
                self._goals[session_name] = goal
                return goal
            except (OSError, ValueError) as e:
                zrb_print(
                    f"Warning: Failed to load goal for {session_name}: {e}", plain=True
                )
        return None

    def get_open_goal(self, session_name: str) -> Goal | None:
        """The session's goal when it is still open, else None."""
        goal = self.get_goal(session_name)
        if goal is None or goal["status"] != "open":
            return None
        return goal

    def get_goal_file(self, session_name: str) -> Path:
        """Get the file path for a session's goal.

        The readable stem is `to_safe_filename`'s output, which is lossy, so the
        digest beside it is what keeps two sessions apart: `team/a` and
        `team?a` both sanitize to `team_a`, and without the digest they would
        share one file and read each other's goal.
        """
        return self._goal_dir / f"{_goal_file_stem(session_name)}.json"

    def save_goal(self, session_name: str) -> None:
        """Save a session's goal to disk, replacing the previous file in one move.

        Written beside the target and moved onto it, so a reader never sees a
        half-written contract and a crash leaves the previous one intact.
        """
        session_name = normalize_goal_session(session_name)
        if session_name not in self._goals:
            return

        goal_file = self.get_goal_file(session_name)
        try:
            # Created here, not at import: a process that never writes a goal
            # leaves the home directory alone.
            goal_file.parent.mkdir(parents=True, exist_ok=True)
            temp_file = goal_file.with_name(goal_file.name + ".tmp")
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(self._goals[session_name], f, indent=2)
            os.replace(temp_file, goal_file)
        except (OSError, TypeError, ValueError) as e:
            zrb_print(
                f"Warning: Failed to save goal for {session_name}: {e}", plain=True
            )

    def create_goal(
        self,
        session_name: str,
        objective: str,
        done_when: str,
        max_rounds: int = DEFAULT_GOAL_ROUNDS,
    ) -> Goal:
        """Write a session's goal down, replacing any earlier one."""
        session_name = normalize_goal_session(session_name)
        now = datetime.now().isoformat()
        goal: Goal = {
            "objective": objective.strip(),
            "done_when": done_when.strip(),
            "status": "open",
            "max_rounds": _clamp_rounds(max_rounds),
            "rounds_used": 0,
            "blocked_reason": "",
            "created_at": now,
            "updated_at": now,
        }
        self._goals[session_name] = goal
        self.save_goal(session_name)
        return goal

    def update_goal(
        self, session_name: str, status: GoalUpdate, reason: str = ""
    ) -> Goal | None:
        """Move a session's goal to *status*; None when that move makes no sense.

        `resume` gives the reopened goal a fresh round budget: a person who
        explicitly reopens the contract is not asking the gate to stay quiet.
        """
        session_name = normalize_goal_session(session_name)
        goal = self.get_goal(session_name)
        if goal is None:
            return None
        if status == "resume":
            if goal["status"] == "open":
                return None
            goal["status"] = "open"
            goal["rounds_used"] = 0
            goal["blocked_reason"] = ""
        else:
            if goal["status"] != "open":
                return None
            goal["status"] = status
            goal["blocked_reason"] = reason.strip() if status == "blocked" else ""
        goal["updated_at"] = datetime.now().isoformat()
        self.save_goal(session_name)
        return goal

    def increment_rounds(self, session_name: str) -> Goal | None:
        """Charge one held round to the open goal; None past its budget."""
        session_name = normalize_goal_session(session_name)
        goal = self.get_open_goal(session_name)
        if goal is None or goal["rounds_used"] >= goal["max_rounds"]:
            return None
        goal["rounds_used"] += 1
        goal["updated_at"] = datetime.now().isoformat()
        self.save_goal(session_name)
        return goal


goal_manager = GoalManager()


def normalize_goal_session(session_name: str) -> str:
    """The session a goal is stored under: trimmed, with an empty one falling back.

    The one place both the file stem and the digest read the name, so the store,
    the tools and `goal_line()` cannot disagree about which file a session owns.
    The fallback matches the ambient session's own default, which is what an
    unnamed run already reports.
    """
    return session_name.strip() or DEFAULT_GOAL_SESSION


def _goal_file_stem(session_name: str) -> str:
    """A readable session prefix plus a digest of the exact session name.

    `to_safe_filename` is lossy — every character outside letters, digits, `-`
    and `_` becomes `_`, and no two different names are promised different
    stems. The digest is not decoration: drop it and `team/a` and `team?a` share
    `team_a.json`, so one session can load the other's goal.
    """
    normalized = normalize_goal_session(session_name)
    # The digest reads the name *before* `to_safe_filename` folds it: hashing
    # the folded stem would hash the collision back in.
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return f"{to_safe_filename(normalized)}-{digest[:_GOAL_FILE_DIGEST_SIZE]}"


def _as_goal(data: object) -> Goal | None:
    """*data* as a `Goal`, or None when it is not a usable contract.

    The file lives on the user's disk and can be edited between runs. A record
    missing the criterion is not one this store can hold a turn to.
    """
    if not isinstance(data, dict):
        return None
    objective = data.get("objective")
    done_when = data.get("done_when")
    status = data.get("status")
    if not isinstance(objective, str) or not isinstance(done_when, str):
        return None
    if status not in _GOAL_STATUSES:
        return None
    max_rounds = _clamp_rounds(data.get("max_rounds"))
    return {
        "objective": objective,
        "done_when": done_when,
        "status": cast(GoalStatus, status),
        "max_rounds": max_rounds,
        "rounds_used": _clamp_used(data.get("rounds_used"), max_rounds),
        "blocked_reason": str(data.get("blocked_reason") or ""),
        "created_at": str(data.get("created_at") or ""),
        "updated_at": str(data.get("updated_at") or ""),
    }


def _clamp_rounds(value: object) -> int:
    """*value* inside the budget the gate can honour, defaulted when not a number."""
    rounds = value if isinstance(value, int) else DEFAULT_GOAL_ROUNDS
    return max(MIN_GOAL_ROUNDS, min(rounds, MAX_GOAL_ROUNDS))


def _clamp_used(value: object, max_rounds: int) -> int:
    """A stored `rounds_used` inside ``[0, max_rounds]``."""
    used = value if isinstance(value, int) else 0
    return max(0, min(used, max_rounds))
