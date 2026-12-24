"""Text cuts and stand-ins shared by the journal migration passes."""

# Stand-ins for injected text that could not be carried over verbatim. The entry
# keeps its id and its body, so a human can still read what the journal said.
WITHHELD_CLAIM = (
    "A migrated headline was withheld: its text reads as an instruction. "
    "Read the body."
)
WITHHELD_HANDOVER = (
    "A migrated handover was withheld: its text reads as an instruction."
)


def first_sentence(text: str) -> str:
    flat = " ".join(text.split())
    if not flat:
        return ""
    head = flat.split(". ")[0]
    return head if head.endswith(".") else f"{head}."


def cut_at_word(text: str, limit: int) -> str:
    """*text* at most *limit* characters, cut at a word boundary."""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    if limit <= 0:
        # A cap of zero (or a misconfigured negative) keeps nothing; cutting to
        # `flat[:limit - 1]` would keep everything but the last character.
        return ""
    return flat[: limit - 1].rsplit(" ", 1)[0] + "…"
