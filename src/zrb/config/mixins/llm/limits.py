"""LLM limits: throttle, retries, timeouts, size caps."""

from __future__ import annotations

from zrb.config.env_field import EnvField, on_off
from zrb.config.mixins.llm.ui_runtime import get_low_power_default
from zrb.util.string.conversion import to_boolean


class LLMLimitsMixin:
    ENV_PREFIX: str

    def __init__(self):
        # Off: the governor charges the whole history to the per-minute budget,
        # which paces a long session to a crawl (see the LLM_RATE_LIMIT_ENABLED doc).
        self.DEFAULT_LLM_RATE_LIMIT_ENABLED: str = "off"
        self.DEFAULT_LLM_MAX_REQUEST_PER_MINUTE: str = "60"
        self.DEFAULT_LLM_MAX_TOKEN_PER_MINUTE: str = "128000"
        self.DEFAULT_LLM_MAX_TOKEN_PER_REQUEST: str = "128000"
        self.DEFAULT_LLM_THROTTLE_SLEEP: str = "1.0"
        # Generous for a long run, still bounding a runaway loop.
        self.DEFAULT_LLM_MAX_REQUEST_PER_RUN: str = "300"
        # Mirrors LLM_MAX_AGENTS_IN_ROSTER: generous for real fan-out, still
        # bounding an unreasonable batch.
        self.DEFAULT_LLM_MAX_PARALLEL_DELEGATIONS: str = "10"
        self.DEFAULT_LLM_MAX_CONTEXT_RETRIES: str = "5"
        self.DEFAULT_LLM_TOOL_MAX_RETRIES: str = "3"
        self.DEFAULT_LLM_MCP_MAX_RETRIES: str = "3"
        self.DEFAULT_LLM_API_MAX_RETRIES: str = "3"
        self.DEFAULT_LLM_API_MAX_WAIT: str = "60"
        self.DEFAULT_LLM_API_OUTAGE_WAIT: str = "300"
        self.DEFAULT_LLM_SSE_KEEPALIVE_TIMEOUT: str = "60000"
        self.DEFAULT_LLM_REQUEST_TIMEOUT: str = "300000"
        self.DEFAULT_LLM_INPUT_QUEUE_TIMEOUT: str = "500"
        self.DEFAULT_LLM_SHELL_KILL_WAIT_TIMEOUT: str = "5000"
        # 30 minutes: how long a foreground command that hit its timeout may keep
        # running in the background.
        self.DEFAULT_LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS: str = "1800"
        # Off: a spoken message waits for a running command rather than moving
        # it, because a misheard word must not disturb a build.
        self.DEFAULT_LLM_VOICE_MOVES_SHELL_ENABLED: str = "0"
        # A wait ends on the process exiting, on the run's cut, or on the user
        # typing, so this ceiling is only the fallback when none happens. 1800 is
        # `LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS`: past it the handle is killed and
        # there is nothing left to wait for.
        self.DEFAULT_LLM_BACKGROUND_WAIT_MAX: str = "1800"
        # On: a command that ends while the session is idle is a result nobody
        # is waiting on, which is the case a wake-up exists for.
        self.DEFAULT_LLM_BACKGROUND_WAKE_ENABLED: str = "1"
        # Five unattended turns in a row is enough to act on a result and see
        # what it started; more is a loop, not a conversation.
        self.DEFAULT_LLM_BACKGROUND_WAKE_MAX_CONSECUTIVE: str = "5"
        # On: a message another session sends is addressed to this one, and a
        # session nobody is typing in is the case delivery has to wake.
        self.DEFAULT_LLM_SESSION_MESSAGE_ENABLED: str = "1"
        # A message waits at most this long for a chat that is not mid-turn;
        # each poll reads files on disk, so a longer gap is a quieter chat.
        self.DEFAULT_LLM_SESSION_MESSAGE_POLL_INTERVAL: str = "2000"
        # The background wake-up's allowance: enough for two sessions to settle
        # a question between them, not enough to answer each other forever.
        self.DEFAULT_LLM_SESSION_MESSAGE_MAX_CONSECUTIVE: str = "5"
        self.DEFAULT_LLM_WEB_PAGE_TIMEOUT: str = "30000"
        self.DEFAULT_LLM_WEB_HTTP_TIMEOUT: str = "30000"
        self.DEFAULT_LLM_MODEL_FETCH_TIMEOUT: str = "5000"
        self.DEFAULT_LLM_GIT_CMD_TIMEOUT: str = "5000"
        self.DEFAULT_LLM_MAX_OUTPUT_CHARS: str = "100000"
        # Equals the model-facing cap, which keeps non-TTY runs fast.
        self.DEFAULT_LLM_MAX_CONSOLE_OUTPUT_CHARS: str = "100000"
        self.DEFAULT_LLM_MAX_TOOL_RESULT_CHARS: str = "100000"
        self.DEFAULT_LLM_TOOL_SPILL_ENABLED: str = "off"
        self.DEFAULT_LLM_MAX_COMPLETION_FILES: str = "5000"
        # 1568px is Anthropic's no-extra-cost image tier; JPEG q85 is
        # near-lossless for screenshots at half the PNG size.
        self.DEFAULT_LLM_MAX_IMAGE_DIMENSION: str = "1568"
        self.DEFAULT_LLM_IMAGE_JPEG_QUALITY: str = "85"
        # 20MB: above a phone photo or voice memo, under provider ceilings,
        # small enough to keep on-disk history bounded.
        self.DEFAULT_LLM_MAX_ATTACHMENT_BYTES: str = "20000000"
        # On: a text-only model still gets a description or a clear refusal.
        self.DEFAULT_LLM_READ_IMAGE_ENABLED: str = "on"
        super().__init__()

    LLM_RATE_LIMIT_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "When on, the agent paces itself against LLM_MAX_REQUEST_PER_MINUTE "
            "and LLM_MAX_TOKEN_PER_MINUTE before every model request.\n\n"
            "Off by default. Each request is charged the whole context it sends, "
            "so a long session against a 128k-token budget waits most of a minute "
            "between steps while providers already return 429s that the retry "
            "path handles. Turn it on for a free tier that needs client-side "
            "pacing. The per-request cap (LLM_MAX_TOKEN_PER_REQUEST) still trims "
            "the context to fit the window either way."
        ),
    )

    LLM_MAX_REQUEST_PER_MINUTE = EnvField(
        int,
        aliases=["LLM_MAX_REQUEST_PER_MINUTE", "LLM_MAX_REQUESTS_PER_MINUTE"],
        doc=(
            "Maximum number of LLM requests allowed per minute when "
            "LLM_RATE_LIMIT_ENABLED is on.\n\n"
            "Default is conservative to accommodate free-tier LLM providers."
        ),
    )

    # Reads either alias; setter writes the plural TOKENS_ form.
    LLM_MAX_TOKEN_PER_MINUTE = EnvField(
        int,
        aliases=["LLM_MAX_TOKEN_PER_MINUTE", "LLM_MAX_TOKENS_PER_MINUTE"],
        write_key="LLM_MAX_TOKENS_PER_MINUTE",
        doc=(
            "Maximum number of LLM tokens allowed per minute when "
            "LLM_RATE_LIMIT_ENABLED is on. The whole context a request sends "
            "counts against it.\n\n"
            "Default is conservative to accommodate free-tier LLM providers."
        ),
    )

    LLM_MAX_TOKEN_PER_REQUEST = EnvField(
        int,
        aliases=["LLM_MAX_TOKEN_PER_REQUEST", "LLM_MAX_TOKENS_PER_REQUEST"],
        write_key="LLM_MAX_TOKENS_PER_REQUEST",
        doc="Maximum number of tokens allowed per individual LLM request.",
    )

    LLM_THROTTLE_SLEEP = EnvField(
        float,
        doc="Number of seconds to sleep when throttling is required.",
    )

    LLM_MAX_REQUEST_PER_RUN = EnvField(
        int,
        doc=(
            "Maximum model requests a single agent run may make before it is "
            "halted. The backstop for a run that stops converging — retrying an "
            "edit it has already tried, or re-reading output it has already "
            "seen — which the prompt tells the model to stop doing but nothing "
            "could enforce. 0 or negative disables the cap."
        ),
    )

    LLM_MAX_PARALLEL_DELEGATIONS = EnvField(
        int,
        doc=(
            "Maximum sub-agent tasks DelegateToAgent's fan-out (`tasks=[...]`) "
            "runs concurrently in one call. Each concurrent task is its own LLM "
            "run against the shared rate limiter and, if isolate_worktree is "
            "set, its own git worktree — unbounded fan-out lets one call "
            "multiply both unboundedly. 0 or negative disables the cap."
        ),
    )

    LLM_MAX_CONTEXT_RETRIES = EnvField(
        int, doc="Maximum retries for context-related errors."
    )

    LLM_TOOL_MAX_RETRIES = EnvField(int, doc="Maximum retries for tool calls.")

    LLM_MCP_MAX_RETRIES = EnvField(
        int, doc="Maximum retries for a failing MCP tool call."
    )

    LLM_API_MAX_RETRIES = EnvField(
        int,
        doc=(
            "Max retries for transient provider errors (429, 5xx). "
            "0 or 1 disables retrying."
        ),
    )

    LLM_API_MAX_WAIT = EnvField(
        int,
        doc="Maximum seconds to wait between retries (honors Retry-After header).",
    )

    LLM_API_OUTAGE_WAIT = EnvField(
        int,
        doc=(
            "Seconds a run keeps retrying while the provider cannot be reached "
            "(DNS failure, refused or reset connection), separate from "
            "LLM_API_MAX_RETRIES. 0 leaves them to LLM_API_MAX_RETRIES."
        ),
    )

    LLM_SSE_KEEPALIVE_TIMEOUT = EnvField(
        int, doc="Timeout in milliseconds for SSE keepalive messages."
    )

    LLM_REQUEST_TIMEOUT = EnvField(
        int, doc="Default timeout in milliseconds for LLM requests."
    )

    LLM_INPUT_QUEUE_TIMEOUT = EnvField(
        int, doc="Timeout in milliseconds for polling the input queue."
    )

    LLM_SHELL_KILL_WAIT_TIMEOUT = EnvField(
        int, doc="Timeout in milliseconds to wait after killing a shell process."
    )

    LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS = EnvField(
        int,
        doc=(
            "Seconds a command that outran its Shell timeout keeps running in "
            "the background before the CLI kills it. The command is not killed at "
            "the timeout itself, so the work it already did survives and the "
            "model gets a handle to monitor. 0 disables this and restores the "
            "kill-at-timeout behaviour. A command that is only a `sleep` is "
            "always killed: a delay is the work, not a job to finish later. A "
            "`sleep` guarding later work in the same command is a poll, not a "
            "delay, and moves to the background like any other command."
        ),
    )

    LLM_VOICE_MOVES_SHELL_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Let a dictated message move a running Shell command to the "
            "background, the way Ctrl+G does, so the words are read in the same "
            "turn instead of after the command. Off (the default) keeps speech "
            "waiting for the command: a misheard word must not take a build out "
            "of the foreground. Speech never interrupts the turn either way — "
            "this only decides whether a command steps aside."
        ),
    )

    LLM_BACKGROUND_WAIT_MAX = EnvField(
        int,
        doc=(
            "Maximum seconds a single GetDelegationResult/MonitorProcess `wait` "
            "call may block before returning a 'still running' status. A wait the "
            "ceiling cuts short says how long it held, and that the ceiling is why. "
            "This one is in SECONDS (LLM-facing), unlike the millisecond timeouts "
            "above."
        ),
    )

    LLM_BACKGROUND_WAKE_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Tell the session when a background Shell command ends, so a result "
            "that arrives while nobody is typing is read instead of waiting for "
            "the next message. A running turn reads it at its next model "
            "request; an idle session takes a turn of its own. Off leaves the "
            "exit to show up in the live context of the next turn."
        ),
    )

    LLM_BACKGROUND_WAKE_MAX_CONSECUTIVE = EnvField(
        int,
        doc=(
            "How many background-command wake-ups may reach a session in a row "
            "with no message from the user in between; a wake-up past that is "
            "left to the live context of the next turn. A turn started by a "
            "wake-up can start another command, which wakes it again, so this "
            "is what stops a loop. 0 removes the limit."
        ),
    )

    LLM_SESSION_MESSAGE_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Let separate zrb chat sessions on this machine message each other: "
            "the main agent gets ListSessions and SendMessageToSession, and a "
            "terminal chat reads its inbox every "
            "{ENV_PREFIX}_LLM_SESSION_MESSAGE_POLL_INTERVAL ms. A running turn "
            "reads a message at its next model request; an idle session takes "
            "a turn of its own. Off removes the tools and stops reading the "
            "inbox; messages already sent wait there."
        ),
    )

    LLM_SESSION_MESSAGE_POLL_INTERVAL = EnvField(
        int,
        default_factory=lambda c: get_low_power_default(
            c, "LLM_SESSION_MESSAGE_POLL_INTERVAL"
        ),
        doc=(
            "How often, in milliseconds, a terminal chat looks in its session "
            "inbox and refreshes its presence record. A message can wait this "
            "long before the chat sees it. Never below 500 and never above 10000, "
            "so the presence record stays fresh. The reader "
            "does not run while {ENV_PREFIX}_LLM_SESSION_MESSAGE_ENABLED is off."
        ),
    )

    LLM_SESSION_MESSAGE_MAX_CONSECUTIVE = EnvField(
        int,
        doc=(
            "How many messages from other sessions may reach a session in a "
            "row with no message from the user in between; later ones wait in "
            "the inbox until the user writes. Each can start a turn whose reply "
            "goes back to the sender and starts a turn there, so this is what "
            "stops two sessions answering each other forever. 0 removes the "
            "limit."
        ),
    )

    LLM_WEB_PAGE_TIMEOUT = EnvField(
        int, doc="Timeout in milliseconds for web page loading (Playwright)."
    )

    LLM_WEB_HTTP_TIMEOUT = EnvField(
        int, doc="Timeout in milliseconds for HTTP requests."
    )

    LLM_MODEL_FETCH_TIMEOUT = EnvField(
        int, doc="Timeout in milliseconds for fetching model lists."
    )

    LLM_GIT_CMD_TIMEOUT = EnvField(
        int,
        doc=(
            "Timeout in milliseconds for the git commands that build live/system "
            "context (branch, status, log, and the is-a-git-dir probe). Does not "
            "apply to agent-invoked git work (snapshots, worktrees), which is "
            "open-ended by nature."
        ),
    )

    LLM_MAX_OUTPUT_CHARS = EnvField(
        int,
        doc="Maximum characters for tool output (shell commands, file reads).",
    )

    LLM_MAX_CONSOLE_OUTPUT_CHARS = EnvField(
        int,
        doc=(
            "Cap (characters) on how much of a shell command's output is "
            "mirrored to the console. Separate from LLM_MAX_OUTPUT_CHARS, "
            "which caps what the model sees: a human watching a build wants "
            "far more scrollback than the model needs, but neither wants a "
            "runaway command echoed line by line. Beyond the cap the output "
            "is still captured and still reaches the model."
        ),
    )

    LLM_MAX_TOOL_RESULT_CHARS = EnvField(
        int,
        doc=(
            "Global backstop cap (characters) on every tool's model-facing "
            "result, applied after the tool runs. Catches outputs not already "
            "capped by a tool (Grep, AnalyzeCode, web, MCP). 0 disables it; "
            "only the model-facing text is affected, not structured returns."
        ),
    )

    LLM_TOOL_SPILL_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "When on, a tool result whose model-facing text exceeds "
            "LLM_MAX_TOOL_RESULT_CHARS is spilled (losslessly) to a queryable "
            "local store instead of being passed whole; the model gets a "
            "ReadToolResult handle plus a preview. Off by default."
        ),
    )

    LLM_MAX_IMAGE_DIMENSION = EnvField(
        int,
        doc="Longest-edge cap (pixels) applied to attached images before send.",
    )

    LLM_IMAGE_JPEG_QUALITY = EnvField(
        int,
        doc="JPEG quality (1-95) used when re-encoding photos. Ignored for PNGs.",
    )

    LLM_MAX_COMPLETION_FILES = EnvField(
        int, doc="Maximum number of files for completion."
    )

    LLM_MAX_ATTACHMENT_BYTES = EnvField(
        int,
        doc=(
            "Maximum file size (bytes) accepted by /attach and other "
            "attachment paths. Checked before the file is read. "
            "0 or negative disables the cap."
        ),
    )

    LLM_READ_IMAGE_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "When on, Read on a PNG, JPEG, GIF or WebP file shows the image to "
            "the model as an attachment (described via LLM_MULTIMODAL_MODEL "
            "for a text-only model) instead of refusing it as binary. Capped "
            "by LLM_MAX_ATTACHMENT_BYTES."
        ),
    )
