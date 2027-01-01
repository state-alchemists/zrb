🔖 [Documentation Home](../README.md) > [Agent](README.md) > LSP

# LSP (Language Server Protocol)

Give the assistant IDE-like code intelligence: go-to-definition, find-references, document and workspace symbols, diagnostics, hover info and rename. A language server answers with precise symbol names, locations and types, which costs far fewer tokens than reading whole files. Install a server and zrb finds it; nothing else to configure.

## Table of Contents

- [Quick start](#quick-start)
- [Supported servers](#supported-servers)
- [How zrb finds a server](#how-zrb-finds-a-server)
- [Custom LSP servers](#custom-lsp-servers)
- [Available tools](#available-tools)
- [Use it](#use-it)
- [How it works](#how-it-works)
- [Troubleshooting](#troubleshooting)
- [Related](#related)

## Quick start

Install the server for your language (the [full list](#supported-servers) has the command for each):

```bash
pip install python-lsp-server                           # Python
go install golang.org/x/tools/gopls@latest              # Go
npm install -g typescript-language-server typescript    # TypeScript/JavaScript
rustup component add rust-analyzer                      # Rust
```

Check what zrb detects, from Python:

```python
from zrb.llm.capabilities.lsp.server.server import detect_available_lsp_servers

servers = detect_available_lsp_servers()
for name, path in servers.items():
    print(f"✅ {name}: {path}")
```

Or start `zrb llm chat` and ask *"What LSP servers are available on my system?"* — the assistant answers with the `LspListServers` tool.

## Supported servers

The built-in catalogue (`LSP_SERVER_CONFIGS` in `src/zrb/llm/capabilities/lsp/configs.py`) covers 24 servers. The **Name** column is the registry key you use in `ZRB_LLM_LSP_PREFERRED_SERVERS`.

| Language | Name | Extensions | Install Command |
| --- | --- | --- | --- |
| **Python** | `pyright` | `.py`, `.pyi`, `.pyw` | `npm install -g pyright` |
| **Python** | `pylsp` | `.py`, `.pyi`, `.pyw` | `pip install python-lsp-server` |
| **Python** | `jedi` (jedi-language-server) | `.py`, `.pyi`, `.pyw` | `pip install jedi-language-server` |
| **Go** | `gopls` | `.go` | `go install golang.org/x/tools/gopls@latest` |
| **TypeScript/JavaScript** | `typescript-language-server` | `.ts`, `.tsx`, `.js`, `.jsx`, `.mjs`, `.cjs` | `npm install -g typescript-language-server typescript` |
| **Rust** | `rust-analyzer` | `.rs` | `rustup component add rust-analyzer` |
| **C/C++** | `clangd` | `.c`, `.cpp`, `.cc`, `.cxx`, `.h`, `.hpp`, `.hxx` | `sudo apt install clangd` or `brew install llvm` |
| **Ruby** | `ruby-lsp` | `.rb`, `.rake`, `.gemspec` | `gem install ruby-lsp` |
| **Ruby** | `solargraph` | `.rb`, `.rake`, `.gemspec` | `gem install solargraph` |
| **Java** | `jdtls` | `.java` | Download from [Eclipse](https://download.eclipse.org/jdtls/) |
| **PHP** | `intelephense` | `.php`, `.phtml`, … | `npm install -g intelephense` |
| **C#** | `omnisharp` | `.cs` | `dotnet tool install -g OmniSharp` |
| **C#** | `csharp-ls` | `.cs` | `dotnet tool install -g csharp-ls` |
| **Swift** | `sourcekit-lsp` | `.swift` | Included with Xcode/Swift |
| **Kotlin** | `kotlin-language-server` | `.kt`, `.kts` | Download from [GitHub](https://github.com/fwcd/kotlin-language-server) |
| **Scala** | `metals` | `.scala`, `.sc` | Install via [coursier](https://coursier.io/) |
| **Lua** | `lua-language-server` | `.lua` | `brew install lua-language-server` |
| **YAML** | `yaml-language-server` | `.yaml`, `.yml` | `npm install -g yaml-language-server` |
| **JSON** | `json-language-server` (vscode-json-language-server) | `.json`, `.jsonc` | `npm install -g vscode-langservers-extracted` |
| **JSON** | `json-language-server-legacy` (vscode-json-languageserver) | `.json`, `.jsonc` | `npm install -g vscode-json-languageserver` |
| **HTML** | `html-language-server` (vscode-html-language-server) | `.html`, `.htm` | `npm install -g vscode-langservers-extracted` |
| **HTML** | `html-language-server-legacy` (html-languageserver) | `.html`, `.htm` | `npm install -g vscode-html-languageserver-bin` |
| **CSS** | `css-language-server` (vscode-css-language-server) | `.css`, `.scss`, `.less` | `npm install -g vscode-langservers-extracted` |
| **CSS** | `css-language-server-legacy` (css-languageserver) | `.css`, `.scss`, `.less` | `npm install -g vscode-css-languageserver-bin` |

Rows are in registry order, which decides [which server wins](#multiple-lsp-servers-conflict) when several are installed.

JSON, HTML and CSS carry two entries each. The maintained `vscode-*` binary from `vscode-langservers-extracted` is listed first, and the older `*-languageserver` package after it as the fallback, so a machine that has only the old binary keeps working. Name the `-legacy` entry in `ZRB_LLM_LSP_PREFERRED_SERVERS` to pin the old binary on a machine that has both.

## How zrb finds a server

No configuration is needed: a server counts as installed when its command is on `PATH` (checked with `shutil.which`). When several installed servers match a file, see [Multiple LSP servers conflict](#multiple-lsp-servers-conflict) to pick one.

```mermaid
flowchart TD
    S1([zrb starts, or an LSP tool is used]) --> S2["detect_available_lsp_servers() scans PATH"]
    S2 --> S3["found servers cached for the session"]
    S3 --> S4["file matched to a server by extension"]
    S4 --> S5["server started on demand, per project root"]
```

- The LSP tools are registered with the agent only when at least one server is detected.
- Detection is cached for the process lifetime. After installing a server mid-session, call `lsp_server_configs.invalidate_detection()` (from `zrb.llm.capabilities.lsp.configs`) or restart; registering a config invalidates it automatically.

## Custom LSP servers

To use a server not in the catalogue (another language, an in-house server, a custom binary), register it from your `zrb_init.py`:

```python
from zrb.llm.capabilities.lsp.configs import LSPServerConfig
from zrb.llm.capabilities.lsp.manager.manager import lsp_manager

lsp_manager.register_lsp_server(
    "zls",  # unique key, also usable in ZRB_LLM_LSP_PREFERRED_SERVERS
    LSPServerConfig(
        name="zls",
        command=["zls"],            # how to launch it (must be on PATH)
        language_ids=["zig"],       # LSP language identifiers
        file_extensions=[".zig"],   # files this server handles
    ),
)
```

Registered servers behave exactly like built-ins:

- **Auto-detection** — `detect_available_lsp_servers()` reports them when `command[0]` is on `PATH` (via `shutil.which`).
- **File matching** — a file whose extension is in `file_extensions` resolves to this server.
- **Language identifier** — a file is opened with its extension's standard identifier when the server lists it in `language_ids` (`.jsx` → `javascriptreact`, `.cpp` → `cpp`), otherwise with the first entry. A server reads a file as the language it was opened with, so `.jsx` opened as `typescript` reports every JSX tag as a syntax error.
- **Selection / preference** — the name participates in `ZRB_LLM_LSP_PREFERRED_SERVERS` and per-call `preferred_servers` ordering.
- **Override** — registering a name that already exists (e.g. `"pyright"`) replaces the built-in config for that name.

User entries are merged over the built-in table in a single module-level registry (`lsp_server_configs`). Call `register_lsp_server()` once at startup, before the first LSP query.

A runnable end-to-end example is [`examples/lsp-config`](../../examples/lsp-config/README.md).

## Available tools

| Tool | Description |
| --- | --- |
| `LspFindDefinition` | Find where a symbol is defined |
| `LspFindReferences` | Find all usages of a symbol |
| `LspGetDiagnostics` | Get errors, warnings, hints for a file |
| `LspGetDocumentSymbols` | List all symbols in a file |
| `LspGetWorkspaceSymbols` | Search symbols across workspace |
| `LspGetHoverInfo` | Get type info and docs at position |
| `LspRenameSymbol` | Rename a symbol across the project |
| `LspListServers` | List detected LSP servers |

## Use it

### In chat

```
Where is the LSPManager class defined?
Show me all symbols in src/zrb/llm/capabilities/lsp/manager/manager.py
Are there any errors in server.py?
Find all references to find_definition
What LSP servers are available?
```

### In `AnalyzeCode`

`AnalyzeCode` uses LSP automatically to pre-analyze files for symbol structure:

```python
from zrb.llm.capabilities.tool.code import analyze_code

result = await analyze_code("./src", "What classes are defined?")
```

### From Python

```python
from zrb.llm.capabilities.lsp.manager.manager import lsp_manager

# List available servers
servers = lsp_manager.list_available_servers()

# Get document symbols
symbols = await lsp_manager.get_document_symbols("src/my_file.py")

# Find definition
result = await lsp_manager.find_definition("MyClass", "src/my_file.py")

# Get diagnostics
diags = await lsp_manager.get_diagnostics("src/my_file.py")

# Clean up
await lsp_manager.shutdown_all()
```

## How it works

```mermaid
flowchart TB
    Tools["LSP Tools<br />(Lsp*)"] <--> Manager["LSP Manager<br />(Singleton)"]
    Manager -->|spawns| Server["LSP Server<br />(pylsp, gopls...)"]
    Server -->|JSON-RPC| Codebase["Your Codebase"]
```

**Symbol-based API.** LLMs think "find class MyClass", not "go to line 42, column 10", so zrb resolves positions for you:

```python
# Traditional LSP (positions)
await lsp.goto_definition(file_path, line=42, character=10)

# zrb LSP Manager (symbol names)
await lsp_manager.find_definition("MyClass", "src/my_file.py")
```

**Lazy start, per project root:**

1. First LSP call for a file → walk up to its project root (see [markers](#project-root-not-detected)).
2. Start the server process for that language and root. When the root holds a `.venv`, its `bin` (`Scripts` on Windows) goes first on the server's `PATH` and `VIRTUAL_ENV` names it, so a Python server resolves imports with the project's interpreter rather than the one zrb was installed with. A linked git worktree has no `.venv` of its own, so it borrows the main checkout's (found through the worktree's `.git` file and its `commondir`); because that environment's editable install points at the main checkout's sources, a Python server also gets the worktree's `src` (or the root, without one) first on `PYTHONPATH`, so symbols added in the worktree resolve. A worktree with its own `.venv`, and any non-worktree project, behave as above.
3. Reuse it for later calls (a dead server is restarted).
4. Stop everything with `lsp_manager.shutdown_all()`.

## Troubleshooting

### LSP Server Not Detected

**Symptom:** `LspListServers` shows fewer servers than expected.

**Solution:** make sure the binary is on your `PATH`:

```bash
# Check if binary is accessible
which pylsp
which gopls
which typescript-language-server

# Add to PATH if needed
export PATH="$HOME/.local/bin:$PATH"  # for pip-installed
export PATH="$HOME/go/bin:$PATH"        # for Go
export PATH="$(npm prefix -g)/bin:$PATH" # for npm -g
```

### LSP Server Start Failure

**Symptom:** errors when using LSP tools.

**Solution:** test the server manually:

```bash
# Test pylsp
echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"rootUri":"file:///tmp"}}' | pylsp

# Test gopls
echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"rootUri":"file:///tmp"}}' | gopls serve
```

### Every Import Reported Unresolved

**Symptom:** every write to a Python file comes back `FAILED` with `Import "…" could not be resolved` for imports that work.

**Solution:** the server is resolving against an interpreter without the project's packages. zrb hands it `<root>/.venv` when that exists (a linked worktree without one uses the main checkout's, with its own `src` first on `PYTHONPATH`); a virtualenv kept elsewhere needs its `bin` on `PATH` before zrb starts, or a `venvPath`/`venv` entry in `pyrightconfig.json`.

### Project Root Not Detected

**Symptom:** LSP works for some files but not others.

**Solution:** make sure an ancestor directory has one of these markers: `.git`, `pyproject.toml`, `setup.py`, `setup.cfg`, `requirements.txt`, `go.mod`, `Cargo.toml`, `package.json`, `build.gradle`, `pom.xml`, `Gemfile`, `composer.json`, `*.csproj`, `Makefile`, `CMakeLists.txt`.

### Multiple LSP Servers Conflict

**Symptom:** the wrong server is used for a file.

**How selection works.** For each file, the manager picks:

1. **Your preference** — `ZRB_LLM_LSP_PREFERRED_SERVERS`, tried in order; names not installed or not matching the file's extension are skipped.
2. Otherwise, the **first installed server matching the extension**, in registry order ([table above](#supported-servers); custom servers come after built-ins).

**Solution — set `ZRB_LLM_LSP_PREFERRED_SERVERS`** (comma-separated, ordered). Since non-matching names are skipped, one flat list can cover several languages; it applies to the agent's LSP tools and every other caller:

```bash
# Prefer pyright over pylsp for Python; gopls is used for Go (non-matching names skip)
export ZRB_LLM_LSP_PREFERRED_SERVERS="pyright,gopls"
```

```python
# or programmatically
from zrb import CFG
CFG.LLM_LSP_PREFERRED_SERVERS = ["pyright", "gopls"]
```

Installing only the server you want for a language also works, as a coarser lever.

**Per-call override.** A direct `get_server` call may pass its own list, which replaces the env var:

```python
from zrb.llm.capabilities.lsp.manager.manager import lsp_manager

server = await lsp_manager.get_server(
    "src/zrb/example.py",
    preferred_servers=["pyright", "pylsp", "jedi"],
)
```

## Related

- [Tools](tools.md): the tool surface the `Lsp*` tools join, and how to add your own
- [Chat](chat.md): ask the assistant about your code in the terminal chat
- [Permissions](permissions.md): `LspRenameSymbol` is approved by default only for `dry_run=true`
- [MCP](mcp.md): the other way to add external tool servers
- [LLM Tools & Extensions](../configuration/llm-tools.md): the LSP settings (`ZRB_LLM_LSP_PREFERRED_SERVERS` and friends)
- [`examples/lsp-config`](../../examples/lsp-config/README.md): register a custom server end to end

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > LSP
