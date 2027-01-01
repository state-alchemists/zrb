"""The words and bounds a memory entry is written in: kinds, statuses, reasons, limits."""

from __future__ import annotations

MAX_ID_CHARS = 64
MAX_CLAIM_CHARS = 160
# Generous enough for a path segment or a long kebab-case id, short enough to stay a name.
MAX_CUE_CHARS = 120
# A fact's body is written once, so its bound is a constant. A diary's body grows
# through the day, so its limits are settings (`LLM_MEMORY_DIARY_*`).
MAX_FACT_BODY_CHARS = 8_000
MAX_EVIDENCE_CHARS = 400

KIND_FACT = "fact"
KIND_LOOP = "loop"
# A kind rather than a directory, like a loop, so one scan of `facts/` still
# finds every claim the store holds.
KIND_LEARNING = "learning"
KIND_DIARY = "diary"
KIND_WEEK = "week"
KIND_YEAR = "year"
KINDS = (KIND_FACT, KIND_LOOP, KIND_LEARNING, KIND_DIARY)

# `body_mode`: whether a body replaces the stored one or is added after it.
BODY_REPLACE = "w"
BODY_APPEND = "a"
BODY_MODES = (BODY_REPLACE, BODY_APPEND)

STATUS_ACTIVE = "active"
STATUS_RETIRED = "retired"

REASON_WRONG = "wrong"
REASON_STALE = "stale"
REASON_DONE = "done"
REASONS = (REASON_WRONG, REASON_STALE, REASON_DONE)

# A diary day does not go stale and is never "done": it happened.
DIARY_REASONS = (REASON_WRONG,)

# Every character `str.splitlines` breaks on. `split_document` reads a file that
# way, so one of these inside a field's value ends its line and starts another.
LINE_BREAKS = frozenset("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")
