🔖 [Documentation Home](../README.md) > [Technical Specs](README.md) > LLM History Sanitization

# LLM History Sanitization (Technical Specification)

pydantic-ai sends the full conversation history to the provider every turn, and several providers reject a history they themselves produced one turn earlier. This page covers those failure modes and the defensive layer Zrb adds on top of pydantic-ai.

---

## Table of Contents

- [The Core Problem: Provider Inconsistency](#the-core-problem-provider-inconsistency)
- [Known Affected Providers](#known-affected-providers)
- [The Orphaned Tool Pair Problem](#the-orphaned-tool-pair-problem)
- [The Sanitization Layer](#the-sanitization-layer)
- [Why There Is No OpenAI Serializer Patch](#why-there-is-no-openai-serializer-patch)
- [The strip_thinking_parts Retry](#the-strip_thinking_parts-retry)
- [The Generic Opaque-400 Fallback](#the-generic-opaque-400-fallback)
- [The Deferred-Results-After-Summarization Recovery](#the-deferred-results-after-summarization-recovery)
- [The Empty-Completion Guard](#the-empty-completion-guard)
- [Re-checking a Mitigation Against a New pydantic-ai](#re-checking-a-mitigation-against-a-new-pydantic-ai)
- [File Map](#file-map)
- [Related](#related)

---

## The Core Problem: Provider Inconsistency

For a tool call without text, the provider returns:

```json
{"role": "assistant", "content": null, "tool_calls": [...]}
```

This is valid per the OpenAI spec, and pydantic-ai stores it as a `ModelResponse` with only a `ToolCallPart` (no `TextPart`). Next turn, pydantic-ai serializes the same history back:

```json
{"role": "assistant", "content": null, "tool_calls": [...]}
```

Some providers — including DeepSeek and several OpenAI-compatible APIs — **reject this identical structure** with:

```
Invalid assistant message: content or tool_calls must be set
```

This is a provider-side inconsistency, not a pydantic-ai parsing bug or a corrupt response. Thinking models behave the same way: DeepSeek R1 (and similar) emit `reasoning_content` alongside `content: null`, and echoing that message without `reasoning_content` returns:

```
Missing reasoning_content field
```

## Known Affected Providers

| Provider / Model | Symptom | Root Cause |
|---|---|---|
| DeepSeek V3.2+, V4 | `"content or tool_calls must be set"` | Rejected an assistant message with neither text nor tool calls; fixed upstream (pydantic-ai sends no such message); checked live 2026-12-25 |
| DeepSeek R1 (pre pydantic-ai 1.90) | `"Missing reasoning_content field"` | `reasoning_content` dropped from echo |
| AWS Bedrock custom models (`zai.glm-5`, etc.) | `ValidationException` (empty message) | Strict message-structure validation; exact rule not disclosed by provider |
| Ollama (some models) | HTTP 400 with tool/function error | References non-existent tool name in response |

The `is_invalid_tool_call_error` classifier retries only when the error has **both** an entity keyword (`"tool"`, `"function"`) **and** a problem keyword (`"unknown"`, `"invalid"`, `"not defined"`, `"not found"`), so a generic 400 like `"Invalid JSON body"` is not misclassified.

## The Orphaned Tool Pair Problem

A tool call whose result is missing, or a result whose call is missing, makes Bedrock and other providers return `ValidationException`. zrb's own cuts can produce one: history compression (when the conversation exceeds the token limit) splits the list into a part to summarize and a kept tail, and a call (in a `ModelResponse`) and its result (in the next `ModelRequest`) can land on different sides.

The cut itself is a token-budget cut, not a pair-aware one, because the kept tail is rendered to plain text and a cut pair therefore reaches the provider as prose. The exception is a call still awaiting its result (a pending deferred call, such as an approval in flight): it has to stay a structured `ToolCallPart` so pydantic-ai can resume it. `summarize_history` widens the tail to cover it (`pending_tail_start`) and drops any return in that structured tail whose call went into the summary (`strip_orphaned_returns`). An orphaned *call* is left for the run loop's sanitizer, because it may be legitimately pending.

## The Sanitization Layer

`sanitize_history()` runs at two points:

1. **Before every model round** (`execution.py` — `_execution_loop`, on `cursor.history`)
2. **On the result history** after a successful round (`execution.py` — `_stream_one_round`, on `result.all_messages()`)

History compression is not one of them: it runs as a history processor inside `_prepare_history()` (between the `PreCompact` and `PostCompact` hooks), and its output reaches the provider through point 1 like any other history.

The steps run in a fixed order held in the `_SANITIZE_STEPS` tuple (`history_utils.py`), so reordering is a visible edit to that tuple. Each step's output must be valid input for the next:

| Step | Function | What it fixes |
|------|----------|---------------|
| 1 | `filter_nil_content` | `None`/`""` content in any part type (replaced with `"(empty)"`, or `"null"` for `ToolReturnPart`); injects `TextPart("(tool call)")` only in a `ModelResponse` with **neither** text **nor** tool calls. A tool-call-only response is left text-less (every provider accepts it) — a placeholder there leaks `"(tool call)"` into history, which weaker models echo back as literal output. |
| 2 | `sanitize_orphaned_tool_calls` | Removes unmatched `ToolCallPart`/`ToolReturnPart` pairs; patches text-less messages left behind |
| 3 | `ensure_alternating_roles` | Merges consecutive same-role messages by concatenating their `parts` lists (prevents back-to-back assistant or user messages) |

There is no separate empty-message pass: steps 2 and 3 already drop messages left with no parts.

Step 2 is skipped when `allow_orphaned_tool_calls=True`, which must be set whenever `deferred_tool_results` is passed to the agent run: there, history `ToolCallPart`s legitimately lack a `ToolReturnPart` because their returns are in `current_results`. Removing them would silently break tool execution.

```python
# execution.py — _execution_loop
cursor.begin_round(
    sanitize_history(
        cursor.history,
        allow_orphaned_tool_calls=(cursor.results is not None),
    )
)
```

Before and after the pipeline, `_detect_problems()` logs invariant violations at DEBUG: nil content, text-less `ModelResponse`s, consecutive same-role messages, and orphaned tool pairs. It costs nothing in production and helps trace provider 400s. A problem still present *after* the pipeline means the step order (or a step's contract) is wrong.

## Why There Is No OpenAI Serializer Patch

Zrb does not patch pydantic-ai's OpenAI serializer to omit `content: null` beside `tool_calls`. DeepSeek's `"content or tool_calls must be set"` error comes from an assistant message with *neither* text nor tool calls, and pydantic-ai returns no message at all for that case. `filter_nil_content` is the object-level safeguard.

A live check against pydantic-ai 2.84's serialization, for an assistant message carrying `tool_calls`:

| Provider / model | `content: null` | `content` omitted | `content: ""` |
|---|---|---|---|
| DeepSeek API, `deepseek-chat` | 200 | 200 | 200 |
| DeepSeek API, `deepseek-reasoner` (with `reasoning_content`) | 200 | 200 | 200 |
| Ollama Cloud, `deepseek-v4.1-flash:cloud` | 200 | 200 | 200 |

If a provider starts rejecting `content: null`, prefer a model profile or a subclass of the model over patching a private class.

## The `strip_thinking_parts` Retry

Some providers reject history containing `ThinkingPart`s even after sanitization (e.g. a DeepSeek model behind a non-DeepSeek provider that can't serialize `reasoning_content`). The retry loop detects a 400 matching `"missing reasoning_content"` or `"reasoning_content field"`, or a Bedrock `ValidationException` with an empty `Message` (the GLM-5 pattern) (`is_missing_reasoning_content_error`), then `strip_thinking_parts()` removes every `ThinkingPart` from every `ModelResponse` and retries once. A message left with no parts (or no text part) gets a single `TextPart("(tool call)")` to stay valid.

## The Generic Opaque-400 Fallback

Some providers return opaque 400s with no usable message (GLM-5 on Bedrock: `ValidationException` with an empty `Message`, which the `strip_thinking_parts` retry gets first). Rather than catalog every variant, `retry_loop.py` has a catch-all that fires **once** for any unclassified HTTP 400:

1. It applies `strip_to_text_only()` to the history, collapsing each structured part to plain text **within its parent message's allowed part types** — pydantic-ai's `_map_user_message` (`models/openai.py`) hits `assert_never` on any non-`{System,User,ToolReturn,Retry}PromptPart` in a `ModelRequest`:
   - In `ModelResponse`: `BaseToolCallPart`/`NativeToolReturnPart` → `TextPart` with a `(sanitized-history)` prose label (e.g. `(sanitized-history) previously attempted to call tool …`, `(sanitized-history) previous result from tool "deploy": …`), deliberately not shaped like call syntax; a `ThinkingPart` becomes a `TextPart` of its content.
   - In `ModelRequest`: `ToolReturnPart` and tool-linked `RetryPromptPart` → `UserPromptPart` with the same kind of label (a `TextPart` inside a `ModelRequest` would crash the OpenAI mapper). Both sides of every call/return pair are stripped together, so no `tool_call_id` cross-reference survives to orphan. Nil/empty content becomes `"(empty)"`; tool results are truncated to 500 chars.
2. It appends an explainer `UserPromptPart` telling the model the `(sanitized-history)` lines are a record, not a tool-calling format to imitate, drops any pending deferred results (`clear_results`), and retries.

Plain `{"role": "user"|"assistant", "content": "..."}` text is the lowest common denominator every text-generation provider accepts.

It sits **last among the HTTP-400 handlers** in `handle_stream_error`, after transient, prompt-too-long, missing-reasoning, and invalid-tool-call, so the DeepSeek path fires first and this stays a last resort. (The deferred-mismatch handler below comes after it textually but is gated on a pydantic `UserError`, not an HTTP 400, so their order is immaterial.)

## The Deferred-Results-After-Summarization Recovery

A separate failure arises *between* deferred-tool iterations. After a deferred tool is approved or denied, the loop re-runs the agent with the resolved `DeferredToolResults`. If the summarizer ran in between, it could drop the **entire `ModelResponse` whose `tool_calls` match `current_results`** — no orphaned *part* for `allow_orphaned_tool_calls` to preserve. pydantic-ai's `_handle_deferred_tool_results` then raises a `UserError` containing *"does not contain any unprocessed tool calls"* (or *"does not contain a `ModelResponse`"*).

Two defenses cover this (see ADR-0070):

1. **Prevention (`completion.py`, `_has_resolved_deferred_requests`)** — the deferred-tool branch calls `cursor.carry_forward()` (`turn_cursor.py`), which sets `TurnCursor.history` from `run_history` as-is, never reapplying processors mid-deferral. It is unconditional because `process_deferred_requests` populates `current_results.approvals` for every resolved call (approved, denied, or hook-blocked). History processors (the summarizer included) run once per `run_agent()` call, in `_prepare_history` before the first round.

   ```python
   # runner.py — _has_resolved_deferred_requests
   cursor.carry_forward()  # history processors already ran in _prepare_history
   ```

2. **Recovery (`retry_loop.py`, `handle_stream_error`)** — a one-shot handler (gated by `deferred_mismatch_retry_done`) catches the `UserError`, clears the stale `current_results` via `RetryOutcome.clear_results`, and retries so the model generates fresh tool calls. It returns the **intact `run_history`** (not `None`) as `new_history`, because the runner assigns `outcome.new_history` to `cursor.history` unconditionally and `sanitize_history` raises `TypeError` on `None`.

## The Empty-Completion Guard

A weak or overloaded provider can also **succeed** with no real content: zero output tokens, no tool call, and empty text or just the `"(tool call)"` placeholder (from `filter_nil_content`, or imitated by the model). Unguarded, that placeholder reaches the user as the answer.

`_execution_loop` (`execution.py`) checks `is_empty_completion(cursor.output)` (`history_utils.py`) after the round — *after* the `DeferredToolRequests` branch (a deferred result is a legitimate outcome) and *before* `_finish_turn` (the `Stop` hooks). It returns `True` only for a **str** output that is blank or one of `_EMPTY_COMPLETION_MARKERS` (`"(tool call)"` and the bare `"(tool call"` imitation); structured outputs are never caught.

On a hit, `_retry_empty_completion` regenerates the turn: `history_without_trailing_response(run_history)` drops the degenerate trailing `ModelResponse` (keeping tool returns, so the deferred-resume case works), `current_message`/`current_results` reset to `None`, and it re-requests. This is bounded by `RetryState.max_empty_completion_retries` (default 2), after which it raises a clear `RuntimeError` ("Model returned an empty response …"). Real answers are non-empty prose, so it never rejects real output.

## Re-checking a Mitigation Against a New pydantic-ai

Each layer works around a *provider* bug, not a pydantic-ai one, so upgrades rarely retire any. Re-audit on a minor bump anyway: a dead layer keeps rewriting history for no reason.

Audited against **2.84.0**, the version `pyproject.toml` pins. Every layer is load-bearing except the serializer patch, which is not used:

| Layer | Verdict |
|---|---|
| `filter_nil_content` | Keep. Object-level guard against `None`/`""` content; nothing upstream normalizes this. |
| OpenAI serializer patch | Not used. DeepSeek and Ollama Cloud accept `content: null` beside `tool_calls`; see [Why There Is No OpenAI Serializer Patch](#why-there-is-no-openai-serializer-patch). |
| `sanitize_orphaned_tool_calls` | Keep. The orphans come from *zrb's* own cuts (compaction, the emergency prune to fit the window), so no upstream change can remove them. |
| `ensure_alternating_roles` | Keep. Same origin as above. |
| `strip_thinking_parts` retry | Keep. Error-triggered and free when it does not fire; the providers that reject echoed thinking still exist. |
| Opaque-400 text-only fallback | Keep. Deliberately provider-agnostic; upstream classifies transport errors, not provider quirks. |
| Deferred-mismatch recovery | Keep, and re-check the strings. It matches on `UserError` text raised by `_agent_graph`; both phrases are unchanged in 2.84.0. |
| Empty-completion guard | Keep. Guards a *successful* stream with no content — not an error path upstream ever sees. |

Two upstream changes were adopted: `ModelHTTPError` now carries `headers` and a parsed `retry_after`, which `get_retry_wait` reads before falling back to exponential backoff, and `known_model_names()` replaces unwrapping `KnownModelName.__value__` for `/model` completion.

## File Map

| File | Responsibility |
|------|---------------|
| `src/zrb/llm/engine/agent/run/history_utils.py` | `sanitize_history()`, `_SANITIZE_STEPS`, `filter_nil_content()`, `strip_thinking_parts()`, `strip_to_text_only()`, `is_empty_completion()`, `history_without_trailing_response()`, `TurnPruneFloor` |
| `src/zrb/llm/engine/agent/run/turn_cursor.py` | `TurnCursor` — the loop state `_execution_loop` threads across rounds; `carry_forward()` and `commit_round()` are the two invariants ADR-0070 depends on |
| `src/zrb/llm/contracts/shared/message.py` | `sanitize_orphaned_tool_calls()`, `ensure_alternating_roles()`, `validate_tool_pair_integrity()` |
| `src/zrb/llm/engine/agent/run/error_classifier.py` | `is_missing_reasoning_content_error()`, `is_invalid_tool_call_error()` |
| `src/zrb/llm/engine/agent/run/retry_loop.py` | Retry decisions including `strip_thinking_parts`, the opaque-400 fallback, and the deferred-mismatch recovery (`deferred_mismatch_retry_done` / `clear_results`) |
| `src/zrb/llm/engine/agent/run/execution.py` | `_execution_loop`: never reapplies history processors mid-deferral |
| `src/zrb/llm/engine/summarizer/history_summarizer/history_assembly.py` | Drops orphaned tool returns from the kept slice and re-alternates roles after compression |

## Related

- [History & Compaction](../architecture/3-peripheral-flow/history-and-compaction.md): the design this page gives the exact rules for
- [The LLM Turn](../architecture/1-spine/llm-turn.md): where `sanitize_history` runs in a round
- [Chat Request Tour](../architecture/chat-request-tour.md): the same step, file by file
- [LLM Models, Providers & Rate Limits](../configuration/llm-models.md): the retry settings
- [ADR-0070](../adr/adr-0070.md), [ADR-0071](../adr/adr-0071.md), [ADR-0072](../adr/adr-0072.md): the run-loop guards against corrupted history
- [LLM Conversation Context](../configuration/llm-context.md): the summarization settings that feed compaction
- [Maintainer Guide](../contributing/maintainer-guide.md): the test gate that protects this layer

---

🔖 [Documentation Home](../README.md) > [Technical Specs](README.md) > LLM History Sanitization
