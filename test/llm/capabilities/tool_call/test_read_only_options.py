"""How the read-only classifier scans a command's options against an allowlist."""

import pytest

from zrb.llm.capabilities.tool_call.read_only_options import option_spec, scan_options

_SPEC = option_spec(
    short_flags="vq",
    short_values="nX",
    long_flags="stat color",
    long_values="method",
)


def test_known_options_and_positionals_are_separated():
    scanned = scan_options(["-vq", "-n", "5", "--stat", "a", "--", "-x"], _SPEC)
    assert scanned is not None
    assert scanned.options == (
        ("-v", None),
        ("-q", None),
        ("-n", "5"),
        ("--stat", None),
    )
    assert scanned.positionals == ("a", "-x")


def test_an_attached_value_ends_a_short_cluster():
    scanned = scan_options(["-vXPOST"], _SPEC)
    assert scanned is not None
    assert scanned.options == (("-v", None), ("-X", "POST"))


def test_a_long_option_takes_its_value_attached_or_from_the_next_word():
    attached = scan_options(["--method=GET"], _SPEC)
    separate = scan_options(["--method", "GET"], _SPEC)
    assert attached is not None and attached.options == (("--method", "GET"),)
    assert separate is not None and separate.options == (("--method", "GET"),)
    assert separate.has_option("--method") is True
    assert separate.has_option("--stat") is False


@pytest.mark.parametrize(
    "words",
    [
        ["-z"],
        ["-vz"],
        ["--unknown"],
        ["--sta"],
        ["--method"],
        ["-n"],
        ["$X"],
        ["{a,b}"],
        ["--", "$X"],
    ],
)
def test_an_option_not_in_the_spec_or_an_expandable_word_is_refused(words):
    assert scan_options(words, _SPEC) is None


def test_specs_merge_their_options():
    merged = option_spec(short_flags="v").merged_with(option_spec(short_flags="q"))
    assert scan_options(["-vq"], merged) is not None
