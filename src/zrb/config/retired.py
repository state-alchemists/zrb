"""Settings zrb no longer reads and what took their place.

`Config.get_retired_env_keys` reports these settings at startup; keys and
replacement settings omit the environment prefix.
"""

RETIRED_SETTINGS: dict[str, str] = {
    # 4.24.0: one switch covers file tools and spawned commands alike.
    "LLM_SANDBOX_OS_SHELL": (
        "the sandbox now contains file tools and wraps shell commands with "
        "one switch; LLM_SANDBOX_ENABLED decides both"
    ),
    # After 4.17.1: the judge forks the turn, and a provider cache belongs to
    # one model.
    "LLM_FINISH_NUDGE_MODEL": "nothing: the judge runs on the turn's model",
    "LLM_HOOK_FINISH_NUDGE_MODEL": "nothing: the judge runs on the turn's model",
    "LLM_HOOK_FINISH_NUDGE_THINKING": "nothing: the judge forks the turn's settings",
    # 4.0.0: deprecated aliases.
    "ENABLE_BUILTIN_TASKS": "BUILTIN_TASKS_ENABLED",
    "ENABLE_TIKTOKEN": "TIKTOKEN_ENABLED",
    "SHOW_UNRECOMMENDED_COMMAND_WARNING": "SHOW_UNRECOMMENDED_COMMAND_WARNING_ENABLED",
    "LLM_ENABLE_BUILTIN_AGENTS": "LLM_BUILTIN_AGENTS_ENABLED",
    "LLM_ENABLE_BUILTIN_SKILLS": "LLM_BUILTIN_SKILLS_ENABLED",
    "LLM_ENABLE_REWIND": "LLM_REWIND_ENABLED",
    "LLM_ENABLE_TOOL_SPILL": "LLM_TOOL_SPILL_ENABLED",
    "LLM_ENABLE_READ_IMAGE": "LLM_READ_IMAGE_ENABLED",
    "LLM_ENABLE_RATE_LIMIT": "LLM_RATE_LIMIT_ENABLED",
    "LLM_CAMERA_ENABLE_TOOL": "LLM_CAMERA_TOOL_ENABLED",
    "LLM_SCREENSHOT_ENABLE_TOOL": "LLM_SCREENSHOT_TOOL_ENABLED",
    "LLM_DICTATION_ENABLE_ECHO_CANCEL": "LLM_DICTATION_ECHO_CANCEL_ENABLED",
    "LLM_UI_ENABLE_MARKDOWN_MATH": "LLM_UI_MARKDOWN_MATH_ENABLED",
    "LLM_UI_ENABLE_MARKDOWN_MERMAID": "LLM_UI_MARKDOWN_MERMAID_ENABLED",
    "LLM_SEARCH_HOME": "LLM_SEARCH_HOME_ENABLED",
    "LLM_SEARCH_PROJECT": "LLM_SEARCH_PROJECT_ENABLED",
    "LLM_SHOW_OLLAMA_MODELS": "LLM_SHOW_OLLAMA_MODELS_ENABLED",
    "LLM_SHOW_PYDANTIC_AI_MODELS": "LLM_SHOW_PYDANTIC_AI_MODELS_ENABLED",
    "LLM_SHOW_TOOL_CALL_DETAIL": "LLM_SHOW_TOOL_CALL_DETAIL_ENABLED",
    "LLM_SHOW_TOOL_CALL_RESULT": "LLM_SHOW_TOOL_CALL_RESULT_ENABLED",
    "LLM_SANDBOX_ALLOW_ESCAPE": "LLM_SANDBOX_ALLOW_ESCAPE_ENABLED",
    "WEB_AUTH_SECURE_COOKIES": "WEB_AUTH_SECURE_COOKIES_ENABLED",
    "WEB_ENABLE_SECURE_COOKIES": "WEB_AUTH_SECURE_COOKIES_ENABLED",
    "LLM_UI_SHOW_RUNTIME_TIMERS": "LLM_UI_SHOW_RUNTIME_TIMERS_ENABLED",
    "LLM_DICTATION_DETECT_EMOTION": "LLM_DICTATION_DETECT_EMOTION_ENABLED",
    "LLM_DICTATION_EMOTION_OUT_OF_PROCESS": "LLM_DICTATION_EMOTION_OUT_OF_PROCESS_ENABLED",
    "LLM_VOICE_MOVES_SHELL": "LLM_VOICE_MOVES_SHELL_ENABLED",
    "LLM_BACKGROUND_WAKE": "LLM_BACKGROUND_WAKE_ENABLED",
    "LLM_INJECT_PROJECT_INSTRUCTIONS": "LLM_INJECT_PROJECT_INSTRUCTIONS_ENABLED",
    "LLM_SPEECH_MISSING_BLOCK_NOTICE_ENABLED": "LLM_SPEECH_BLOCK_NOTICE_ENABLED",
    # 4.0.0: the speech summarizer (ADR-0256).
    "LLM_SPEECH_SUMMARIZE_ABOVE_CHARS": "nothing: every reply is read whole",
    "LLM_SPEECH_SUMMARY_MODEL": "LLM_SPEECH_REPAIR_MODEL",
    "LLM_SPEECH_SUMMARY_TIMEOUT": "LLM_SPEECH_REPAIR_TIMEOUT",
    # 4.1.x: the self-review gate became the finish-nudge judge (ADR-0212).
    "LLM_SELF_REVIEW_ENABLED": "LLM_FINISH_NUDGE_ENABLED",
    "LLM_SELF_REVIEW_MODEL": "nothing: the judge runs on the turn's model",
    "LLM_SELF_REVIEW_TIMEOUT": "LLM_FINISH_NUDGE_TIMEOUT",
    "LLM_SELF_REVIEW_MAX_TRACKED_TURNS": "LLM_FINISH_NUDGE_MAX_TRACKED_TURNS",
    "LLM_SELF_REVIEW_MAX_ROUNDS": "nothing: a turn is nudged once",
    # 3.33.0: the journal, replaced by the memory store (ADR-0116).
    "LLM_JOURNAL_INDEX_FILE": "nothing: the journal was removed",
    "LLM_JOURNAL_INDEX_MAX_CHARS": "nothing: the journal was removed",
    "LLM_JOURNAL_HUD_MAX_ENTRIES_PER_SECTION": "nothing: the journal was removed",
    "LLM_JOURNAL_CATALOG_MAX_ENTRIES": "nothing: the journal was removed",
    "LLM_JOURNAL_CLAIMS_PER_TURN": "nothing: the journal was removed",
    "LLM_JOURNAL_CLAIMS_MAX_CHARS": "nothing: the journal was removed",
    "LLM_JOURNAL_AUTO_SEARCH_ENABLED": "nothing: the journal was removed",
    "LLM_JOURNAL_AUTO_SEARCH_MAX_HITS": "nothing: the journal was removed",
    "LLM_JOURNAL_GIT_ENABLED": "LLM_MEMORY_GIT_ENABLED",
    "LLM_JOURNAL_COMPLIANCE_ENABLED": "LLM_MEMORY_REVIEWER_ENABLED",
    "LLM_JOURNAL_COMPLIANCE_TURNS": "nothing: the memory reviewer runs every turn",
    "LLM_JOURNAL_LOCK_TIMEOUT": "LLM_MEMORY_LOCK_TIMEOUT",
    "LLM_JOURNAL_ENABLED": "nothing: the journal was removed",
    "LLM_JOURNAL_DIR": "LLM_NOTES_DIR",
    # 3.26.0: the RAG tool.
    "RAG_EMBEDDING_API_KEY": "nothing: the RAG tool was removed",
    "RAG_EMBEDDING_BASE_URL": "nothing: the RAG tool was removed",
    "RAG_EMBEDDING_MODEL": "nothing: the RAG tool was removed",
    "RAG_CHUNK_SIZE": "nothing: the RAG tool was removed",
    "RAG_OVERLAP": "nothing: the RAG tool was removed",
    "RAG_MAX_RESULT_COUNT": "nothing: the RAG tool was removed",
    # 3.26.0: the summary cap became a ratio.
    "LLM_SUMMARY_MAX_TOKENS": "LLM_SUMMARY_MAX_TOKEN_RATIO",
    # 3.15.0: the Pipecat input tap.
    "LLM_DICTATION_PIPECAT_ENABLED": (
        "nothing: the Pipecat input tap is gone; the service a session listens "
        "and speaks through is named by LLM_DICTATION_BACKEND and "
        "LLM_SPEECH_BACKEND"
    ),
    # 3.14.0: dictation stop handling.
    "LLM_DICTATION_BARGE_IN_ACTION": (
        "nothing: anything said over the assistant steers the turn, and a stop cancels it"
    ),
    "LLM_DICTATION_TURN_END_TIMEOUT": (
        "nothing: only barge_in_action=cancel waited for a cancelled turn"
    ),
    "LLM_DICTATION_ECHO_COOLDOWN": (
        "nothing: the microphone no longer goes deaf after the assistant stops speaking; "
        "what it hears then is held by loudness instead, against the barge-in "
        "margin"
    ),
    "LLM_DICTATION_SELF_ECHO_MATCH": (
        "nothing: barge-in holds the assistant's own voice by loudness instead"
    ),
    "LLM_DICTATION_SELF_ECHO_TAIL": (
        "nothing: barge-in holds the assistant's own voice by loudness instead"
    ),
    "LLM_DICTATION_TRAILING_WORDS": (
        "nothing: an utterance now ends after LLM_DICTATION_MIN_SILENCE "
        "once it has words"
    ),
    # 3.14.0: speech length limits.
    "LLM_SPEECH_MAX_CHARS": "nothing: the whole reply is read",
    "LLM_SPEECH_SUMMARIZE": "nothing: every reply is read whole",
    "LLM_SPEECH_ON_SCREEN_NOTE": "nothing: the whole reply is read",
    # 3.10.0: voice, split into dictation and camera.
    "LLM_VOICE_ENABLED": "/voice is always offered",
    "LLM_VOICE_MODE": "LLM_DICTATION_BACKEND",
    "LLM_VOICE_PUSH_TO_TALK_KEY": "/voice starts recording and a pause stops it",
    "LLM_VOICE_OPENAI_MODEL": "LLM_DICTATION_OPENAI_MODEL",
    "LLM_VOICE_GOOGLE_MODEL": "LLM_DICTATION_GOOGLE_MODEL",
    "LLM_VOICE_VOSK_MODEL_NAME": "LLM_DICTATION_VOSK_MODEL_NAME",
    "LLM_VOICE_VOSK_MODEL_URL": "LLM_DICTATION_VOSK_MODEL_URL",
    "LLM_UI_COMMAND_VOICE": "LLM_DICTATION_COMMANDS",
    "LLM_UI_COMMAND_PHOTO": "LLM_CAMERA_COMMANDS",
    # 2.54.0: the journal reminder.
    "LLM_INCLUDE_JOURNAL_REMINDER": "nothing: the journal tools replace the reminder",
}

# Values of a setting that is still read but no longer means what it did, mapped
# to the value that replaces it. A retired name is ignored, so it is reported;
# a retired value is silently coerced, which is the same surprise without the
# paper trail, so it is reported the same way.
RETIRED_SETTING_VALUES: dict[str, dict[str, str]] = {
    # 4.20.0: push-to-talk became on-demand. Only `hands_free` is matched, so a
    # config still saying `ptt` read as `on_demand` without saying so.
    "LLM_DICTATION_MODE": {
        "ptt": "on_demand",
        "push_to_talk": "on_demand",
        "push-to-talk": "on_demand",
    },
}
