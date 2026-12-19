import time

from zrb.util.cli.fenced_code import replace_fenced_blocks


def _show(raw, fence, info, body):
    return f"<{fence}|{info}|{body!r}|{raw!r}>"


def test_a_closed_fence_is_handed_to_the_rewriter():
    out = replace_fenced_blocks("a\n```py\nx = 1\n```\nb", _show)
    assert out == "a\n<```|py|'x = 1\\n'|'```py\\nx = 1\\n```'>\nb"


def test_text_without_a_fence_is_returned_unchanged():
    assert replace_fenced_blocks("one\ntwo\n", _show) == "one\ntwo\n"
    assert replace_fenced_blocks("", _show) == ""
    assert replace_fenced_blocks("``\nx", _show) == "``\nx"
    assert replace_fenced_blocks("  ```\nx\n  ```", _show) == "  ```\nx\n  ```"


def test_a_longer_fence_is_not_closed_by_a_shorter_one():
    out = replace_fenced_blocks("````\n```\ninner\n```\n````", _show)
    assert out.startswith("<````||'```\\ninner\\n```\\n'")


def test_a_fence_closes_on_the_same_run_followed_by_fence_characters_and_blanks():
    assert replace_fenced_blocks("~~~\nq\n~~~~ \t", _show).startswith("<~~~||")
    # Text after the run means the line is not a closing fence.
    text = "```\nq\n``` tail"
    assert replace_fenced_blocks(text, _show) == text


def test_a_tilde_fence_is_not_closed_by_backticks():
    text = "~~~\nq\n```"
    assert replace_fenced_blocks(text, _show) == text


def test_an_empty_block_has_an_empty_body():
    assert replace_fenced_blocks("```\n```", _show) == "<```||''|'```\\n```'>"


def test_an_opening_line_with_no_newline_after_it_is_not_a_fence():
    assert replace_fenced_blocks("x\n```", _show) == "x\n```"


def test_a_fence_that_never_closes_is_left_as_written_to_the_end():
    text = "```a\nbody\n~~~\nmore"
    assert replace_fenced_blocks(text, _show) == text


def test_the_text_after_a_closed_fence_is_scanned_again():
    out = replace_fenced_blocks("```\na\n```\n~~~\nb\n~~~", _show)
    assert out.count("<") == 2


def test_many_fences_that_never_close_are_scanned_in_linear_time():
    text = "```a\n" * 40_000
    started = time.perf_counter()
    assert replace_fenced_blocks(text, _show) == text
    assert time.perf_counter() - started < 2


def test_a_closing_line_that_mixes_fence_characters_closes_nothing():
    for text in ("```mermaid\ngraph TD\nA --> B\n```~~~", "~~~\nq\n~~~```"):
        assert replace_fenced_blocks(text, _show) == text
