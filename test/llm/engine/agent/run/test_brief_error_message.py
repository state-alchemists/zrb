from types import SimpleNamespace

from zrb.llm.engine.agent.run.error_classifier import (
    BRIEF_MESSAGE_LIMIT,
    brief_error_message,
)


def test_a_brief_message_reads_the_body_and_leads_with_the_status():
    e = Exception("status_code: 429, model_name: gemini, body: {'message': 'slow'}")
    e.status_code = 429
    e.body = {"message": "You have reached your prompt token limit"}
    assert brief_error_message(e) == "429: You have reached your prompt token limit"


def test_a_nested_provider_body_is_read_for_its_message():
    e = Exception("status_code: 429, model_name: gemini, body: {'error': {}}")
    e.status_code = 429
    e.body = {"error": {"code": 429, "message": "Resource has been exhausted"}}
    assert brief_error_message(e) == "429: Resource has been exhausted"


def test_a_brief_message_is_one_short_line():
    e = Exception("<html>\n<body>Bad gateway\n" + "x" * 400 + "</body>\n</html>")
    e.status_code = 502
    line = brief_error_message(e)
    assert "\n" not in line
    assert len(line) <= BRIEF_MESSAGE_LIMIT
    assert line.startswith("502: ")


def test_a_brief_message_does_not_repeat_a_status_it_already_opens_with():
    e = Exception("status_code: 500, model_name: m, body: {'oops': 1}")
    e.status_code = 500
    e.body = {"oops": 1}
    assert brief_error_message(e).startswith("status_code: 500")


def test_a_brief_message_is_never_empty():
    assert brief_error_message(Exception()) == "Exception"


def test_a_brief_message_reads_the_status_off_the_response_too():
    """A raw SDK error keeps its status on `response`, not on itself."""
    error = Exception("rate limited")
    error.response = SimpleNamespace(status_code=429)
    error.body = {"message": "slow down"}
    assert brief_error_message(error) == "429: slow down"
