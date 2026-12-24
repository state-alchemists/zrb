🔖 [Documentation Home](../README.md) > [Task Types](./) > Built-in Helpers

# Built-in Helper Tasks

Zrb ships built-in tasks for common developer operations. Importing `zrb` itself is lazy and does not register built-in groups; the CLI entry point (`serve_cli`, when `CFG.BUILTIN_TASKS_ENABLED` / `ZRB_BUILTIN_TASKS_ENABLED` is `on`, the default) or an explicit `import zrb.builtin` registers them on `cli`. You can also import individual tasks and bind them to your own `cli` group.

These are organized into conceptual modules within `zrb.builtin`.

---

## Table of Contents

- [Available Modules](#available-modules)
- [How to Use](#how-to-use-built-in-tasks)
- [Quick Reference](#quick-reference)

---

## Available Modules

> Each task below is registered under its group with a short **alias** as the actual CLI subcommand — e.g. the base64-encode task's internal name is `encode-base64`, but its alias is `encode`, so the runnable command is `zrb util base64 encode` (not `zrb util base64 encode-base64`). The **Command** column below always shows the real, runnable `zrb ...` invocation. The internal task name (used for `from zrb.builtin import ...`, see [Quick Reference](#quick-reference)) is only mentioned where it differs obviously from the alias.

### 🌐 Server and version (root)

| Command | Description |
|---------|-------------|
| `zrb server start` | Start the web UI server (`ZRB_WEB_HTTP_HOST` / `ZRB_WEB_HTTP_PORT`); see [Web UI](../advanced-topics/web-ui.md) |
| `zrb version` | Print the installed Zrb version |

### 📦 Base64 (`util base64`)

Encode, decode, and validate base64 strings.

| Command | Description |
|---------|-------------|
| `zrb util base64 encode` | Encode string to base64 (`--url-safe` for the `-_` alphabet) |
| `zrb util base64 decode` | Decode base64 to string (`--url-safe` for the `-_` alphabet) |
| `zrb util base64 validate` | Validate base64 string (accepts base64 of binary data, not only UTF-8 text) |

### 💻 Remote (`remote`)

Run a command on, or check connectivity from, many machines at once. Register machines and endpoints in `zrb_init.py`:

```python
from zrb import Host, Target, host_inventory, target_inventory

host_inventory.add(
    Host("node1", labels=["k8s"], remote_host="10.0.0.11", remote_user="ops", remote_ssh_key="~/.ssh/id_ed25519"),
    Host("me", labels=["k8s"]),  # no remote_host: runs locally
)
target_inventory.add(
    Target("nexus", host="nexus.corp", port=8081, kind="http", labels=["registry"]),
    Target("gitlab", host="gitlab.corp", port=22, labels=["registry"]),
)
```

| Command | Description |
|---------|-------------|
| `zrb remote run --host-labels k8s --command hostname` | Run a command on every host whose name or label matches |
| `zrb remote check --host-labels k8s --target-labels registry` | Show whether each host can reach each target |

**Options.** `--host-labels` / `--target-labels` take **one** label or name (choices are offered from what you registered); a host or target may carry several labels, and an empty value selects everything. `--format` is `table` (rendered), `markdown` (raw), `csv` (plain rows) or `json` (raw statuses: `[{"host", "remote_host", "ok", "output"}]` for `run`, `[{"host", "remote_host", "targets": {name: status}, "target_addresses": {name: address}}]` for `check`). Every format shows each host's `remote_host` (`(local)` in table, markdown; empty in csv; `null` in json) and, for `check`, each target's address (`host:port`, or the URL with any `user:password@` shown as `***@`). `markdown`, `csv` and `json` are also copied to the clipboard; csv and json carry plain statuses (`ok`, `refused`) without emoji, and csv prefixes a cell a spreadsheet would read as a formula (a leading `=`, `+`, `-` or `@`) with `'`. `--concurrency` is how many hosts run at once and `--timeout` is the seconds allowed **per host** (must be positive).

**`Host` fields.**

| Field | Meaning |
|-------|---------|
| `name`, `labels` | Key (also selects) and group names; a string is one label |
| `remote_host` | SSH host; omit to run on the machine running zrb |
| `remote_port`, `remote_user` | SSH port (22) and user (empty: current user) |
| `remote_password` | Sent through `sshpass`, which must be installed where zrb runs; hidden from `repr`. Prefer `remote_ssh_key` |
| `remote_ssh_key` | Private key path |
| `cwd`, `shell` | Directory commands start in; the shell a **local** `remote run` command starts under. Remote hosts and `remote check` always use `sh` (on Windows, a POSIX shell such as Git Bash must be installed) |

**`Target` fields.** `name`, `labels`, `host` (resolved **from the checking host**), `port`, `kind` (`tcp` or `http`), and for http `scheme`, `path` or a full `url`.

**Reading `check` results.**

| Cell | Meaning |
|------|---------|
| `✅ ok` | TCP port accepted a connection |
| `✅ 200`, `✅ 404` | HTTP got a response; any status code counts as connected |
| `❌ refused` | The host answered and nothing listens on that port |
| `❌ timeout` | No answer within 5 seconds, usually a firewall |
| `❌ dns` | The name did not resolve from the checking host |
| `❌ fail` | Any other failure, such as no route to the host |
| `➖ n/a` | The host has no `bash`/`nc` (TCP) or `curl` (HTTP); no Python is needed |
| `❌ error` | The host never reported: SSH failed, the host timed out, or the command failed |

One SSH session per host probes every selected target. See [ADR-0089](../adr/adr-0089.md).

### ⚙️ Config (`config`)

Inspect runtime configuration.

| Command | Description |
|---------|-------------|
| `zrb config explain` | Render all `EnvField`-backed config knobs as a definition list — one knob per block with its env var, current value, and description. A definition list rather than a table, because knob names run to 52 characters. Accepts optional `--keyword` to filter. |

### 🌱 Git (`git`)

Standard git operations wrapped as Zrb tasks.

| Command | Description |
|---------|-------------|
| `zrb git diff` | List files created/removed/updated between two branches, tags, or commits (`--source`, `--current`) |
| `zrb git commit` | Stage all changes and create a commit |
| `zrb git pull` | Pull from remote |
| `zrb git push` | Push to remote |

### 🌿 Git Branch (`git branch`)

| Command | Description |
|---------|-------------|
| `zrb git branch prune` | Delete local branches already merged into `HEAD` (skips the current branch and any listed in `--preserved-branch`) |

### 📝 Git Changelog (`git changelog`)

| Command | Description |
|---------|-------------|
| `zrb git changelog generate` | LLM-driven changelog generation, one file per matching git tag |

### 🌳 Git Subtree (`git subtree`)

Manage git subtrees.

| Command | Description |
|---------|-------------|
| `zrb git subtree add` | Add a git subtree |
| `zrb git subtree pull` | Pull from subtree |
| `zrb git subtree push` | Push to subtree |

### 🌐 HTTP (`http`)

Network utilities.

| Command | Description |
|---------|-------------|
| `zrb http request` | Send HTTP request; returns the response body (pipe-friendly). Supports `--body-format` (`json`/`form`/`raw`), `--params`, and `--timeout` |
| `zrb http curl` | Generate curl command from request setup |

### 🔐 JWT (`util jwt`)

JSON Web Token operations.

| Command | Description |
|---------|-------------|
| `zrb util jwt encode` | Create a JWT |
| `zrb util jwt decode` | Decode and inspect a JWT's claims (no signature check by default; pass `--verify` with a secret to verify) |
| `zrb util jwt validate` | Validate JWT signature |

### 🤖 LLM (`llm`)

AI assistant integration.

| Command | Description |
|---------|-------------|
| `zrb llm chat` (also available directly as `zrb chat`) | Start an interactive chat session with the configured LLM assistant |
| `zrb llm please` (also available directly as `zrb please`) | Translate a natural-language request into a single shell command and copy it to the clipboard |
| `zrb llm system-prompt` | Print the composed system prompt the assistant would receive to raw stdout (optional `--model`) |

### 🧠 Memory (`memory`)

Persistent memory utilities.

| Command | Description |
|---------|-------------|
| `zrb memory migrate` | Read a legacy notes directory (`CFG.LLM_NOTES_DIR`) into the memory store without modifying the notes (`--dry_run=true` to preview counts) |

### 🔑 MD5 (`util md5`)

Hashing utilities. `hash`/`sum` below cover the same ground for MD5 (plus five other algorithms); this group is kept for `validate`, which `hash` has no equivalent for. See the [`hash`](#-hash-util-hash) group.

| Command | Description |
|---------|-------------|
| `zrb util md5 hash` | Hash a string with MD5 |
| `zrb util md5 sum` | Calculate file checksum |
| `zrb util md5 validate` | Validate MD5 hash |

### 🧩 Hash (`util hash`)

Hash text or files and compute HMACs with any `hashlib` algorithm (`sha256` default; also `sha1`, `sha224`, `sha384`, `sha512`, `md5`). Select with `--algorithm`.

| Command | Description |
|---------|-------------|
| `zrb util hash hash` | Hash a string |
| `zrb util hash sum` | Hash a file (streamed) |
| `zrb util hash hmac` | Compute an HMAC of text with a secret key |

### 🕒 Time (`util time`)

Convert between Unix epoch timestamps and ISO 8601. `--timezone` accepts `utc` (default) or `local`.

| Command | Description |
|---------|-------------|
| `zrb util time now` | Show the current time as epoch and ISO 8601 |
| `zrb util time to-iso` | Convert a Unix epoch to ISO 8601 |
| `zrb util time to-epoch` | Convert an ISO 8601 datetime to a Unix epoch (naive input treated as UTC) |

### 🔗 URL (`util url`)

| Command | Description |
|---------|-------------|
| `zrb util url encode` | Percent-encode text for safe use in a URL |
| `zrb util url decode` | Decode percent-encoded URL text |
| `zrb util url parse` | Parse a URL into its components (as JSON) |

### 📦 JSON (`util json`)

| Command | Description |
|---------|-------------|
| `zrb util json format` | Pretty-print (indent) JSON |
| `zrb util json minify` | Minify JSON |
| `zrb util json validate` | Validate JSON |
| `zrb util json get` | Extract a value by dotted path (e.g. `user.roles[0]`) |
| `zrb util json to-yaml` | Convert JSON to YAML |
| `zrb util json from-yaml` | Convert YAML to JSON |

### 🔤 Case (`util case`)

| Command | Description |
|---------|-------------|
| `zrb util case convert` | Convert between snake/camel/pascal/kebab/constant/title case (`--style`) |
| `zrb util case slugify` | Turn text into a URL-friendly slug |

### 📅 Cron (`util cron`)

| Command | Description |
|---------|-------------|
| `zrb util cron parse` | Validate a cron expression and list its next run times (`--count`) |

### 🔣 Hex (`util hex`)

| Command | Description |
|---------|-------------|
| `zrb util hex encode` | Encode text to hexadecimal |
| `zrb util hex decode` | Decode hexadecimal to text (tolerates spaces and a `0x` prefix) |
| `zrb util hex dump` | Produce a hexdump (offset + hex + ASCII) of text |

### 🔢 Number (`util number`)

| Command | Description |
|---------|-------------|
| `zrb util number convert` | Convert a number between bases 2, 8, 10, and 16 |

### 🐍 Python (`python`)

| Command | Description |
|---------|-------------|
| `zrb python format` | Format code in the current directory using `isort` and `black` (internal task name: `format-code`). Requires the `python` extra: `pip install "zrb[python]"` |

### 🎲 Random (`util random`)

| Command | Description |
|---------|-------------|
| `zrb util random throw` | Simulate dice throws |
| `zrb util random shuffle` | Randomize list orders |
| `zrb util random password` | Generate a cryptographically secure password |
| `zrb util random token` | Generate a secure URL-safe token |
| `zrb util random string` | Generate a secure random alphanumeric string |

### 🔎 SearXNG (`searxng`)

Self-hosted meta search engine integration.

| Command | Description |
|---------|-------------|
| `zrb searxng start` | Start a local SearXNG instance on `--port` (default: `ZRB_SEARXNG_PORT`) |

### 🔧 Setup (`setup`)

Bootstrap developer tools on a fresh machine.

| Command | Description |
|---------|-------------|
| `zrb setup ubuntu` | Install common Ubuntu developer packages |
| `zrb setup asdf` | Install and configure `asdf` version manager |
| `zrb setup latex ubuntu` | Install LaTeX on Ubuntu (nested under a `latex` subgroup) |
| `zrb setup tmux` | Install and configure `tmux` |
| `zrb setup zsh` | Install and configure `zsh` with Oh My Zsh and zinit |

### 💬 Shell (`shell`)

All of these are nested under a `shell autocomplete` subgroup.

| Command | Description |
|---------|-------------|
| `zrb shell autocomplete bash` | Generate bash completion script |
| `zrb shell autocomplete zsh` | Generate zsh completion script |
| `zrb shell autocomplete fish` | Generate fish completion script |
| `zrb shell autocomplete powershell` | Generate PowerShell completion script |
| `zrb shell autocomplete subcmd` | List subcommands for shell completion |

### ✅ Todo (`todo`)

Todo.txt-compatible task management.

| Command | Description |
|---------|-------------|
| `zrb todo add` | Add a new todo item |
| `zrb todo list` | List todo items |
| `zrb todo show` | Search and display a todo item by keyword |
| `zrb todo complete` | Mark a todo item as done |
| `zrb todo archive` | Move completed items to archive |
| `zrb todo log` | Log work time against a todo item |
| `zrb todo edit` | Edit the raw todo.txt content |

### 🆔 UUID (`util uuid`)

Identifier generation and validation. The top-level `uuid generate` produces a UUID v4 and `uuid validate` accepts a UUID of any version; each version also has its own nested subgroup.

| Command | Description |
|---------|-------------|
| `zrb util uuid generate` | Generate a UUID v4 (random) |
| `zrb util uuid validate` | Check that a string is a well-formed UUID (any version) |
| `zrb util uuid v1 generate` / `zrb util uuid v1 validate` | UUID v1 (time-based) generate/validate |
| `zrb util uuid v3 generate` / `zrb util uuid v3 validate` | UUID v3 (namespace + MD5) generate/validate |
| `zrb util uuid v4 generate` / `zrb util uuid v4 validate` | UUID v4 (random) generate/validate |
| `zrb util uuid v5 generate` / `zrb util uuid v5 validate` | UUID v5 (namespace + SHA-1) generate/validate |

### 🆔 ULID (`util ulid`)

Universally Unique Lexicographically Sortable Identifier generation and validation.

| Command | Description |
|---------|-------------|
| `zrb util ulid generate` | Create a ULID |
| `zrb util ulid validate` | Check ULID validity |

---

## How to Use Built-in Tasks

To use a built-in task, import it from `zrb.builtin` and add it to your CLI or a specific group.

> **Note:** since these tasks are already auto-registered by default (see the [Available Modules](#available-modules) commands above), you'd normally only do this to set `ZRB_BUILTIN_TASKS_ENABLED=off` (which drops every built-in group; the root-level `chat` and `please` stay) and cherry-pick specific tasks, or to re-group them under your own custom group/alias. Adding a task directly with `add_task(task)` and no explicit `alias=` uses the task's internal name (e.g. `git-commit`), which is a different, additional command path from the one it already has in its default group (e.g. `zrb git commit`) — both work simultaneously once you've added it this way.

```python
from zrb import cli, Group
from zrb.builtin import (
    encode_base64,
    decode_base64,
    git_commit,
)

# Add directly to root
cli.add_task(git_commit)

# Or group utilities together
crypto_group = cli.add_group(Group(name="crypto"))
crypto_group.add_task(encode_base64)
crypto_group.add_task(decode_base64)
```

Now you can run:

```bash
zrb git-commit --message "Fixing bug"
zrb crypto encode-base64 --text "Hello World"
```

---

## Quick Reference

```python
from zrb.builtin import encode_base64, git_commit, http_request

# Import what you need
# Then add to CLI: cli.add_task(task_name)
```

| Module | Import Example |
|--------|---------------|
| base64 | `from zrb.builtin import encode_base64` |
| remote | `from zrb.builtin import remote_run, remote_check` |
| case | `from zrb.builtin import convert_case` |
| config | `from zrb.builtin import explain_config` |
| cron | `from zrb.builtin import parse_cron` |
| git | `from zrb.builtin import git_commit` |
| hash | `from zrb.builtin import hash_text` |
| hex | `from zrb.builtin import encode_hex` |
| http | `from zrb.builtin import http_request` |
| json | `from zrb.builtin import format_json` |
| jwt | `from zrb.builtin import encode_jwt` |
| llm | `from zrb.builtin import llm_chat, system_prompt` |
| md5 | `from zrb.builtin import hash_md5` |
| memory | `from zrb.builtin import migrate_notes` |
| number | `from zrb.builtin import convert_base` |
| python | `from zrb.builtin import format_python_code` |
| random | `from zrb.builtin import throw_dice` |
| searxng | `from zrb.builtin import start_searxng` |
| setup | `from zrb.builtin import setup_ubuntu` |
| shell | `from zrb.builtin import make_bash_autocomplete` |
| time | `from zrb.builtin import epoch_to_iso` |
| todo | `from zrb.builtin import add_todo` |
| ulid | `from zrb.builtin import generate_ulid` |
| url | `from zrb.builtin import encode_url` |
| uuid | `from zrb.builtin import generate_uuid_v4` |

---

🔖 [Documentation Home](../README.md) > [Task Types](./) > Built-in Helpers
