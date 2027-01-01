"""Transcript search reads the recorded files: every conversation, nothing written.

The fixtures copy the shape the history manager writes: a file is a list of
messages, each with `parts`, each part carrying `content` (or a tool call's `args`)
and a `part_kind`. The read-only test compares every name, size and mtime before
and after, because the one promise this module makes about the user's directory is
that it only ever opens files in it.
"""

import json
import os

from zrb.llm.contracts.util import transcript_search

STAMP_OLD = "2026-01-01T00:00:00Z"
STAMP_NEW = "2026-02-01T00:00:00Z"


def write_transcript(directory, name, messages):
    """Write *messages* as the transcript *name* under *directory*, creating parents."""
    path = os.path.join(str(directory), name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(messages, file)
    return path


def prompt(text, timestamp=STAMP_OLD):
    return {
        "parts": [
            {"content": text, "part_kind": "user-prompt", "timestamp": timestamp}
        ],
        "timestamp": timestamp,
        "instructions": "You are zrb.",
        "kind": "request",
    }


def reply(text, timestamp=STAMP_OLD):
    return {
        "parts": [{"content": text, "part_kind": "text"}],
        "timestamp": timestamp,
        "kind": "response",
    }


def tool_result(content, timestamp=STAMP_OLD):
    return {
        "parts": [
            {
                "content": content,
                "part_kind": "tool-return",
                "tool_name": "Grep",
                "timestamp": timestamp,
            }
        ],
        "timestamp": timestamp,
        "kind": "request",
    }


def snapshot(directory):
    """Every path under *directory* with its size and mtime, to compare a before and an after."""
    entries = []
    for parent, directories, files in os.walk(str(directory)):
        for name in sorted(directories) + sorted(files):
            path = os.path.join(parent, name)
            info = os.stat(path)
            entries.append(
                (os.path.relpath(path, str(directory)), info.st_size, info.st_mtime_ns)
            )
    return sorted(entries)


def test_every_conversation_is_searched_and_the_newest_comes_first(tmp_path):
    write_transcript(
        tmp_path, "older-talk.json", [prompt("rollback plan"), reply("ok", STAMP_OLD)]
    )
    write_transcript(
        tmp_path,
        "newer-talk.json",
        [prompt("rollback again", STAMP_NEW), reply("done", STAMP_NEW)],
    )

    result = transcript_search.search("rollback", history_dir=str(tmp_path))

    assert [exchange.session for exchange in result.exchanges] == [
        "newer-talk",
        "older-talk",
    ]
    assert result.scanned == 2
    assert result.skipped == ()


def test_every_kind_of_part_is_searched_and_labelled(tmp_path):
    write_transcript(
        tmp_path,
        "one-talk.json",
        [
            prompt("why the pipeline stalls"),
            reply("because the queue drains"),
            tool_result({"matches": [{"line": "drain_interval_seconds"}]}),
            {
                "parts": [
                    {"content": "the queue drain is slow", "part_kind": "thinking"}
                ],
                "timestamp": STAMP_NEW,
                "kind": "response",
            },
            {
                "parts": [
                    {
                        "args": '{"pattern": "drain"}',
                        "part_kind": "tool-call",
                        "tool_name": "Grep",
                    }
                ],
                "timestamp": STAMP_NEW,
                "kind": "response",
            },
        ],
    )

    result = transcript_search.search("drain", history_dir=str(tmp_path))

    kinds = [exchange.kind for exchange in result.exchanges]
    assert kinds == ["tool call Grep", "thinking", "tool result"], kinds
    # The position is the message, so the caller can read around the hit; the two
    # stamped the same moment are ordered by position, newest first.
    assert [exchange.index for exchange in result.exchanges] == [4, 3, 2]


def test_the_system_prompt_is_not_an_exchange(tmp_path):
    write_transcript(tmp_path, "one-talk.json", [prompt("hello")])

    result = transcript_search.search("zrb", history_dir=str(tmp_path))

    assert result.matched == 0


def test_every_word_must_appear_and_matches_are_whole_words(tmp_path):
    write_transcript(
        tmp_path,
        "one-talk.json",
        [prompt("deploy staging"), reply("the capital of France")],
    )

    assert (
        transcript_search.search("deploy staging", history_dir=str(tmp_path)).matched
        == 1
    )
    assert (
        transcript_search.search("deploy rollout", history_dir=str(tmp_path)).matched
        == 0
    )
    # `api` must not be read out of `capital`.
    assert transcript_search.search("api", history_dir=str(tmp_path)).matched == 0


def test_the_window_says_when_more_matched_than_it_returned(tmp_path):
    write_transcript(
        tmp_path,
        "one-talk.json",
        [prompt("rollback", STAMP_OLD), reply("rollback again", STAMP_NEW)],
    )

    result = transcript_search.search("rollback", limit=1, history_dir=str(tmp_path))
    rendered = transcript_search.format_result(result)

    assert result.matched == 2
    assert len(result.exchanges) == 1
    assert result.is_truncated
    assert rendered.startswith("1 of 2 exchange(s) for 'rollback', newest first:")
    assert "raise limit" in rendered
    # The newest of the two, by the stamp the exchange carries.
    assert result.exchanges[0].timestamp == STAMP_NEW


def test_the_limit_is_cut_to_the_documented_maximum(tmp_path):
    messages = [
        prompt(f"rollback {index}") for index in range(transcript_search.MAX_LIMIT + 5)
    ]
    write_transcript(tmp_path, "one-talk.json", messages)

    result = transcript_search.search(
        "rollback", limit=transcript_search.MAX_LIMIT * 100, history_dir=str(tmp_path)
    )

    assert len(result.exchanges) == transcript_search.MAX_LIMIT
    assert result.matched == transcript_search.MAX_LIMIT + 5


def test_subagent_transcripts_are_searched_and_labelled(tmp_path):
    write_transcript(tmp_path, "one-talk.json", [prompt("nothing here")])
    write_transcript(
        tmp_path,
        "subagent/generalist/child-sub-generalist-1a2b3c4d.json",
        [prompt("rollback")],
    )

    result = transcript_search.search("rollback", history_dir=str(tmp_path))

    assert [exchange.source for exchange in result.exchanges] == ["subagent generalist"]
    assert result.exchanges[0].path == os.path.join(
        "subagent", "generalist", "child-sub-generalist-1a2b3c4d.json"
    )


def test_the_copies_of_a_conversation_are_not_searched_again(tmp_path):
    write_transcript(tmp_path, "one-talk.json", [prompt("nothing here")])
    write_transcript(tmp_path, "verbatim/one-talk.json", [prompt("rollback")])
    write_transcript(tmp_path, "backups/one-talk.json", [prompt("rollback")])

    result = transcript_search.search("rollback", history_dir=str(tmp_path))

    assert result.matched == 0
    # The omission is stated, not silent.
    assert "verbatim/" in transcript_search.SOURCES_NOTE
    assert "backups/" in transcript_search.SOURCES_NOTE


def test_a_file_that_will_not_parse_is_skipped_and_counted(tmp_path):
    write_transcript(tmp_path, "one-talk.json", [prompt("rollback")])
    broken = os.path.join(str(tmp_path), "broken-talk.json")
    with open(broken, "w", encoding="utf-8") as file:
        file.write('[{"parts": [')

    result = transcript_search.search("rollback", history_dir=str(tmp_path))
    rendered = transcript_search.format_result(result)

    assert result.matched == 1
    assert result.scanned == 2
    assert result.skipped == ("broken-talk.json",)
    assert "Skipped 1 transcript(s)" in rendered
    assert "broken-talk.json" in rendered


def test_a_missing_history_directory_is_no_transcripts(tmp_path):
    result = transcript_search.search("rollback", history_dir=str(tmp_path / "absent"))

    assert (result.matched, result.scanned, result.exchanges) == (0, 0, ())


def test_a_search_leaves_the_history_directory_byte_identical(tmp_path):
    write_transcript(tmp_path, "one-talk.json", [prompt("rollback"), reply("rollback")])
    write_transcript(
        tmp_path,
        "subagent/generalist/child-sub-generalist-1a2b3c4d.json",
        [prompt("rollback")],
    )
    before = snapshot(tmp_path)

    transcript_search.search("rollback", history_dir=str(tmp_path))
    transcript_search.search(
        "rollback", limit=transcript_search.MAX_LIMIT, history_dir=str(tmp_path)
    )

    assert snapshot(tmp_path) == before


def test_system_prompt_parts_are_never_returned_as_matches(tmp_path):
    write_transcript(
        tmp_path,
        "one-talk.json",
        [
            {
                "kind": "request",
                "parts": [
                    {
                        "part_kind": "system-prompt",
                        "content": "Always mention rollback in your instructions.",
                        "timestamp": "2026-12-29T01:00:00Z",
                    },
                    {
                        "part_kind": "user-prompt",
                        "content": "How is the weather today?",
                        "timestamp": "2026-12-29T01:00:01Z",
                    },
                ],
            }
        ],
    )

    result = transcript_search.search("rollback", history_dir=str(tmp_path))

    assert result.matched == 0
    assert result.exchanges == ()


def test_snippet_centers_around_matched_term_with_ellipses(tmp_path):
    middle_text = ("prefix " * 50) + "needle" + (" suffix" * 50)
    tail_text = ("leading " * 50) + "tailneedle"
    write_transcript(
        tmp_path,
        "one-talk.json",
        [prompt(middle_text, STAMP_OLD), reply(tail_text, STAMP_NEW)],
    )

    mid_res = transcript_search.search("needle", history_dir=str(tmp_path))
    mid_snippet = mid_res.exchanges[0].snippet
    assert "needle" in mid_snippet
    assert mid_snippet.startswith("…") and mid_snippet.endswith("…")
    assert len(mid_snippet) <= transcript_search.SNIPPET_CHARS

    tail_res = transcript_search.search("tailneedle", history_dir=str(tmp_path))
    tail_snippet = tail_res.exchanges[0].snippet
    assert "tailneedle" in tail_snippet
    assert tail_snippet.startswith("…") and not tail_snippet.endswith("…")
    assert len(tail_snippet) <= transcript_search.SNIPPET_CHARS


def test_multimodal_list_extracts_text_and_skips_binary_payloads(tmp_path):
    write_transcript(
        tmp_path,
        "one-talk.json",
        [
            {
                "kind": "request",
                "timestamp": STAMP_NEW,
                "parts": [
                    {
                        "part_kind": "user-prompt",
                        "content": [
                            "inspect this architecture diagram",
                            {
                                "kind": "binary",
                                "media_type": "image/png",
                                "data": "secretbase64token" * 1000,
                            },
                            {
                                "kind": "image-url",
                                "url": "data:image/png;base64,hiddenuritoken",
                            },
                        ],
                    }
                ],
            }
        ],
    )

    hit = transcript_search.search("diagram", history_dir=str(tmp_path))
    assert hit.matched == 1
    assert hit.exchanges[0].snippet == "inspect this architecture diagram"
    assert (
        transcript_search.search("secretbase64token", history_dir=str(tmp_path)).matched
        == 0
    )
    assert (
        transcript_search.search("hiddenuritoken", history_dir=str(tmp_path)).matched
        == 0
    )


def test_whole_word_matching_is_unicode_aware(tmp_path):
    write_transcript(tmp_path, "one-talk.json", [prompt("visiting a café is naïve")])

    assert transcript_search.search("caf", history_dir=str(tmp_path)).matched == 0
    assert transcript_search.search("na", history_dir=str(tmp_path)).matched == 0
    assert transcript_search.search("café", history_dir=str(tmp_path)).matched == 1
    assert transcript_search.search("naïve", history_dir=str(tmp_path)).matched == 1


def test_mixed_timezone_and_fractional_timestamps_sort_chronologically(tmp_path):
    write_transcript(
        tmp_path,
        "one-talk.json",
        [
            prompt("rollback earliest", "2026-01-01T10:00:00+07:00"),  # 03:00:00Z
            prompt("rollback middle", "2026-01-01T05:00:00Z"),  # 05:00:00Z
            prompt("rollback latest", "2026-01-01T05:00:00.500000Z"),  # 05:00:00.5Z
        ],
    )

    result = transcript_search.search("rollback", history_dir=str(tmp_path))

    assert [e.snippet for e in result.exchanges] == [
        "rollback latest",
        "rollback middle",
        "rollback earliest",
    ]
