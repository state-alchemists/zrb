🔖 [Documentation Home](../README.md) > [Agent](README.md) > Approval

# Approval

Control how a person is asked before a tool runs: what the prompt shows, which calls skip it, what each answer means, and where the prompt is sent. This page covers *how a human is asked*. Which calls are allowed, denied or must be asked at all is on [Permissions](permissions.md).

## Table of Contents

- [What the prompt looks like](#what-the-prompt-looks-like)
- [The three extension points](#the-three-extension-points)
- [Changing how arguments are shown](#changing-how-arguments-are-shown)
- [Skipping the prompt: tool policies](#skipping-the-prompt-tool-policies)
- [Changing what an answer means: response handlers](#changing-what-an-answer-means-response-handlers)
- [Applying it to zrb llm chat](#applying-it-to-zrb-llm-chat)
- [Register approvals with a tool](#register-approvals-with-a-tool)
- [Built-ins you can reuse](#built-ins-you-can-reuse)
- [Send the prompt somewhere else: approval channels](#send-the-prompt-somewhere-else-approval-channels)
- [Display settings without code](#display-settings-without-code)
- [Related](#related)

## What the prompt looks like

When the agent wants to run a tool that needs your approval, zrb shows a prompt like this:

```
  🎰 Executing tool 'Shell'
       🎯 Deleting the build directory before a clean rebuild
       🟡 judged caution: removes build/ with no undo
       rm -rf build
  ❓ Allow tool Execution? (✅ Y | 🛑 n | 📝 e)?
```

What each part shows:

- **The `🎯` line** is the call's `purpose`: one short phrase, written by the model, saying what the call is *for*. Every tool that carries one shows it above the tool's body. It is the same line a listener hears when [speech](voice-and-camera.md) narrates the call, so the dialog and the voice cannot disagree about why it runs. It is taken out of the arguments below it, so the prompt says it once.
- **`Shell`** shows the command syntax-highlighted for the shell that will run it. The fence grows past any backtick line the command carries, so the command is shown whole rather than partly re-read as Markdown. Any argument that departs from its default (`cwd`, `timeout`, `max_chars`, `shell`, `background`, `dangerously_skip_sandbox`) is listed under it.
- **`Write` and `Edit`** show a diff. Trailing whitespace and tabs are marked (`·` and `→`), so a change that only removes whitespace is visible rather than looking like a line deleted and added back.
- **Any other tool** shows its arguments as YAML.
- **The `judged …` line** appears only when the [shell judge](../configuration/llm-tools.md#shell-command-judge) ran. `LLM_SHELL_JUDGE_ENABLED=on` puts one small model between your rules and this prompt, and it writes one line saying what it saw: `safe`, `caution`, `dangerous`, or `unknown` when it could not finish. The circle carries the level at a glance (🟢 safe, 🟡 caution, 🔴 dangerous, ⚪ unknown) and the word beside it says the same thing exactly, because a colour is a hint and the word is the verdict. It is an annotation, not a gate: every level but `safe` still asks, and it skips the prompt only under the conditions on [Permissions → The precedence chain](permissions.md#the-precedence-chain). The reason is flattened to one line and cut at 200 characters, and a level with no reason reads as `unknown`.

## The three extension points

Three ordered lists on `LLMChatTask` control everything about the prompt: whether it appears, what it shows, and what your answer means.

| Stage | Type | Question it answers | Register with |
| --- | --- | --- | --- |
| 1. Tool policy | `ToolPolicy` | Should this call skip the prompt (approve or deny it outright)? | `append_tool_policy` / `prepend_tool_policy` / `set_tool_policies` / `remove_tool_policy` |
| 2. Argument formatter | `ArgumentFormatter` | How are the call's arguments displayed? | `append_argument_formatter` / `prepend_argument_formatter` / `set_argument_formatters` / `remove_argument_formatter` |
| 3. Response handler | `ResponseHandler` | What does the typed answer mean? | `append_response_handler` / `prepend_response_handler` / `set_response_handlers` / `remove_response_handler` |

All three also exist as constructor arguments (`tool_policies=`, `argument_formatters=`, `response_handlers=`). The types live in `zrb.llm.capabilities.tool_call`; `ToolApproved`, `ToolDenied` and `ToolCallPart` live in `zrb.llm.engine.agent.types`.

To send the prompt somewhere other than the terminal (Telegram, HTTP), use an [approval channel](#send-the-prompt-somewhere-else-approval-channels) instead. Where these stages sit relative to permission rules, YOLO and hooks is in [Permissions → The precedence chain](permissions.md#the-precedence-chain): tool policies run at level 1, before the permission ruleset.

## Changing how arguments are shown

An argument formatter receives the UI, the tool call, and the arguments section rendered so far (YAML, indented seven spaces). It returns a replacement string, or `None` to leave it unchanged:

```python
from zrb.llm.capabilities.tool_call import ArgumentFormatter
from zrb.llm.contracts.util.tool_args import parse_tool_args


async def command_formatter(ui, call, args_section: str) -> str | None:
    if call.tool_name != "Shell":
        return None  # not mine — keep whatever is there
    args = parse_tool_args(call) or {}
    return f"       $ {args.get('command', '')}\n"


chat.append_argument_formatter(command_formatter)
```

The prompt now reads:

```
  🎰 Executing tool 'Shell'
       🎯 Deleting the build directory before a clean rebuild
       $ rm -rf build
  ❓ Allow tool Execution? (✅ Y | 🛑 n | 📝 e)?
```

`Shell` already ships with more than this (`shell_formatter` fences the command for the shell that runs it and lists the non-default arguments), so read the example as the mechanics of a formatter, not as a gap to fill.

Rules a formatter follows:

- **Every formatter runs, in list order, and the last non-`None` result wins.** Each one receives the section as the previous formatter left it, so a formatter can decorate rather than replace (`return args_section + "       ⚠️ destructive\n"`).
- **It never sees the `🎯` purpose line.** That line is drawn above the section, so a formatter that replaces the body wholly cannot lose it, and none has to add it.
- **Return the string with its own trailing newline.** The instruction line is concatenated straight after it.
- **Push blocking work off the event loop** (reading a large file, computing a diff) with `await asyncio.to_thread(...)`, as the built-ins do, or the TUI freezes while it runs.

> **Order matters for `Write`, `Edit` and `Shell`.** `LLMChatTask` always places its three built-in formatters (`replace_in_file_formatter` for `Edit` and `write_file_formatter` for `Write`, which render a diff, and `shell_formatter` for `Shell`, which fences the command) at the end of the list it is constructed with. A formatter passed to the constructor or added with `prepend_argument_formatter` therefore runs *before* them and is overwritten for those tools. To change how one of them is shown, use `append_argument_formatter`, or `set_argument_formatters` to drop the built-ins entirely.

## Skipping the prompt: tool policies

A tool policy decides a call before anyone is asked. It returns `ToolApproved()`, `ToolDenied(reason)`, or hands the call on with `await next_handler(ui, call)`:

```python
from zrb.llm.capabilities.tool_call import auto_approve


async def no_force_push(ui, call, next_handler):
    # lazy: zrb.llm.engine.agent.types loads pydantic_ai
    from zrb.llm.engine.agent.types import ToolDenied
    from zrb.llm.contracts.util.tool_args import parse_tool_args

    args = parse_tool_args(call) or {}
    if call.tool_name == "Shell" and "push --force" in args.get("command", ""):
        return ToolDenied(
            "[SYSTEM SUGGESTION]: force-push is not allowed; push a new branch instead."
        )
    return await next_handler(ui, call)


chat.prepend_tool_policy(
    no_force_push,
    auto_approve("Shell", {"command": r"^(ls|pwd)\b"}),
)
```

Policies form a chain: the first to return a verdict decides, and if every policy passes the call on, the prompt is shown. The denial reason reaches the model as the tool result, so make it actionable. Match a tool by its registered name: `Shell`, not Claude's `Bash` alias. The comparison is exact, so a policy naming `Bash` matches nothing.

`auto_approve(tool_name, kwargs_patterns)` builds the common case:

- `kwargs_patterns` maps argument names to regexes, or is a predicate over the argument dict.
- With a mapping, every named argument must be present in the call and match its regex. A call that omits one is handed on, not approved. Arguments the mapping does not name are ignored.
- Omit it to approve every call to that tool.
- It never approves a call that asks for `dangerously_skip_sandbox`.

Two limits apply:

- A [permission-policy](permissions.md) `ASK` is a hard ask: a policy's `ToolApproved` is ignored for that call, while its `ToolDenied` still holds.
- A permission-policy `DENY` is re-checked at execution time, so a policy cannot approve its way past it.

## Changing what an answer means: response handlers

A response handler receives the typed answer and returns `ToolApproved(...)`, `ToolDenied(reason)`, `None` to show the prompt again, or passes the answer on with `await next_handler(ui, call, response)`:

```python
from zrb.llm.capabilities.tool_call import auto_approve

always_allowed: set[str] = set()


async def allow_remembered(ui, call, next_handler):
    # lazy: zrb.llm.engine.agent.types loads pydantic_ai
    from zrb.llm.engine.agent.types import ToolApproved

    if call.tool_name in always_allowed:
        return ToolApproved()
    return await next_handler(ui, call)


async def always_for_session(ui, call, response: str, next_handler):
    # lazy: zrb.llm.engine.agent.types loads pydantic_ai
    from zrb.llm.engine.agent.types import ToolApproved

    if response.strip().lower() != "a":
        return await next_handler(ui, call, response)
    always_allowed.add(call.tool_name)
    ui.append_to_output(f"\n  ✅ '{call.tool_name}' approved for this session.")
    return ToolApproved()


chat.prepend_tool_policy(allow_remembered)
chat.prepend_response_handler(always_for_session)
```

- **Register before the chat starts.** The interactive UI takes its copy of the three lists when it is created, so a later `prepend_*` call does not reach a session already running. State the callables close over, like `always_allowed` above, is the way to change behavior mid-session.
- **Edit arguments.** Return `ToolApproved(override_args={...})` to run the call with edited arguments; the model is told its arguments were changed.
- **Prepend your handler.** The interactive UI ends the chain with `default_response_handler`, which handles `y`/`n`/`e` (`e` opens `ZRB_EDITOR` on the arguments) and treats any other text as a denial reason sent back to the model, cut at 500 characters. If you do not prepend, the default answers first.
- **Through a channel.** When the prompt arrives through the terminal side of an [approval channel](#send-the-prompt-somewhere-else-approval-channels), only an `e`/`edit` answer reaches the response handlers. `y`, `n` and free text are decided by the channel itself, which cuts a free-text denial reason at 500 characters too.
- **The instruction line is fixed.** The `❓ Allow tool Execution? ...` line cannot change; if you add answers of your own, say so from a formatter.

## Applying it to zrb llm chat

The built-in chat task is an ordinary `LLMChatTask`; change it from your `zrb_init.py`:

```python
from zrb.builtin.llm.chat import llm_chat

llm_chat.append_argument_formatter(command_formatter)
llm_chat.prepend_tool_policy(no_force_push, allow_remembered)
llm_chat.prepend_response_handler(always_for_session)
```

Sub-agents the chat delegates to run under its approval handler (its tool policies, argument formatters and response handlers) and its approval channel. That covers a `DelegateToAgent` call, a background delegation, and any message you send later to a background sub-agent that is still live.

## Register approvals with a tool

Some approvals belong to the tool itself rather than to one chat task:

- **Always approved.** A tool that *is* the user interaction (like `AskUserQuestion`) skips approval everywhere with `register_always_auto_approve("ToolName")`, exported from `zrb`. It sits above the permission rules, so no rule of yours can stop it, which is why only the user interaction belongs there.
- **Approved by default.** A tool whose blast radius is already bounded (it writes only inside a directory zrb owns, or reads something you just approved producing) belongs one level lower: `register_default_auto_approve("ToolName")`, also exported from `zrb`. It sits *below* the rules, so your `ask` or `deny` still wins and a `PreToolUse` hook's `ask` still forces the prompt. It holds with YOLO off, which is where a prompt nobody wants costs the most.
- **Approved per argument.** When the bound is an argument rather than the whole tool, use `register_default_auto_approve_if("ToolName", predicate)`. `LspRenameSymbol` is approved only for `dry_run=true` that way.

zrb's own list lives in `DEFAULT_AUTO_APPROVED_TOOLS` (`src/zrb/llm/orchestration/common_tools.py`); [ADR-0148](../adr/adr-0148.md) records why each entry is there.

## Built-ins you can reuse

All importable from `zrb.llm.capabilities.tool_call` unless noted.

| Name | Kind | What it does | On `llm_chat` by default |
| --- | --- | --- | --- |
| `write_file_formatter` | formatter | Shows a diff for `Write`, with trailing whitespace and tabs marked | yes |
| `replace_in_file_formatter` | formatter | Shows a diff for `Edit`, with trailing whitespace and tabs marked | yes |
| `shell_formatter` | formatter | Shows a `Shell` command fenced for the shell that runs it, plus the non-default arguments | yes |
| `default_response_handler` | response handler | `y` / `n` / `e` / free-text denial | yes (interactive UI) |
| `replace_in_file_response_handler` | response handler | On `e`, opens the `Edit` replacement in `ZRB_DIFF_EDIT_COMMAND` | yes |
| `auto_approve(tool, patterns)` | policy factory | Approves matching calls | yes, for reads inside the project, notes and skill directories |
| `bash_safe_command_policy()` | policy factory | Approves read-only shell commands | yes |
| `read_file_validation_policy` | policy | Denies a `Read` of a missing file, resolved in the active worktree. A path the sandbox protects is passed on to the sandbox gate unjudged, so a missing-file answer cannot reveal whether it exists | yes |
| `replace_in_file_validation_policy` | policy | Denies an `Edit` whose `old_text` is not in the file (the file must be a regular file under 10 MiB, and a path the sandbox protects is left to the sandbox gate). Import from `zrb.llm.capabilities.tool_call.tool_policy.replace_in_file_validation` | yes |

## Send the prompt somewhere else: approval channels

A UI decides where the conversation happens. An **approval channel** decides where the "may this tool run?" question goes, so you can keep the terminal for chat and send only approvals to Telegram or an HTTP hook, or the reverse. To replace the whole front end, see [Custom UI](custom-ui.md).

Implement `AnyApprovalChannel`:

```python
from zrb.llm.capabilities.approval import AnyApprovalChannel, ApprovalContext, ApprovalResult

class TelegramApprovalChannel(AnyApprovalChannel):
    """Send approval requests to Telegram."""

    def __init__(self, bot, chat_id: int):
        self.bot = bot
        self.chat_id = chat_id

    async def request_approval(self, context: ApprovalContext) -> ApprovalResult:
        """Ask user to approve tool execution."""
        from zrb.util.cli.style import remove_style

        # Show tool info
        msg = (
            f"🔧 Tool Request\n"
            f"Name: {context.tool_name}\n"
            f"Args: {context.tool_args}\n"
            f"\nApprove? (y/n)"
        )
        await self.bot.send_message(self.chat_id, remove_style(msg))

        # Wait for response (you need to implement this)
        response = await self._wait_for_response()
        approved = response.lower() in ("y", "yes", "")

        return ApprovalResult(
            approved=approved,
            message="Approved" if approved else "Denied"
        )

    async def notify(self, message: str, context: ApprovalContext | None = None) -> None:
        """Send notification to user."""
        from zrb.util.cli.style import remove_style
        await self.bot.send_message(self.chat_id, remove_style(message))

# Register
llm_chat.approval_channels = [TelegramApprovalChannel(bot, CHAT_ID)]
```

| `AnyApprovalChannel` method | Purpose |
| --- | --- |
| `request_approval(context)` | Ask the user to approve or deny the tool execution |
| `notify(message, context)` | Send an informational message |

| `ApprovalContext` field | Description |
| --- | --- |
| `tool_name` | Name of the tool to execute |
| `tool_args` | Arguments passed to the tool |
| `tool_call_id` | Identifier for the specific tool call (required) |
| `session_id` | Session identifier (optional) |
| `conversation_id` | Conversation identifier (optional) |
| `user_id` | User identifier (optional) |
| `extra` | Extra metadata dict (optional) |

| `ApprovalResult` field | Description |
| --- | --- |
| `approved` | Whether the call may run |
| `message` | Reason shown with the decision (optional) |
| `override_args` | Replacement tool arguments, for an "edit then approve" flow (optional) |

Register channels with `llm_chat.approval_channels = [...]`, or add one next to the existing ones with `llm_chat.append_approval_channel(...)`. Once a channel is set, approvals go to the channels you added instead of the UI's own prompt. With several channels the first answer wins.

- **Built-in channels.** `TerminalApprovalChannel(ui)` routes confirmation through a UI instance you hold. `NullApprovalChannel()` auto-approves everything (YOLO).
- **Combining channels.** `resolve_approval_channel(channels)` from `zrb.llm.capabilities.approval` turns a list into one channel the way the task does: `None` for an empty list, the channel itself for one, a `MultiplexApprovalChannel` for more.
- **Driving an agent directly.** `ApprovalResult.to_pydantic_result()` converts a result to pydantic-ai's `ToolApproved` / `ToolDenied`.
- **Edit then approve.** When a result carries `override_args`, the call runs with them, and the model sees a note appended to the tool result: `[SYSTEM NOTE] The user edited this tool call's arguments before it ran.`, followed by the changed arguments. The call in history still shows what the model wrote, so without the note the result would not match its request.

A channel that approves everything:

```python
from zrb.llm.capabilities.approval import NullApprovalChannel

# Auto-approve all tool calls
llm_chat.approval_channels = [NullApprovalChannel()]
```

Or turn YOLO on for one run: `zrb llm chat --yolo true` (or a comma-separated tool list, e.g. `--yolo Write,Edit`). A runnable Telegram channel is in [`examples/chat-telegram`](../../examples/chat-telegram/README.md).

## Display settings without code

| Variable | Effect |
| --- | --- |
| `ZRB_LLM_SHOW_TOOL_CALL_DETAIL_ENABLED` | Print tool arguments as calls stream in, not only at the approval prompt |
| `ZRB_LLM_SHOW_TOOL_CALL_RESULT_ENABLED` | Print each tool's raw result |
| `ZRB_EDITOR` | Editor `e` opens on the arguments |
| `ZRB_DIFF_EDIT_COMMAND` | Diff tool `e` opens on an `Edit` replacement |
| `ZRB_LLM_SPEECH_APPROVAL_*` | What is read aloud for an approval when [speech](voice-and-camera.md) is on |

## Related

- [Permissions](permissions.md): which calls are allowed, denied or must be asked, and the full decision order
- [Custom UI](custom-ui.md): replace the whole front end, not only the approval prompt
- [Hooks](hooks.md): `PreToolUse` can rewrite or pre-decide a call; `PermissionRequest` and `PermissionResolved` observe the prompt
- [Sandbox](sandbox.md): the filesystem limit that applies after an approval
- [Tools](tools.md): the tools that raise these prompts
- [LLMChatTask reference](llmchat-task-reference.md): the constructor parameters behind the three lists and `approval_channels`
- [Tool call approval architecture](../architecture/3-peripheral-flow/tool-call-approval.md): the code path for a prompt
- [MCP](mcp.md): an MCP tool's `purpose` shows on the prompt
- [Plugins](plugins.md): a plugin can ship an approval channel or `auto_approve` policy
- [Voice and Camera](voice-and-camera.md): speech reads approvals aloud; `/handsfree` answers them by voice
- [The chat](chat.md): using `zrb llm chat`: commands, modes and sessions
- [LLMTask reference](llm-task-reference.md): every `LLMTask` parameter and method

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Approval
