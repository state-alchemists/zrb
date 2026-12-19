"""Which suffixes the splitter pays to count."""

from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.summarizer import history_splitter
from zrb.llm.engine.summarizer.history_splitter import _earliest_split_within_budget


class DummyLimiter(LLMLimiter):
    def count_tokens(self, obj) -> int:
        if isinstance(obj, list):
            return sum(self.count_tokens(x) for x in obj)
        return 1

    def truncate_text(self, text: str, max_tokens: int) -> str:
        return text


def test_suffixes_past_the_first_fit_are_counted_only_at_turn_starts(monkeypatch):
    """Once a split fits, only a turn start can still be chosen, so only a turn
    start is worth rendering a suffix for."""
    messages = [ModelRequest(parts=[UserPromptPart(content="ask")])] + [
        ModelResponse(parts=[TextPart(content=f"step {i}")]) for i in range(30)
    ]
    counted: list[int] = []
    real = history_splitter.count_tail_tokens

    def spy(lim, tail):
        counted.append(len(tail))
        return real(lim, tail)

    monkeypatch.setattr(history_splitter, "count_tail_tokens", spy)

    split = _earliest_split_within_budget(messages, DummyLimiter(), 1_000)

    assert split == 1
    assert counted == [len(messages) - 1]
