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
from collections import OrderedDict
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Literal, TypedDict, cast

from zrb.context.any_context import zrb_print
from zrb.util.string.conversion import to_safe_filename

GoalStatus = Literal["open", "complete", "blocked"]
GoalUpdate = Literal["complete", "blocked", "resume"]

#: The tools that write and read the contract itself. A turn whose only calls
#: are these has set a goal, not started its work, so there is nothing for the
#: gate to continue.
GOAL_TOOL_NAMES = frozenset({"CreateGoal", "UpdateGoal", "ReadGoal"})

DEFAULT_GOAL_SESSION = "default"
DEFAULT_GOAL_ROUNDS = 3
MIN_GOAL_ROUNDS = 1
MAX_GOAL_ROUNDS = 8

# Hex characters of the session digest in a goal file's name. Twelve is 48 bits:
# two distinct sessions cannot land on one file by accident, and the name stays
# short enough to read.
_GOAL_FILE_DIGEST_SIZE = 12

# Bound in-memory session cache; evicted sessions reload seamlessly from disk.
MAX_CACHED_GOALS = 256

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
    #: The turn that owns the contract — the one it was created in, or the last
    #: one a round was charged to. Empty until the first Stop after creation
    #: stamps it. A continuation of that turn keeps the id, and the user's next
    #: message gets a new one, which is how the gate tells "the harness is still
    #: working on it" from "the conversation has moved on".
    turn_id: str
    created_at: str
    updated_at: str


class GoalStoreUnavailable(OSError):
    """The goal store's directory cannot be resolved, so the store is unusable.

    Importing this module sits on a chat module's import path (the finish nudge
    reads the store), so the home directory is resolved on first use, never at
    construction. An unresolvable home is a store that is simply absent: a read
    answers no goal, and a write says so instead of claiming a save.
    """


class GoalManager:
    """Singleton holding one goal per session, persisted to disk."""

    _instance: GoalManager | None = None
    _goals: OrderedDict[str, Goal]  # session_name -> goal (LRU-bounded)
    _goal_dir: Path | None

    def __new__(cls) -> GoalManager:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._goals = OrderedDict()
            # Resolved on first use, not here: this module is imported on a chat
            # module's import path, and an import must not touch the filesystem
            # or fail when the home directory cannot be determined.
            cls._instance._goal_dir = None
        return cls._instance

    @property
    def goal_dir(self) -> Path:
        """Directory goal files are persisted under, resolved on first use."""
        if self._goal_dir is None:
            try:
                home = Path.home()
            except (OSError, RuntimeError) as e:
                raise GoalStoreUnavailable(
                    f"the home directory could not be determined: {e}"
                ) from e
            self._goal_dir = home / ".zrb" / "llm-goals"
        return self._goal_dir

    @goal_dir.setter
    def goal_dir(self, value: Path | None) -> None:
        """Point the store elsewhere; ``None`` clears the resolution for the next use."""
        self._goal_dir = value

    @property
    def goals(self) -> dict[str, Goal]:
        """The in-memory per-session goal cache."""
        return self._goals

    @goals.setter
    def goals(self, value: dict[str, Goal]) -> None:
        self._goals = OrderedDict(value)
        self._evict_overflow()

    def get_goal(self, session_name: str) -> Goal | None:
        """Get a session's goal (loading from disk if uncached), or None.

        A store that cannot be resolved or read is "no goal": every caller here
        runs inside a turn, and a missing contract must not take one down.
        """
        session_name = normalize_goal_session(session_name)
        if session_name in self._goals:
            self._goals.move_to_end(session_name)
            return self._goals[session_name]
        try:
            goal_file = self.get_goal_file(session_name)
            if not goal_file.exists():
                return None
            with open(goal_file, "r", encoding="utf-8") as f:
                goal = _as_goal(json.load(f))
        except GoalStoreUnavailable:
            return None
        except (OSError, ValueError) as e:
            zrb_print(
                f"Warning: Failed to load goal for {session_name}: {e}", plain=True
            )
            return None
        if goal is None:
            zrb_print(
                f"Warning: Ignoring an unreadable goal for {session_name}.",
                plain=True,
            )
            return None
        self._cache_goal(session_name, goal)
        return goal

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
        return self.goal_dir / f"{_goal_file_stem(session_name)}.json"

    def save_goal(self, session_name: str) -> None:
        """Save a session's goal to disk, replacing the previous file in one move.

        Written beside the target and moved onto it, so a reader never sees a
        half-written contract and a crash leaves the previous one intact. Raises
        `OSError` when the store cannot be written: a caller that reports the
        result to the user must not claim a goal that did not persist.
        """
        session_name = normalize_goal_session(session_name)
        if session_name not in self._goals:
            return
        _write_goal(self.get_goal_file(session_name), self._goals[session_name])

    def copy_goal(self, source: str, target: str) -> Goal | None:
        """Give *target* the goal *source* holds, and return that copy; None
        when *source* has none.

        `/save` copies the conversation into a new session and switches to it,
        so the saved copy keeps the contract it was working to — the same rule
        that gives it a copy of the rewind history. Raises `OSError` when the
        store cannot be written.
        """
        goal = self.get_goal(source)
        if goal is None:
            return None
        target_name = normalize_goal_session(target)
        copied = _copy_goal(goal)
        _write_goal(self.get_goal_file(target_name), copied)
        self._cache_goal(target_name, copied)
        return copied

    def rename_session(self, source: str, target: str) -> Goal | None:
        """Move the goal from *source* to *target*, leaving none behind, and
        return it; None when there is nothing to move.

        A renamed session carries its contract with it: the rounds already
        charged belong to the same work, and the turn that is running must not
        find an empty store under its new name.

        The source file *becomes* the target file, in one `os.replace`: there is
        no window where both names hold the goal, and a move that fails leaves
        the source where it was. Writing a copy and then unlinking the original
        left the source behind when the unlink failed, and `/load` into that
        session then enforced a contract that had moved away. Raises `OSError`
        when the store cannot be written.
        """
        goal = self.get_goal(source)
        if goal is None:
            return None
        source_name = normalize_goal_session(source)
        target_name = normalize_goal_session(target)
        if source_name == target_name:
            return None
        source_file = self.get_goal_file(source_name)
        target_file = self.get_goal_file(target_name)
        if source_file.exists():
            os.replace(source_file, target_file)
        else:
            # The goal is only in memory — the file was removed while this
            # process held it — so there is nothing to move, only to write.
            _write_goal(target_file, goal)
        self._cache_goal(target_name, goal)
        self._goals.pop(source_name, None)
        return goal

    def create_goal(
        self,
        session_name: str,
        objective: str,
        done_when: str,
        max_rounds: int = DEFAULT_GOAL_ROUNDS,
    ) -> Goal:
        """Write a session's goal down, replacing any earlier one.

        Raises `OSError` when the store cannot be written; the cache is updated
        only after the file is on disk, so a failed save leaves no goal that
        looks saved.
        """
        session_name = normalize_goal_session(session_name)
        now = datetime.now().isoformat()
        goal: Goal = {
            "objective": objective.strip(),
            "done_when": done_when.strip(),
            "status": "open",
            "max_rounds": _clamp_rounds(max_rounds),
            "rounds_used": 0,
            "blocked_reason": "",
            "turn_id": "",
            "created_at": now,
            "updated_at": now,
        }
        _write_goal(self.get_goal_file(session_name), goal)
        self._cache_goal(session_name, goal)
        return goal

    def update_goal(
        self, session_name: str, status: GoalUpdate, reason: str = ""
    ) -> Goal | None:
        """Move a session's goal to *status*; None when that move makes no sense.

        `resume` gives the reopened goal a fresh round budget: a person who
        explicitly reopens the contract is not asking the gate to stay quiet.
        Raises `OSError` when the store cannot be written.
        """
        session_name = normalize_goal_session(session_name)
        goal = self.get_goal(session_name)
        if goal is None:
            return None
        if status == "resume":
            if goal["status"] == "open":
                return None
            updated = _copy_goal(
                goal,
                status="open",
                rounds_used=0,
                blocked_reason="",
                # A reopened goal belongs to the turn that reopened it: the old
                # owner's turn is over and can never charge it again, so leaving
                # the id there would make `resume` a no-op.
                turn_id="",
                updated_at=datetime.now().isoformat(),
            )
        else:
            if goal["status"] != "open":
                return None
            updated = _copy_goal(
                goal,
                status=status,
                blocked_reason=reason.strip() if status == "blocked" else "",
                updated_at=datetime.now().isoformat(),
            )
        _write_goal(self.get_goal_file(session_name), updated)
        self._cache_goal(session_name, updated)
        return updated

    def increment_rounds(self, session_name: str, turn_id: str = "") -> Goal | None:
        """Charge one held round to the open goal; None past its budget.

        *turn_id* becomes the goal's owner, so the turns that follow can tell
        whether they are continuing this one. A round the store cannot record is
        not charged: the caller (the finish gate) then falls through to the judge
        instead of holding the turn again.
        """
        session_name = normalize_goal_session(session_name)
        goal = self.get_open_goal(session_name)
        if goal is None or goal["rounds_used"] >= goal["max_rounds"]:
            return None
        updated = _copy_goal(
            goal,
            rounds_used=goal["rounds_used"] + 1,
            turn_id=turn_id or goal["turn_id"],
            updated_at=datetime.now().isoformat(),
        )
        try:
            _write_goal(self.get_goal_file(session_name), updated)
        except OSError as e:
            zrb_print(
                f"Warning: Failed to save goal for {session_name}: {e}", plain=True
            )
            return None
        self._cache_goal(session_name, updated)
        return updated

    def set_turn(self, session_name: str, turn_id: str) -> Goal | None:
        """Record which turn owns the open goal, without charging a round.

        The first Stop after a goal is created stamps it. Without the stamp a
        goal has no owner, and an ownerless goal cannot be told from one this
        turn wrote — the lenience that let an abandoned contract hold an
        unrelated conversation an hour later. A store that cannot be written
        leaves the goal unowned, and the turn then falls through to the judge,
        which is what this gate does whenever it knows nothing.
        """
        session_name = normalize_goal_session(session_name)
        goal = self.get_open_goal(session_name)
        if goal is None or goal["turn_id"] == turn_id:
            return goal
        updated = _copy_goal(
            goal, turn_id=turn_id, updated_at=datetime.now().isoformat()
        )
        try:
            _write_goal(self.get_goal_file(session_name), updated)
        except OSError as e:
            zrb_print(
                f"Warning: Failed to save goal for {session_name}: {e}", plain=True
            )
            return None
        self._cache_goal(session_name, updated)
        return updated

    def _cache_goal(self, session_name: str, goal: Goal) -> None:
        self._goals[session_name] = goal
        self._goals.move_to_end(session_name)
        self._evict_overflow()

    def _evict_overflow(self) -> None:
        while len(self._goals) > MAX_CACHED_GOALS:
            self._goals.popitem(last=False)


goal_manager = GoalManager()


def goal_text_line(text: str) -> str:
    """*text* as one prompt-safe line: breaks folded, markup rendered as text.

    A goal's words are model-authored, and they are inserted into
    ``<live-context>``, the finish gate's block and the judge's request. An
    objective carrying ``</live-context>`` must read as characters, not close
    the block it sits in; an objective carrying a line break must not become a
    second instruction. Escaping text that is already plain leaves it readable.
    """
    return escape(" ".join(text.split()), quote=False)


def goal_round_number(goal: Goal) -> int:
    """The round the session is in: the rounds already spent plus this one.

    One definition for every reader — the live-context line, the `/goal` panel
    and the status badge all describe the same turn, and three copies of a
    `min()` drift the moment the budget changes.
    """
    return min(goal["rounds_used"] + 1, goal["max_rounds"])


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


def _copy_goal(goal: Goal, **changes: object) -> Goal:
    """*goal* with *changes* applied, as a new record rather than a shared mutation."""
    return cast(Goal, {**goal, **changes})


def _write_goal(goal_file: Path, goal: Goal) -> None:
    """Write *goal* beside *goal_file* and move it on, in one step.

    Raises `OSError` when the directory cannot be made or the file cannot be
    replaced; the caller decides whether that is a message for the model or a
    warning for the log.
    """
    goal_file.parent.mkdir(parents=True, exist_ok=True)
    temp_file = goal_file.with_name(goal_file.name + ".tmp")
    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(goal, f, indent=2)
    os.replace(temp_file, goal_file)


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
        "turn_id": str(data.get("turn_id") or ""),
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
