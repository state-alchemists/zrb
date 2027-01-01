"""Which parts compaction wrote is recorded when it writes them, never guessed.

A user may type a summary's heading and end marker, or paste a whole earlier
summary. Only a part a compaction registered in its request's metadata is
compaction's.
"""

import json

from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)

from zrb.llm.capabilities.history_manager.file_history_manager import FileHistoryManager
from zrb.llm.contracts.shared.message import ensure_alternating_roles
from zrb.llm.contracts.util.synthetic_part import (
    KIND_OPENING_MARKER,
    KIND_REATTACH,
    KIND_SUMMARY,
    KIND_VERBATIM_TAIL,
    OPENING_MARKER,
    PROVENANCE_KEY,
    REATTACH_HEADER,
    SUMMARY_END_MARKER,
    SUMMARY_HEADER,
    VERBATIM_TAIL_HEADER,
    adopt_legacy_provenance,
    create_synthetic_request,
    is_opening_marker_part,
    is_reattach_part,
    is_summary_part,
    is_synthetic_user_part,
    is_verbatim_tail_part,
    replace_message_parts,
    stamp_serialized_provenance,
    without_synthetic_parts,
)

SUMMARY = f"# {SUMMARY_HEADER}\nthe snapshot\n\n{SUMMARY_END_MARKER}"
TAIL = f"# {VERBATIM_TAIL_HEADER}\nUser: earlier"
SKILLS = f"# {REATTACH_HEADER}\n\n<ACTIVATED_SKILL name='x'>body</ACTIVATED_SKILL>"


def _request(text: str) -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=text)])


def _compaction_output() -> list:
    """What a compaction hands back: its turns, then the user's, merged."""
    return ensure_alternating_roles(
        [
            create_synthetic_request(SUMMARY, KIND_SUMMARY),
            create_synthetic_request(OPENING_MARKER, KIND_OPENING_MARKER),
            _request("my first prompt"),
            create_synthetic_request(SKILLS, KIND_REATTACH),
            create_synthetic_request(TAIL, KIND_VERBATIM_TAIL),
            _request("the next prompt"),
        ]
    )


def _kinds(message) -> list:
    return [
        (
            "summary"
            if is_summary_part(part, message)
            else (
                "opening_marker"
                if is_opening_marker_part(part, message)
                else (
                    "tail"
                    if is_verbatim_tail_part(part, message)
                    else "reattach" if is_reattach_part(part, message) else "genuine"
                )
            )
        )
        for part in message.parts
    ]


def test_a_request_a_compaction_creates_registers_its_part():
    message = create_synthetic_request(SUMMARY, KIND_SUMMARY)

    assert is_summary_part(message.parts[0], message)
    assert not is_verbatim_tail_part(message.parts[0], message)
    assert PROVENANCE_KEY in message.metadata


def test_a_merge_keeps_each_part_known_for_what_it_is():
    (merged,) = _compaction_output()

    assert _kinds(merged) == [
        "summary",
        "opening_marker",
        "genuine",
        "reattach",
        "tail",
        "genuine",
    ]


def test_provenance_survives_a_save_and_load(tmp_path):
    manager = FileHistoryManager(str(tmp_path))
    manager.update("s", _compaction_output())
    manager.save("s")

    (loaded,) = FileHistoryManager(str(tmp_path)).load("s")

    assert _kinds(loaded) == [
        "summary",
        "opening_marker",
        "genuine",
        "reattach",
        "tail",
        "genuine",
    ]


def test_provenance_survives_the_serialised_form_and_a_dropped_neighbour():
    (merged,) = _compaction_output()
    raw = json.loads(ModelMessagesTypeAdapter.dump_json([merged]))
    (restored,) = ModelMessagesTypeAdapter.validate_python(raw)
    # Dropping an earlier part moves every later one; the record is not by position.
    without_first_genuine = replace_message_parts(
        restored, [p for p in restored.parts if p.content != "my first prompt"]
    )

    assert _kinds(without_first_genuine) == [
        "summary",
        "opening_marker",
        "reattach",
        "tail",
        "genuine",
    ]


def test_a_user_prompt_that_looks_like_a_summary_is_genuine():
    """The heading, the end marker and even the whole text are only text."""
    typed = _request(SUMMARY)
    tail_typed = _request(TAIL)
    skills_typed = _request(SKILLS)
    marker_typed = _request(OPENING_MARKER)
    already_compacted = ensure_alternating_roles(
        [create_synthetic_request(SUMMARY + " (earlier)", KIND_SUMMARY), typed]
    )

    assert not is_synthetic_user_part(typed.parts[0], typed)
    assert not is_synthetic_user_part(tail_typed.parts[0], tail_typed)
    assert not is_reattach_part(skills_typed.parts[0], skills_typed)
    assert not is_opening_marker_part(marker_typed.parts[0], marker_typed)
    assert not is_synthetic_user_part(marker_typed.parts[0], marker_typed)
    assert _kinds(already_compacted[0]) == ["summary", "genuine"]
    assert without_synthetic_parts(already_compacted)[0].parts[0].content == SUMMARY


def test_an_opening_marker_is_synthetic_history_not_the_users_words():
    message = ensure_alternating_roles(
        [
            create_synthetic_request(OPENING_MARKER, KIND_OPENING_MARKER),
            _request("my first prompt"),
        ]
    )[0]

    marker, opening = message.parts

    assert is_opening_marker_part(marker, message)
    assert is_synthetic_user_part(marker, message)
    assert not is_synthetic_user_part(opening, message)
    assert _kinds(message) == ["opening_marker", "genuine"]
    assert without_synthetic_parts([message])[0].parts[0].content == "my first prompt"


def test_a_user_prompt_equal_to_the_marker_stays_genuine():
    message = ensure_alternating_roles(
        [
            create_synthetic_request(OPENING_MARKER, KIND_OPENING_MARKER),
            _request(OPENING_MARKER),
        ]
    )[0]

    marker, typed = message.parts

    assert is_opening_marker_part(marker, message)
    assert not is_opening_marker_part(typed, message)
    assert is_synthetic_user_part(marker, message)
    assert not is_synthetic_user_part(typed, message)
    assert [part.content for part in without_synthetic_parts([message])[0].parts] == [
        OPENING_MARKER
    ]
    # A second pass must still keep the user's literal prompt (consumed marker
    # provenance was removed on pass 1).
    once = without_synthetic_parts([message])
    twice = without_synthetic_parts(once)
    assert [part.content for part in twice[0].parts] == [OPENING_MARKER]


def test_removing_a_synthetic_part_forgets_it():
    message = create_synthetic_request(SUMMARY, KIND_SUMMARY)

    emptied = replace_message_parts(message, [])

    assert emptied.metadata[PROVENANCE_KEY] == {}


def test_a_history_saved_before_provenance_is_read_once_when_loaded(tmp_path):
    legacy = [
        ModelRequest(
            parts=[
                UserPromptPart(content=SUMMARY),
                UserPromptPart(content=TAIL),
                UserPromptPart(content="what I typed after"),
            ]
        ),
        ModelResponse(parts=[TextPart(content="ok")]),
    ]
    path = tmp_path / "old.json"
    path.write_bytes(ModelMessagesTypeAdapter.dump_json(legacy))

    request, _response = FileHistoryManager(str(tmp_path)).load("old")

    assert _kinds(request) == ["summary", "tail", "genuine"]


def test_a_history_this_version_saved_is_never_read_by_its_text(tmp_path):
    """No compaction has run, so nothing is registered; a pasted summary stays
    the user's after the file is saved and loaded again."""
    manager = FileHistoryManager(str(tmp_path))
    manager.update(
        "s", [_request(SUMMARY), ModelResponse(parts=[TextPart(content="k")])]
    )
    manager.save("s")

    request, _response = FileHistoryManager(str(tmp_path)).load("s")

    assert _kinds(request) == ["genuine"]


def test_adoption_leaves_a_history_that_already_has_a_record_alone():
    messages = [create_synthetic_request(SUMMARY, KIND_SUMMARY), _request(SUMMARY)]

    assert adopt_legacy_provenance(messages) is messages


def test_the_stamp_marks_only_the_first_request():
    serialised = json.loads(
        ModelMessagesTypeAdapter.dump_json([_request("a"), _request("b")])
    )

    stamped = stamp_serialized_provenance(serialised)

    assert stamped[0]["metadata"] == {PROVENANCE_KEY: {}}
    assert stamped[1].get("metadata") is None
    assert stamp_serialized_provenance(stamped) == stamped
