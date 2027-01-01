🔖 [Documentation Home](../README.md) > [Agent](README.md) > MCP

# MCP (Model Context Protocol)

Give the agent tools and data served by external **MCP servers**: databases, APIs, local services, anything that speaks the Model Context Protocol. You add a server with a JSON file; zrb loads it and the assistant can call its tools. The format is Claude Desktop's, so existing configs work as they are.

## Table of Contents

- [Quick start](#quick-start)
- [Config file format](#config-file-format)
- [Server types](#server-types)
- [Where zrb looks for config](#where-zrb-looks-for-config)
- [How MCP tools behave](#how-mcp-tools-behave)
- [Settings](#settings)
- [Related](#related)

## Quick start

Create `mcp-config.json` in your project directory (or your home directory):

```json
{
  "mcpServers": {
    "my-tool": {
      "command": "npx",
      "args": ["-y", "@my-org/my-mcp-server"],
      "env": {
        "API_KEY": "${MY_API_KEY}"
      }
    }
  }
}
```

The next `zrb llm chat` loads the server and makes its tools available. A user-built `LLMTask` or `LLMChatTask` gets MCP servers only after [`apply_common_tools(host)`](tools.md#equipping-a-custom-host-with-the-shipped-tool-surface).

## Config file format

The format is the same as [Claude Desktop's MCP configuration](https://modelcontextprotocol.io/docs/getting-started):

```json
{
  "mcpServers": {
    "<server-name>": {
      "command": "node",
      "args": ["path/to/server.js"],
      "env": { "KEY": "value" }
    },
    "<another-server>": {
      "url": "http://localhost:8080/mcp"
    }
  }
}
```

- An entry with `command` is a stdio server (a subprocess); an entry with `url` is an HTTP server.
- The file must be plain JSON, with no comments.
- **Environment placeholders**: `${VAR_NAME}` or `${VAR_NAME:-default}` in `command`, `args`, `env` and `url` values are expanded when the config is loaded. A placeholder whose variable is unset and has no default makes zrb skip that server with a warning.

### Avoid tool-name clashes with `prefix`

Any entry may set `"prefix"` (1 to 62 letters, digits, `_` or `-`; `${VAR}` is not expanded here). Every tool from that server is then exposed as `<prefix>_<tool>`. Use it when two servers ship a tool with the same name (for example both have `click`); otherwise the run aborts with `UserError: ... defines a tool whose name conflicts with existing tool`.

A tool whose prefixed name exceeds 64 characters (OpenAI's limit, the strictest provider's) is skipped with a warning, since one overlong name makes the provider reject the whole request.

```json
{
  "mcpServers": {
    "chrome-devtools": { "command": "npx", "args": ["-y", "chrome-devtools-mcp@1.10.1"] },
    "desktop": { "command": "python", "args": ["desktop_mcp.py"], "prefix": "desktop" }
  }
}
```

## Server types

### Stdio (subprocess)

The most common type. zrb spawns the server as a child process and talks to it over stdin and stdout. Required: `command`. Optional: `args`, `env`, `prefix`.

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]
    },
    "postgres": {
      "command": "uvx",
      "args": ["mcp-server-postgres", "--connection-string", "${DATABASE_URL}"]
    }
  }
}
```

### HTTP (Streamable HTTP or SSE)

For servers already running as an HTTP service. Required: `url`. Optional: `prefix`. A URL ending in `/sse` uses the SSE transport; any other URL uses Streamable HTTP.

```json
{
  "mcpServers": {
    "remote-tool": {
      "url": "https://my-mcp-server.example.com/mcp"
    },
    "legacy-sse-tool": {
      "url": "https://legacy.example.com/sse"
    }
  }
}
```

## Where zrb looks for config

zrb walks **downward from the home directory to the current working directory** and loads every config file it finds. **Later files override earlier ones** for servers with the same name, so a project config overrides a user config. For a cwd of `~/projects/myapp/backend`:

| Path | Loaded | Role |
| --- | --- | --- |
| `~/mcp-config.json` | Yes | User-global defaults |
| `~/projects/mcp-config.json` | Yes | Workspace defaults |
| `~/projects/myapp/mcp-config.json` | Yes | App-level config |
| `~/projects/myapp/backend/mcp-config.json` | Yes | Service-level config (highest priority) |

If the cwd is outside the home directory, only the cwd's config file is loaded.

## How MCP tools behave

- **Deferred loading.** MCP tool schemas stay out of each request until the model searches for them by name, so a server with many tools adds nothing to every turn's token cost.
- **Permissions.** An MCP tool has no capability tag, so it is `UNKNOWN` to the [permission policy](permissions.md#capabilities-and-tagging-your-own-tools): `read:allow` does not match it and [Plan Mode](permissions.md#plan-mode) denies it. A call that would write the MCP config file is a hard ask unless a rule denies it.
- **Sandbox.** Unvetted MCP tools can write only inside the [sandbox](sandbox.md) writable roots.
- **What a call says it is for.** zrb's own tools take a `purpose` argument: the line the narrator reads aloud instead of the tool's generic sentence, and the `🎯` line [the approval prompt](approval.md#what-the-prompt-looks-like) shows. An MCP server owns its tool schemas, so zrb adds a required `purpose` to each tool's schema on the way in, then drops the argument before the call is forwarded. The line is spoken and shown, and the server never receives an argument it did not ask for. A server that declares `purpose` itself is left alone: its schema is not touched and the value is forwarded, because that parameter is the server's own.

## Settings

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `ZRB_MCP_CONFIG_FILE` | `mcp-config.json` | Filename to look for in each directory |
| `ZRB_LLM_MCP_MAX_RETRIES` | `3` | Max times a failing MCP tool call may be retried |

To change the filename globally:

```bash
export ZRB_MCP_CONFIG_FILE=".mcp.json"
```

Or in code:

```python
from zrb.config.config import CFG
CFG.MCP_CONFIG_FILE = ".mcp.json"
```

## Related

- [Tools](tools.md): the built-in tool surface MCP tools join, and `apply_common_tools`
- [Permissions](permissions.md): MCP tools are untagged until you tag them
- [Sandbox](sandbox.md): where an MCP tool may write
- [Approval](approval.md): the prompt that shows each call's `purpose`
- [LSP](lsp.md): language-server tools, the other external tool source
- [LLM tool settings](../configuration/llm-tools.md): settings for tools, hooks, skills, LSP and the sandbox

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > MCP
