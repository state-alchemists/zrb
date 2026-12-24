"""Context-window and rate limits for an LLM request, and the turn boundaries they cut on.

`LLMLimiter` holds both; `get_run_llm_limiter` answers the run's own, or the process
default. A binary attachment is counted as one fixed estimate so its bytes are not spent
as text. `is_turn_start` and `remove_leading_output_returns` mark where a history may be
sliced. Which model a call reaches belongs to `model_resolver`.
"""

import asyncio
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from zrb.config.config import CFG
from zrb.llm.contracts.config.limiter_text import (  # noqa: F401
    ATTACHMENT_TOKEN_ESTIMATE,
    flatten_content,
)
from zrb.llm.contracts.config.limiter_turns import (
    HistoryTokenCosts,
    is_turn_start,
    remove_leading_output_returns,
)
from zrb.llm.contracts.shared.agent_state import get_current_llm_limiter
from zrb.llm.contracts.util.capabilities import model_capabilities
from zrb.util.cli.style import stylize_info


def is_pinned(value: int | None, env_key: str) -> bool:
    """Whether a value was explicitly chosen: set directly, or pinned by its own env var."""
    return value is not None or CFG.is_env_set(env_key)


class LLMLimiter:
    """Manage context-window and rate limits for LLM requests.

    Pacing (`acquire`) is opt-in through `CFG.LLM_RATE_LIMIT_ENABLED`; context
    trimming (`fit_context_window`) always applies, because exceeding the
    provider's window is an error rather than a delay.
    """

    def __init__(self):
        self.request_log: deque[float] = deque()
        self.token_log: deque[tuple[float, int]] = deque()

        self._enabled: bool | None = None
        self._max_request_per_minute: int | None = None
        self._max_token_per_minute: int | None = None
        self._max_token_per_request: int | None = None
        self._throttle_check_interval: float | None = None

    @property
    def pacing_enabled(self) -> bool:
        """Whether `acquire` paces requests (`CFG.LLM_RATE_LIMIT_ENABLED` unless overridden)."""
        if self._enabled is not None:
            return self._enabled
        return bool(getattr(CFG, "LLM_RATE_LIMIT_ENABLED", False))

    @pacing_enabled.setter
    def pacing_enabled(self, value: bool):
        """Override pacing for this limiter, mostly so tests can drive `acquire`."""
        self._enabled = value

    @property
    def max_request_per_minute(self) -> int:
        """Requests allowed per minute (`CFG.LLM_MAX_REQUEST_PER_MINUTE` unless overridden); zero or negative blocks all requests and `acquire` refuses it."""
        if self._max_request_per_minute is not None:
            return self._max_request_per_minute
        cfg_value = getattr(CFG, "LLM_MAX_REQUEST_PER_MINUTE", None)
        return cfg_value if cfg_value is not None else 60

    @max_request_per_minute.setter
    def max_request_per_minute(self, value: int):
        """Override the per-minute request cap for this limiter."""
        self._max_request_per_minute = value

    @property
    def max_token_per_minute(self) -> int:
        """Tokens allowed per minute (`CFG.LLM_MAX_TOKEN_PER_MINUTE` unless overridden); zero or negative blocks all requests and `acquire` refuses it."""
        if self._max_token_per_minute is not None:
            return self._max_token_per_minute
        cfg_value = getattr(CFG, "LLM_MAX_TOKEN_PER_MINUTE", None)
        return cfg_value if cfg_value is not None else 100_000

    @max_token_per_minute.setter
    def max_token_per_minute(self, value: int):
        """Override the per-minute token cap for this limiter."""
        self._max_token_per_minute = value

    @property
    def max_token_per_request(self) -> int:
        """Tokens allowed per request (`CFG.LLM_MAX_TOKEN_PER_REQUEST` unless overridden); zero blocks all requests."""
        if self._max_token_per_request is not None:
            return self._max_token_per_request
        cfg_value = getattr(CFG, "LLM_MAX_TOKEN_PER_REQUEST", None)
        return cfg_value if cfg_value is not None else 128_000

    @max_token_per_request.setter
    def max_token_per_request(self, value: int):
        """Override the per-request token cap for this limiter."""
        self._max_token_per_request = value

    def get_effective_context_window(self, model: Any = None) -> int:
        """Return *model*'s known context window, or the configured cap.

        `max_token_per_request` defaults to a free-tier-safe rate limit, not a
        context-window estimate: for a model with a larger known window, that
        default would otherwise silently throttle every conversation to it. It
        still wins as a real ceiling once the caller (env var or
        `max_token_per_request` setter) has actually chosen it, cost control
        included.
        """
        model_window = model_capabilities.get(model).context_window
        if model_window is None or model_window <= 0:
            return self.max_token_per_request
        if is_pinned(self._max_token_per_request, "LLM_MAX_TOKEN_PER_REQUEST"):
            return min(self.max_token_per_request, model_window)
        return model_window

    @property
    def throttle_check_interval(self) -> float:
        """Seconds slept between capacity re-checks while throttled (`CFG.LLM_THROTTLE_SLEEP`, or 0.1 when that is 0)."""
        if self._throttle_check_interval is not None:
            return self._throttle_check_interval
        return getattr(CFG, "LLM_THROTTLE_SLEEP", None) or 0.1

    @throttle_check_interval.setter
    def throttle_check_interval(self, value: float):
        """Override the throttle poll interval for this limiter."""
        self._throttle_check_interval = value

    @property
    def use_tiktoken(self) -> bool:
        """Whether tokens are counted with tiktoken rather than estimated.

        Accurate but slower, and requires the `tiktoken` package. Off by
        default; enable with `TIKTOKEN_ENABLED`.
        """
        return CFG.TIKTOKEN_ENABLED

    @property
    def tiktoken_encoding(self) -> str:
        """Encoding name used when `use_tiktoken` is on (default `cl100k_base`)."""
        return CFG.TIKTOKEN_ENCODING_NAME

    def fit_context_window(
        self,
        history: list[Any],
        new_message: Any,
        reserved_tokens: int = 0,
        model: Any = None,
    ) -> list[Any]:
        """Trim complete oldest turns to fit the context limit."""
        if not history:
            return history

        context_limit = int(self.get_effective_context_window(model) * 0.90)
        # Always subtract reserved_tokens: it reflects the current system
        # prompt, while a usage anchor reflects an earlier, possibly smaller one.
        available = max(0, context_limit - reserved_tokens)

        new_msg_tokens = self._count_tokens(new_message)
        if new_msg_tokens > available:
            return []

        costs = self._history_token_costs(history)
        start = self._first_fitting_turn(history, costs, new_msg_tokens, available)
        if start <= 0:
            return history
        return remove_leading_output_returns(history[start:])

    async def acquire(
        self,
        content: Any,
        notifier: Callable[[str], Any] | None = None,
        estimated_tokens: int | None = None,
    ):
        """Wait until the request fits the current rate limits, then record it.

        *content* is counted here unless *estimated_tokens* already carries the
        number: a turn that has just fitted its history knows its own size, and
        counting it again would walk the whole history to be told what the fit
        already said.

        Returns immediately when pacing is off (`CFG.LLM_RATE_LIMIT_ENABLED`), and
        records nothing: a later enable must not inherit a window nobody was
        pacing against.

        Raises:
            RuntimeError: A per-minute budget is non-positive. Such a budget
                can never admit a request, so waiting for it would spin
                forever; it is refused instead.
        """
        if not self.pacing_enabled:
            return
        self._refuse_non_positive_budgets()
        if estimated_tokens is None:
            estimated_tokens = self._count_tokens(content)
        # A request over the whole per-minute budget can never fit: waiting
        # for an empty window is all that helps, so it goes then, never hangs.
        needed = min(estimated_tokens, self.max_token_per_minute)

        self.prune_logs()

        notified = False
        while not self.can_proceed(needed):
            wait_time = self.calculate_wait_time(needed)
            reason = self.get_limit_reason(needed)

            if notifier:
                msg = f"Rate Limit reached: {reason}. Waiting {wait_time:.1f}s..."
                notifier(stylize_info(msg))
                notified = True

            await asyncio.sleep(self.throttle_check_interval)
            self.prune_logs()

        if notified and notifier:
            notifier("\n")

        now = time.time()
        self.request_log.append(now)
        self.token_log.append((now, estimated_tokens))

    def count_tokens(self, content: Any) -> int:
        """Public alias for internal counter."""
        return self._count_tokens(content)

    def count_content_tokens(self, content: object) -> int:
        """Tokens in *content* itself, ignoring a usage anchor inside it.

        `count_tokens` prefers a provider-reported usage count when the content
        holds one, because that is what the request it describes cost.
        That request covered every message up to the response carrying it, so
        the number says nothing about a window cut out of that history: used on
        a suffix it returns the unsplit history's size however much the suffix
        dropped. This counts the content alone, which is the question to ask
        when the answer is about the content rather than about a past request.
        """
        return self._count_text_tokens(self.to_str(content))

    def truncate_text(self, text: str, max_tokens: int) -> str:
        """Truncates a string to a maximum number of tokens."""
        if self.use_tiktoken:
            try:
                # lazy: heavy third-party
                import tiktoken

                enc = tiktoken.get_encoding(self.tiktoken_encoding)
                tokens = enc.encode(text)
                if len(tokens) > max_tokens:
                    truncated_tokens = tokens[:max_tokens]
                    return enc.decode(truncated_tokens)
                return text
            except Exception as e:
                # Fallback if tiktoken fails for any reason (missing package,
                # unknown encoding name, corrupt/unfetchable BPE cache, …)
                CFG.LOGGER.debug(f"tiktoken truncate fallback: {e}")
        estimated_chars = max_tokens * 4
        if len(text) > estimated_chars:
            return text[:estimated_chars]
        return text

    def to_str(self, content: Any, skip_instructions: bool = False) -> str:
        """Flatten arbitrary message content into a string for token counting."""
        return flatten_content(content, skip_instructions)

    def prune_logs(self):
        """Drop request/token log entries older than the 60s rate window."""
        now = time.time()
        window_start = now - 60

        while self.request_log and self.request_log[0] < window_start:
            self.request_log.popleft()

        while self.token_log and self.token_log[0][0] < window_start:
            self.token_log.popleft()

    def can_proceed(self, tokens: int) -> bool:
        """Whether a request needing `tokens` fits under the current rate limits."""
        # A limit of 0 blocks everything: a request budget of 0 never admits
        # any request, and a token budget of 0 rejects any positive token ask.
        requests_ok = len(self.request_log) < self.max_request_per_minute

        current_tokens = sum(t for _, t in self.token_log)
        tokens_ok = (current_tokens + tokens) <= self.max_token_per_minute

        return requests_ok and tokens_ok

    def get_limit_reason(self, tokens: int) -> str:
        """Which limit (requests or tokens) is currently blocking progress."""
        if len(self.request_log) >= self.max_request_per_minute:
            return f"Max Requests ({self.max_request_per_minute}/min)"
        return f"Max Tokens ({self.max_token_per_minute}/min)"

    def calculate_wait_time(self, tokens: int) -> float:
        """Seconds to wait before a request needing `tokens` would be allowed."""
        now = time.time()
        wait = 1.0

        # With a request budget of 0 the log can be empty while still over-limit,
        # so the oldest entry is read only when one exists.
        if len(self.request_log) >= self.max_request_per_minute:
            if self.request_log:
                oldest = self.request_log[0]
                wait = max(0.1, 60 - (now - oldest))

        current_tokens = sum(t for _, t in self.token_log)
        if current_tokens + tokens > self.max_token_per_minute:
            needed = (current_tokens + tokens) - self.max_token_per_minute
            freed = 0
            for ts, count in self.token_log:
                freed += count
                if freed >= needed:
                    wait = max(wait, 60 - (now - ts))
                    break

        return wait

    def _refuse_non_positive_budgets(self) -> None:
        # A non-positive budget never admits a request, so `can_proceed` would
        # stay False forever: the wait loop hangs and floods the notifier.
        if self.max_request_per_minute <= 0:
            raise RuntimeError(
                "LLM_MAX_REQUEST_PER_MINUTE must be positive, got "
                f"{self.max_request_per_minute}; a non-positive per-minute "
                "request budget admits no request."
            )
        if self.max_token_per_minute <= 0:
            raise RuntimeError(
                "LLM_MAX_TOKEN_PER_MINUTE must be positive, got "
                f"{self.max_token_per_minute}; a non-positive per-minute "
                "token budget admits no request."
            )

    def _first_fitting_turn(
        self,
        history: list[object],
        costs: HistoryTokenCosts,
        new_msg_tokens: int,
        available: int,
    ) -> int:
        """Index of the oldest message to keep so history plus the new message fits.

        Returns ``len(history)`` when no turn boundary can make it fit. Turns are
        dropped whole from the front, so the running total is recomputed whenever
        a drop crosses the usage anchor or moves the active instruction window.
        """
        anchor = self._usage_anchor(history)
        if anchor is None:
            total_tokens = costs.total_from(0)
        else:
            total_tokens = anchor[1] + costs.total_from(anchor[0] + 1)

        start = 0
        while start < len(history) and total_tokens + new_msg_tokens > available:
            next_turn = self._next_turn_start(history, start)
            if next_turn is None:
                return self._fits_without_anchor(
                    anchor, costs, start, new_msg_tokens, available, len(history)
                )
            if anchor is not None and next_turn > anchor[0]:
                # The anchor's provider-reported input covered the older slice.
                # Once that response is dropped, resume local accounting for the
                # remaining messages rather than treating stale usage as current.
                anchor = None
                total_tokens = costs.total_from(next_turn)
            else:
                # Dropped turns precede any usage anchor, so their per-message
                # estimate is the only measure of the saving. The active
                # instruction may change as old messages leave the front.
                total_tokens -= sum(costs.body[start:next_turn])
                total_tokens += costs.instruction_cost_at(
                    next_turn
                ) - costs.instruction_cost_at(start)
            start = next_turn
        return start

    def _next_turn_start(self, history: list[object], after: int) -> int | None:
        for index in range(after + 1, len(history)):
            if is_turn_start(history[index]):
                return index
        return None

    def _fits_without_anchor(
        self,
        anchor: tuple[int, int] | None,
        costs: HistoryTokenCosts,
        start: int,
        new_msg_tokens: int,
        available: int,
        history_size: int,
    ) -> int:
        """Where to cut when no later turn boundary exists.

        The anchor is in the final turn and cannot shrink while retained, so
        that turn is assessed locally before it is dropped. With nothing left
        to drop, `history_size` means no cut makes it fit.
        """
        if anchor is not None and costs.total_from(start) + new_msg_tokens <= available:
            return start
        return history_size

    def _history_token_costs(self, history: list[Any]) -> HistoryTokenCosts:
        """Precompute body and active-instruction costs for each history suffix."""
        body_tokens = [
            self._count_tokens(self.to_str(message, skip_instructions=True))
            for message in history
        ]
        instruction_tokens = [self._instruction_tokens(message) for message in history]
        last_instruction = [-1] * (len(history) + 1)
        for index in range(len(history) - 1, -1, -1):
            last_instruction[index] = (
                last_instruction[index + 1]
                if last_instruction[index + 1] >= 0
                else (index if instruction_tokens[index] > 0 else -1)
            )
        return HistoryTokenCosts(body_tokens, instruction_tokens, last_instruction)

    def _instruction_tokens(self, message: Any) -> int:
        """Return *message*'s instruction cost, excluding it when absent."""
        instructions = getattr(message, "instructions", None)
        if not instructions:
            return 0
        return self._count_tokens(self.to_str(instructions, skip_instructions=True))

    def _count_tokens(self, content: Any) -> int:
        if isinstance(content, list):
            anchor = self._usage_anchor(content)
            if anchor is not None:
                index, tokens = anchor
                return tokens + self._count_text_tokens(
                    self.to_str(content[index + 1 :])
                )
        return self._count_text_tokens(self.to_str(content))

    def _count_text_tokens(self, text: str) -> int:
        if self.use_tiktoken:
            try:
                # lazy: heavy third-party
                import tiktoken

                enc = tiktoken.get_encoding(self.tiktoken_encoding)
                return len(enc.encode(text))
            except Exception as e:
                # Fall back to char/4: counting runs before every model call
                # and must never crash.
                CFG.LOGGER.debug(f"tiktoken count fallback: {e}")
        return len(text) // 4

    def _usage_anchor(self, messages: list[Any]) -> tuple[int, int] | None:
        for index in range(len(messages) - 1, -1, -1):
            usage = getattr(messages[index], "usage", None)
            input_tokens = getattr(usage, "input_tokens", 0) if usage else 0
            if isinstance(input_tokens, int) and input_tokens > 0:
                output_tokens = getattr(usage, "output_tokens", 0) or 0
                return index, input_tokens + output_tokens
        return None


llm_limiter = LLMLimiter()


def get_run_llm_limiter() -> LLMLimiter:
    """The current run's limiter, else the process-wide one."""
    return get_current_llm_limiter() or llm_limiter
