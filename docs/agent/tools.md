🔖 [Documentation Home](../README.md) > [Agent](README.md) > Tools

# Tools

What the agent can do in your project: the tools zrb ships, and how to give it a tool of your own. Read it to find out which tool does a job, or to add one.

## Table of Contents

- [Which tools does the agent already have?](#built-in-llm-tools)
- [How do I add a tool?](#add-a-custom-tool)
- [How do I tell the model how to use a tool?](#telling-the-llm-how-to-use-a-tool)
- [Where should my tool live: one task, every chat, or a plugin?](#where-should-my-tool-live)
- [How do I keep a rarely used tool cheap?](#deferred-loading-tools)
- [How do I give my own task the shipped tools?](#equipping-a-custom-host-with-the-shipped-tool-surface)
- [Related](#related)

## Built-in LLM Tools

The built-in `zrb llm chat` task and its sub-agents get the tools below. An `LLMTask` or `LLMChatTask` you construct yourself starts with **no tools**: give it this set with [`apply_common_tools`](#equipping-a-custom-host-with-the-shipped-tool-surface), or pass your own.

Some tools register only under a condition, named in the last column. The rarely used ones are [deferred](#deferred-loading-tools): the model sees the name, and pays for the schema only when it searches.

### Shell and processes

| Tool | Function | Does | Registered |
| --- | --- | --- | --- |
| `Shell` | `run_shell_command` | Run a non-interactive shell command | always |
| `MonitorProcess` | `monitor_process` | Read, wait on or kill a background process | always |

- **`Shell` is non-interactive.** It streams output live, truncates large results and needs non-interactive flags (`-y`). It is zrb's only shell tool: a sub-agent that lists Claude's `Bash` is mapped to it on load, and `shell="bash"` asks for bash specifically.
- **Long jobs go to the background.** Pass `background=True` for dev servers and watchers to get a handle at once. A command that outruns its `timeout` is moved to the background, not killed, and the result carries a handle. That includes `sleep`: to wait for something, start it with `background=True` and call `MonitorProcess(wait=N)`.
- **Under the Linux sandbox** a timed-out command is still moved to the background. Only the background PIDs go unreported, because a PID inside the private PID namespace is not a host PID.
- **`MonitorProcess` reads only what is new.** A read returns what the process printed since the previous read, under a one-line character count, and says so when nothing arrived. `wait=N` blocks up to N seconds and returns early on exit; `kill=True` terminates.
- **An ending is announced.** A background command that ends is announced to the session that started it (`ZRB_LLM_BACKGROUND_WAKE_ENABLED`). An ending nobody polled appears once in the next turn's live context, with the tail of its output.

### File system

| Tool | Function | Does |
| --- | --- | --- |
| `LS` | `list_files` | List files up to 3 levels deep, skipping `.git`, `node_modules`, `__pycache__` and the like |
| `Glob` | `glob_files` | Find files by glob pattern (`**/*.py`) |
| `Grep` | `search_files` | Search file contents by regex |
| `Read` | `read_file` | Read a UTF-8 text file, or a range of it |
| `Write` | `write_file` | Write or append to a file |
| `Edit` | `replace_in_file` | Replace strings in one file |
| `RM` | `remove_file` | Delete a file or directory (irreversible) |
| `MV` | `move_file` | Move or rename |

- **`Grep`** takes `context_lines` (default 2), `files_only=True`, `case_sensitive=False` and `file_pattern`.
- **`Read`** numbers lines like `cat -n` (`start_line` and `end_line`, 1-indexed and inclusive). Strip the number and the tab before passing text to `Edit`, which also strips them if one slips through. PDF text comes back unnumbered. Issue parallel `Read` calls to load several files in one turn.
- **`Read` handles images.** A PNG, JPEG, GIF or WebP is attached for the model to see, scaled like `/attach`. A text-only model gets a description from `ZRB_LLM_MULTIMODAL_MODEL`. `ZRB_LLM_READ_IMAGE_ENABLED=off` turns this off. An image over `ZRB_LLM_MAX_ATTACHMENT_BYTES` or 40M pixels, or whose bytes do not decode as the type its extension names, is refused.
- **`Read` truncates at a character cap.** Narrow the range or `Grep` first.
- **`Write` checks you read first.** Overwriting a file (`mode="w"`) is refused unless this session has already read it, or wrote or edited it to its current content. Appends need no prior read. Binary files are refused in every mode.
- **`RM` checks you looked first.** It is refused unless this session has `Read` the file or listed its parent with `LS` or `Glob`.

### Web and browser

| Tool | Function | Does | Registered |
| --- | --- | --- | --- |
| `WebFetch` | `open_web_page` | Fetch a URL as Markdown, optionally summarized by a sub-agent to save tokens | always |
| `WebSearch` | `search_internet` | Search the web (Google News RSS by default; SerpAPI, Brave or SearXNG via `ZRB_SEARCH_INTERNET_METHOD`) | always |
| `BrowserNavigate`, `BrowserSnapshot`, `BrowserClick`, `BrowserType`, `BrowserScreenshot` | `navigate_browser`, `get_browser_snapshot`, `click_browser_target`, `type_browser_text`, `capture_browser_screenshot` | Drive one persistent Chromium session | `ZRB_LLM_BROWSER_ENABLED=on` (off by default) |

The five browser tools share one profile (`ZRB_LLM_BROWSER_PROFILE_DIR`) and the same public-host URL guard as `WebFetch`. `BrowserClick` and `BrowserType` have the `EXECUTE` capability, so [Plan Mode](permissions.md) denies them. Settings: [Browser Tool Configuration](../configuration/llm-tools.md#browser-tool-configuration).

### Memory, history and overflow

| Tool | Function | Does | Registered |
| --- | --- | --- | --- |
| `SearchMemory` | `search_memory` | Search facts, diary entries, weeks and logs in the memory store | `ZRB_LLM_MEMORY_ENABLED=on` (default) |
| `Remember` | `remember` | Record or revise a durable fact, open loop, diary entry or handover | same |
| `Forget` | `forget` | Retire a stored claim so it stops surfacing | same |
| `ReadToolResult` | `read_tool_result` | Page through, or filter by substring, a result spilled past `ZRB_LLM_MAX_TOOL_RESULT_CHARS` | `ZRB_LLM_TOOL_SPILL_ENABLED=on` (off by default) |
| `SearchTranscript` | `search_transcript` | Find exchanges in recorded conversations that contain every word of a query | always, deferred |

How the memory store works: [Context and Memory](context-and-memory.md).

`SearchTranscript` searches every conversation in `ZRB_LLM_HISTORY_DIR` and `subagent/{agent}/`, not only the current session. It skips `verbatim/` and `backups/`, so an exchange is never counted twice. A file that will not parse is skipped, counted and named in the result. It reads files on each call and keeps no index, because a derived index would be a second store that silently disagrees with the first. The cost is stated here because the model cannot see it from a result:

- **Whole words, not meaning.** `api` does not match `capital`, and a paraphrase of the query is a miss.
- **No ranking.** Results are newest first, not most relevant.
- **A large history is slow.** Every transcript is opened and parsed on each call, so keep the query narrow.
- **Ten results by default, fifty at most.** A cut result says how many matched in total.

### Asking, planning and goals

| Tool | Function | Does | Registered |
| --- | --- | --- | --- |
| `AskUserQuestion` | `ask_user_question` | Ask structured multiple-choice questions mid-turn | interactive sessions only |
| `TodoWrite` | `write_todos` | Create or replace the session todo list (kept in `~/.zrb/todos/<session>.json`) | always |
| `TodoRead` | `get_todos` | Read the todo list and progress | always |
| `EnterPlanMode`, `ExitPlanMode` | `enter_plan_mode`, `exit_plan_mode` | Switch to read-only planning, and ask the user to approve the plan | interactive sessions only |
| `CreateGoal`, `UpdateGoal`, `ReadGoal` | `create_goal`, `update_goal`, `read_goal` | Open, close or re-read the session goal | always |

- **`AskUserQuestion` in a non-interactive run** (`--interactive false`) is not registered. If called anyway, it short-circuits with a `[SYSTEM SUGGESTION]` instead of blocking on stdin.
- **`TodoWrite` is the only place the user sees what is left.** It replaces the whole list, which covers status updates and clearing. A write that removes tasks still happens, and the reply names them with their text, because the store keeps no history. A task sent without an `id` is given one and the reply names it, so the model sends the id back next time.
- **A goal is a completion contract**: an objective and the observable `done_when` condition. While the goal is open and inside its round budget, a turn that tries to end before `done_when` holds is continued against it. `CreateGoal` opens it (one per session, at the start of a multi-step job), `UpdateGoal` closes it `complete` or `blocked` or reopens it with `resume`, `ReadGoal` shows the rounds used and left. The goal is rendered into the live context beside the todo block: a todo list says how far the work is, the goal says what finishing means.

### Code intelligence

| Tool | Does | Registered |
| --- | --- | --- |
| `AnalyzeFile` | Ask a sub-agent a question about one file (architecture or intent, not raw content) | always, deferred |
| `AnalyzeCode` | Ask a sub-agent about a whole directory. Uses a language server for cheaper pre-analysis when one is installed (`use_lsp=True`) | always, deferred |
| `LspFindDefinition`, `LspFindReferences`, `LspGetDiagnostics`, `LspGetDocumentSymbols`, `LspGetWorkspaceSymbols`, `LspGetHoverInfo`, `LspRenameSymbol`, `LspListServers` | Language-server navigation, diagnostics and rename (`LspRenameSymbol` previews with `dry_run=True` by default) | a supported language server is on `PATH` |

`AnalyzeFile` and `AnalyzeCode` ship deferred because each spends a model call of its own, and `Grep` plus `Read` answer most of what they are asked. `Read`'s truncation header names `AnalyzeFile` at the moment it helps. Setup for the `Lsp*` tools: [LSP Support](lsp.md).

### Delegation, skills and sessions

| Tool | Does | Guide |
| --- | --- | --- |
| `DelegateToAgent`, `SearchAgent`, `GetDelegationResult`, `SendMessageToSubagent`, `SendMessageToParent` | Hand work to a sub-agent and collect the result | [Sub-agents](sub-agents.md) |
| `ActivateSkill`, `SearchSkill` | Load a skill into the session, or find one | [Skills](skills.md) |
| `ListSessions`, `SendMessageToSession` | See and message other chat sessions on this machine (`LLM_SESSION_MESSAGE_ENABLED`) | [Session Messaging](session-messaging.md) |

The delegation tools and the session tools belong to the built-in chat task, for the main agent only. Sub-agents never get them, the `minimal` prompt profile drops the delegation ones, and `apply_common_tools` does not add them. `ActivateSkill` and `SearchSkill` are part of the common set.

### Worktrees, zrb tasks and MCP

| Tool | Does | Registered |
| --- | --- | --- |
| `ListWorktrees`, `EnterWorktree`, `ExitWorktree` | List, create or resume, and clean up isolated git worktrees. Call `ListWorktrees` before `EnterWorktree` to avoid duplicates | zrb started inside a git repository |
| `ListZrbTasks`, `RunZrbTask` | List the project's zrb tasks, and run one by name from a conversation | always, deferred |
| Tools of MCP servers | Whatever your servers expose | `mcp-config.json` exists: see [MCP Support](mcp.md) |

## Add a custom tool

Any Python function is a tool. Its name, type hints and docstring are the schema the model sees, so write them for the model.

```python
def get_weather(location: str) -> str:
    """Return the current weather for a location."""
    ...  # your implementation

my_chat_task.append_tool(get_weather)
```

- **No `ctx` parameter.** The model would be asked to fill it in. For per-run state, use a factory.
- **A factory is resolved every turn.** It is a `Callable[[AnyContext], ...]` that returns one tool, a list, or `[]` to skip registration conditionally:

  ```python
  my_chat_task.append_tool_factory(lambda ctx: get_weather)
  ```

- **Tag what the tool does.** `tag(fn, Capability.READ)` declares the capability so [permission rules and Plan Mode](permissions.md) treat the tool correctly. An untagged tool is `UNKNOWN`: `read:allow` never matches it and Plan Mode denies it. The full recipe is in [Recipes → Add a tool](recipes.md#add-a-tool-to-zrb-llm-chat).
- **Other hosts have the same verbs.** `append_toolset` and `append_toolset_factory` take a pydantic-ai toolset; each list also has `prepend_`, `set_` and `remove_` forms (see [LLMChatTask API Reference](llmchat-task-reference.md#tools--toolsets)).

### Mark external content as untrusted

A tool that returns text from outside (a web page, an email, a ticket) hands the model content anyone could have written, including instructions aimed at it. Label it with `UNTRUSTED_DATA_NOTE` so the model reads it as data. zrb's own `WebFetch` and MCP tools do this.

```python
from zrb.llm.capabilities.tool_call.untrusted_data import UNTRUSTED_DATA_NOTE


def read_ticket(ticket_id: str) -> dict:
    """Return a support ticket's subject and body."""
    ticket = fetch_ticket(ticket_id)
    return {"subject": ticket.subject, "body": ticket.body, "content_is": UNTRUSTED_DATA_NOTE}
```

For a string result, append it: `f"{text}\n\n[{UNTRUSTED_DATA_NOTE}]"`. The label lowers the risk, it does not remove it. The real guard is a [permission policy](permissions.md) that makes tools that act (`edit`, `execute`) ask first.

### Attribute the cost of a tool that runs its own model

A tool that asks a model a question of its own (`AnalyzeFile`, a `WebFetch` summary) spends tokens inside a turn it does not own. Tag the run so `/usage` shows a row for it beside the conversation:

```python
from zrb.llm.contracts.shared.usage_log import usage_component

with usage_component("my_tool"):
    result, _ = await run_agent(agent=agent, message=message, message_history=[])
```

The tag travels with the run, and the block resets on exit, so the round that called the tool still records itself as `main_agent`. `test/architecture/test_every_model_run_is_attributed.py` fails when a module runs a model with neither a tag nor a line writer.

## Telling the LLM how to use a tool

A tool describes itself. Its **docstring** and type annotations become the JSON schema pydantic-ai sends on every request, so the guidance sits next to the arguments the model is filling in. Write three things into it:

- when to reach for this tool,
- the one constraint that trips callers up,
- which tool to use instead when this is the wrong one.

```python
def check_stock(warehouse_id: str, sku: str) -> dict:
    """Look up on-hand stock for one SKU in one warehouse.

    Always pass warehouse_id — a lookup without it scans every site and times
    out. An empty result means no stock on hand, not an error. To find a
    warehouse id first, use ListWarehouses.
    """
    ...
```

> **A docstring relocates token cost, it does not remove it.** pydantic-ai serializes every registered tool's docstring and schema into every request. What a docstring buys is locality: the rule is in front of the model when it matters. The lever on prompt weight is the **number** of registered tools; see [Deferred-loading tools](#deferred-loading-tools).

For a rule that is not about any one tool, append it to the system prompt instead of repeating it in N docstrings:

```python
my_chat_task.prompt_manager.append_prompt(
    "## Inventory rules\n- Never quote stock without a warehouse."
)
```

`append_prompt` content follows the built-in sections the manager includes. A task built without `prompt_manager` includes none, so there it is the whole system prompt besides `system_prompt` (see [Programming the Prompt → Rung 4](prompts.md#rung-4--the-system-prompt)). If the rule depends on live state, register a live-context provider (`add_live_context`) so it is re-evaluated every turn without invalidating the cached prompt.

## Where should my tool live?

One mental model, three channels: env vars name things, `zrb_init.py` builds things, a task argument overrides one host. For tools:

| You want the tool in… | Use | Example |
| --- | --- | --- |
| One task only | `my_task.append_tool(fn)`, or `tools=[fn]` | the snippets above |
| Every `zrb llm chat`, not sub-agents | `llm_chat.append_tool(tag(fn, Capability.READ))` in `zrb_init.py` | [Recipes](recipes.md#add-a-tool-to-zrb-llm-chat) |
| Every chat and every sub-agent, across the project | `tool_registry.append_tool(fn)` in `zrb_init.py`. Register on the registry **or** on the chat task, not both | [LLM Component Registries](component-registries.md) |
| A narrower toolbox than the default | `ZRB_LLM_TOOLS="Shell,Read,..."` | [Restricting the Toolbox](../configuration/llm-tools.md#restricting-the-toolbox-zrb_llm_tools) |
| A separate repository others install | `zrb.plugin` (`on_chat`, `auto_approve`, `tag`), guarded by `require_plugin_api` | [The Plugin API](plugins.md) |
| A tool from a server you do not write | an MCP server | [MCP Support](mcp.md) |

## Deferred-loading tools

A registered tool's schema is serialized into **every** turn's request, used or not. For a rarely needed tool, wrap it with pydantic-ai's `defer_loading=True`: the schema stays hidden until the model searches for the tool by name. This is the one real lever on tool-definition weight.

```python
from pydantic_ai import Tool

my_chat_task.append_tool(Tool(get_weather, defer_loading=True))
```

- **Discovery is the trade.** A deferred tool is invisible until searched for, so give it a name the model would think to search.
- **zrb defers its own rare tools**: `AnalyzeFile`, `AnalyzeCode`, `ListZrbTasks`, `RunZrbTask`, `LspRenameSymbol`, `LspGetWorkspaceSymbols` and MCP toolsets.
- **Some tools must not be deferred.** A tool that only makes sense beside one the model sees every turn loads eagerly: `MonitorProcess` reads the handle `Shell(background=True)` returns, and the delegation and session tools load beside `DelegateToAgent`. Revealing a deferred tool changes the tools block mid-turn, so the provider's prefix cache falls back to the instructions and tools and the whole history is sent uncached (about 100k tokens, to save roughly 900 tokens of definitions).
- **Unregister what is useless.** A tool useless in an environment is better unregistered than deferred. zrb skips the LSP tools with no language server, the worktree tools outside a git repository, and the memory tools when `ZRB_LLM_MEMORY_ENABLED` is off.

`defer_loading` is a per-turn *token* lever, unrelated to import cost. `from pydantic_ai import Tool` at module scope imports `pydantic_ai` eagerly (about 1.7s on every `zrb` invocation). Keep it off the startup path by importing and wrapping inside a factory, which runs only when the task first executes:

```python
def _deferred(ctx):
    from pydantic_ai import Tool  # imported lazily, on first run
    return Tool(get_weather, defer_loading=True)

my_chat_task.append_tool_factory(_deferred)
```

## Equipping a custom host with the shipped tool surface

To give your own `LLMTask` or `LLMChatTask` the standard tools (Read, Write, Shell, Grep, …), their guidance and the MCP toolset factory, call `apply_common_tools(host)` once, when you construct it:

```python
from zrb import LLMTask
from zrb.llm.orchestration.common_tools import apply_common_tools

my_task = LLMTask(name="my-agent", ...)
apply_common_tools(my_task)       # register shipped tools and guidance, lazily
my_task.append_tool(get_weather)  # then layer on your own
```

- **It stays import-cheap.** It only appends per-run providers through the host's public append API. Nothing resolves until the first agent build, so `pydantic_ai` stays off the `import zrb` path.
- **Hosts.** It works on `LLMChatTask`, `LLMTask` and `SubAgentManager`. The built-in `chat` agent and `sub_agent_manager` already have it applied.
- **Policy differences.** An `LLMChatTask` also gets the shell-safety policy (read-only commands auto-approve). `LLMTask` and `SubAgentManager` have no `prepend_tool_policy`, so they get the tools without it. The approval defaults (`DEFAULT_AUTO_APPROVED_TOOLS`) are not a policy list: they register into a process-wide set the cascade reads, so they hold on every route.
- **On a `SubAgentManager`**, tools are resolved *by name* from agent definitions (read-only agents are name-gated). Its `get_tool_registry` includes the shipped static set lazily, and manual registrations win name collisions.

## Related

- [Recipes](recipes.md): a tested snippet for adding a tool to `zrb llm chat`, and for building your own chat task
- [LLM Component Registries](component-registries.md): `tool_registry`, the env twin `ZRB_LLM_TOOLS`, and the three configuration channels
- [Permission Policy](permissions.md): tagging a tool's capability and deciding which calls run, ask or are denied
- [Customizing Tool Approval](approval.md): what the approval prompt shows for your tool's calls
- [Sub-agents](sub-agents.md) and [Skills](skills.md): the other two ways to extend what the agent can do
- [MCP Support](mcp.md) and [LSP Support](lsp.md): tools from servers
- [The Plugin API](plugins.md): ship a tool from its own repository
- [Hooks](hooks.md): run code around tool calls instead of adding a tool
- [LLM Tools & Extensions configuration](../configuration/llm-tools.md): every tool setting
- [Tools architecture](../architecture/2-extension-surface/tools.md): how tools are resolved and registered
- [Programming the Agent](llm-tasks.md): tools in the context of the other task-level controls
- [Programming the Prompt](prompts.md): cross-cutting rules that belong in the prompt, not a docstring
- [Context and Memory](context-and-memory.md): the memory, history and overflow tools in context
- [LLMTask API Reference](llm-task-reference.md) and [LLMChatTask API Reference](llmchat-task-reference.md): `tools`, `toolsets` and the factory parameters
- [Sandbox](sandbox.md): keep file and shell access inside the project
- [LLM timeouts and limits](../configuration/llm-limits.md): timeouts, intervals and size caps

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Tools
