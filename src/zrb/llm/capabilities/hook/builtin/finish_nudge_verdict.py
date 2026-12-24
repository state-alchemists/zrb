"""Reading the finish-nudge judge's closing line as a verdict."""

import re

VERDICTS = ("done", "unfinished", "not-mine")

# A judge asked for the bare word writes `Verdict: unfinished` anyway; that is the
# same answer, and reading it as unreadable is a pass the judge did not decide.
# The emphasis is optional because a model marks the label, not the word:
# `**Verdict:**` and `**Verdict**:` are the same label.
_VERDICT_LABEL_RE = re.compile(
    r"(?i)^(?:final\s+)?[*_`]*\s*(?:verdict|answer|judgement|judgment)\s*[*_`]*\s*"
    r"[:.—–-]\s*[*_`]*\s*"
)


def read_verdict(report: str | None) -> tuple[str, str]:
    """`(verdict, detail)` from the judge's closing line.

    An unreadable reply is `("", "")`, which never blocks: a judge that cannot
    say the word has not judged."""
    if not report:
        return "", ""
    for line in reversed(str(report).strip().splitlines()):
        stripped = _strip_verdict_label(line)
        lowered = stripped.lower()
        for verdict in VERDICTS:
            if lowered.startswith(verdict):
                detail = stripped[len(verdict) :].lstrip(" :—-*_`").strip()
                return verdict, detail
    return "", ""


def _strip_verdict_label(line: str) -> str:
    """*line* without its emphasis, or a `Verdict:`-style label in front."""
    stripped = line.strip().strip("*_`#> ").strip()
    return _VERDICT_LABEL_RE.sub("", stripped, count=1).strip("*_`#> ").strip()
