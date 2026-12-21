"""LLM UI slash-command aliases, and the thresholds `/usage` warns on."""

from __future__ import annotations

from zrb.config.env_field import EnvField, comma_join, comma_list


class LLMUICommandsMixin:
    ENV_PREFIX: str

    def __init__(self):
        self.DEFAULT_LLM_UI_COMMAND_SUMMARIZE: str = "/compress, /compact"
        self.DEFAULT_LLM_UI_COMMAND_ATTACH: str = "/attach"
        self.DEFAULT_LLM_UI_COMMAND_EXIT: str = "/q, :q, /bye, /quit, /exit"
        self.DEFAULT_LLM_UI_COMMAND_INFO: str = "/info, /help"
        self.DEFAULT_LLM_UI_COMMAND_SAVE: str = "/save"
        self.DEFAULT_LLM_UI_COMMAND_LOAD: str = "/load, /resume"
        self.DEFAULT_LLM_UI_COMMAND_REWIND: str = "/rewind"
        self.DEFAULT_LLM_UI_COMMAND_YOLO_TOGGLE: str = "/yolo"
        self.DEFAULT_LLM_UI_COMMAND_SANDBOX: str = "/sandbox"
        self.DEFAULT_LLM_UI_COMMAND_JUDGE: str = "/judge"
        self.DEFAULT_LLM_UI_COMMAND_REDIRECT_OUTPUT: str = ">, /redirect"
        self.DEFAULT_LLM_UI_COMMAND_EXEC: str = "!, /exec"
        self.DEFAULT_LLM_UI_COMMAND_SET_MODEL: str = "/model"
        self.DEFAULT_LLM_UI_COMMAND_SET: str = "/set"
        self.DEFAULT_LLM_UI_COMMAND_BTW: str = "/btw"
        self.DEFAULT_LLM_UI_COMMAND_PLAN_TOGGLE: str = "/plan"
        self.DEFAULT_LLM_UI_COMMAND_COPY: str = "/copy"
        self.DEFAULT_LLM_UI_COMMAND_CLEAR: str = "/clear, /new"
        self.DEFAULT_LLM_UI_COMMAND_USAGE: str = "/usage"
        self.DEFAULT_LLM_UI_COMMAND_GOAL: str = "/goal"
        self.DEFAULT_LLM_UI_COMMAND_TODO: str = "/todo"
        self.DEFAULT_LLM_UI_COMMAND_VOLUME: str = "/volume"
        # 20 minutes: four times the five-minute lifetime a provider's prompt
        # cache has by default, so the line stays quiet through an ordinary
        # pause and speaks once the cache has most likely gone.
        self.DEFAULT_LLM_UI_USAGE_RESUME_GAP_SECONDS: str = "1200"
        self.DEFAULT_LLM_UI_USAGE_RESUME_HISTORY_TOKENS: str = "100000"
        super().__init__()

    LLM_UI_COMMAND_SUMMARIZE = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to compress/summarize the conversation context.",
    )

    LLM_UI_COMMAND_ATTACH = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to attach a file to the conversation.",
    )

    LLM_UI_COMMAND_EXIT = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to exit the LLM UI.",
    )

    LLM_UI_COMMAND_INFO = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to display help and session info.",
    )

    LLM_UI_COMMAND_SAVE = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to save the current conversation.",
    )

    LLM_UI_COMMAND_LOAD = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to load a saved conversation.",
    )

    LLM_UI_COMMAND_REWIND = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to rewind to a previous turn.",
    )

    LLM_UI_COMMAND_YOLO_TOGGLE = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to toggle YOLO (auto-approve all tools) mode.",
    )

    LLM_UI_COMMAND_SANDBOX = EnvField(
        comma_list,
        serialize=comma_join,
        doc=(
            "Comma-separated command aliases to toggle the tool sandbox from "
            "inside a conversation (`<alias>` flips it, `<alias> on|off` names "
            "the state). The choice belongs to that session and lasts as long "
            "as it does: another session in the same process keeps its own, "
            "and `LLM_SANDBOX_ENABLED` is left as the deployment set it."
        ),
    )

    LLM_UI_COMMAND_JUDGE = EnvField(
        comma_list,
        serialize=comma_join,
        doc=(
            "Comma-separated command aliases to toggle the shell judge from "
            "inside a conversation (`<alias>` flips it, `<alias> on|off` names "
            "the state). Consultation only: `LLM_SHELL_JUDGE_AUTO_APPROVE_ENABLED` "
            "stays a deployment setting, because the half that lets a verdict "
            "skip the prompt removes a person from the loop. The choice belongs "
            "to that session, and `LLM_SHELL_JUDGE_ENABLED` is left as the "
            "deployment set it."
        ),
    )

    LLM_UI_COMMAND_REDIRECT_OUTPUT = EnvField(
        comma_list,
        serialize=comma_join,
        doc=(
            "Comma-separated command aliases acting on the *last* response: bare "
            "copies it to the clipboard, `<alias> <path>` writes it to a file."
        ),
    )

    LLM_UI_COMMAND_EXEC = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to run a shell command from within the UI.",
    )

    LLM_UI_COMMAND_SET_MODEL = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to switch the active LLM model.",
    )

    LLM_UI_COMMAND_SET = EnvField(
        comma_list,
        serialize=comma_join,
        doc=(
            "Comma-separated command aliases to set a config value or live "
            "model slot (`<alias> <name> <value>`, e.g. `/set LLM_MODEL "
            "gpt-4o` or `/set model gpt-4o`)."
        ),
    )

    LLM_UI_COMMAND_BTW = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to send a side-channel (non-history) message.",
    )

    LLM_UI_COMMAND_PLAN_TOGGLE = EnvField(
        comma_list,
        serialize=comma_join,
        doc="Comma-separated command aliases to toggle plan mode.",
    )

    LLM_UI_COMMAND_COPY = EnvField(
        comma_list,
        serialize=comma_join,
        doc=(
            "Comma-separated command aliases to copy the full conversation "
            "transcript to the clipboard."
        ),
    )

    LLM_UI_COMMAND_CLEAR = EnvField(
        comma_list,
        serialize=comma_join,
        doc=(
            "Comma-separated command aliases to start a new session without "
            "leaving the chat. The previous session stays saved."
        ),
    )

    LLM_UI_COMMAND_USAGE = EnvField(
        comma_list,
        serialize=comma_join,
        doc=(
            "Comma-separated command aliases to show what the session, the day or "
            "the week consumed (`<alias> [session|today|week|all]`): tokens, "
            "prompt-cache hits and cost where the model is priced."
        ),
    )

    LLM_UI_COMMAND_GOAL = EnvField(
        comma_list,
        serialize=comma_join,
        doc=(
            "Comma-separated command aliases to show this session's goal — the "
            "objective, the condition that says it is done, and the rounds it "
            "has used — in the panel above the input."
        ),
    )

    LLM_UI_COMMAND_TODO = EnvField(
        comma_list,
        serialize=comma_join,
        doc=(
            "Comma-separated command aliases to show this session's checklist "
            "in the panel above the input, so a list that has scrolled out of "
            "the transcript can be read again."
        ),
    )

    LLM_UI_COMMAND_VOLUME = EnvField(
        comma_list,
        serialize=comma_join,
        doc=(
            "Comma-separated command aliases to change the speech volume "
            "(`<alias> 15` sets it to fifteen percent, `<alias> +++` raises it "
            "three steps, `<alias> --` lowers two, and `<alias>` alone reports "
            "the level; a level is held to 0-200)."
        ),
    )

    LLM_UI_USAGE_RESUME_GAP_SECONDS = EnvField(
        int,
        doc=(
            "How long the conversation must have been idle — since the newest "
            "message in its saved history — before `/usage` adds its resume "
            "line. 1200 seconds is four times the five-minute lifetime a "
            "provider's prompt cache has by default: a shorter pause is usually "
            "still cached, so warning about it would be noise. 0 or negative "
            "turns the line off."
        ),
    )

    LLM_UI_USAGE_RESUME_HISTORY_TOKENS = EnvField(
        int,
        doc=(
            "How large the conversation's history must be, in tokens, for "
            "`/usage` to add its resume line. Below it, picking the thread back "
            "up costs little more than opening a new session, so there is "
            "nothing to warn about. 0 or negative turns the line off."
        ),
    )
