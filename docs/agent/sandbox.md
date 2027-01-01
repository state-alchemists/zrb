🔖 [Documentation Home](../README.md) > [Agent](README.md) > Sandbox

# Sandbox

Contain what an LLM tool call can touch on disk. The [permission policy](permissions.md) controls **intent** (which calls the user agrees to); the sandbox controls **blast radius** (what an approved, or auto-approved, call can actually reach). Both are needed: a prompt-injected `npm install` the user rubber-stamps looks legitimate, but under the sandbox it still cannot overwrite `~/.zshrc` or read `~/.ssh`.

The sandbox is **on by default**, and one switch covers both layers. With `ZRB_LLM_SANDBOX_ENABLED` unset:

- `Write`, `Edit`, `RM`, `MV` and unvetted MCP tools can only touch the writable roots.
- The deny-read list applies on every platform.
- Spawned commands are wrapped in the platform's own OS sandbox (`sandbox-exec` on macOS, `bwrap` on Linux).
- Where no mechanism exists (Windows, or Linux without `bwrap`), `ZRB_LLM_SANDBOX_FALLBACK` decides; see [Platforms and fallback](#platforms-and-fallback).

## Table of Contents

- [The two layers](#the-two-layers)
- [Platforms and fallback](#platforms-and-fallback)
- [Configuration](#configuration)
- [Use it from Python and from a session](#use-it-from-python-and-from-a-session)
- [What the model is told](#what-the-model-is-told)
- [Skip the sandbox for one command](#skip-the-sandbox-for-one-command)
- [What the sandbox does not do](#what-the-sandbox-does-not-do)
- [Related](#related)

## The two layers

One `SandboxPolicy` (in `src/zrb/llm/capabilities/sandbox/`) drives two enforcement layers. The sandbox isolates the **filesystem only**: the network stays open, so `git pull` and `pip install` keep working.

### Layer 1: the Python filesystem gate (all platforms)

`sandbox_gate` (in `src/zrb/llm/engine/agent/gates.py`) runs right after the permission gate for every tool call. It resolves real paths for every argument in the shared `PATH_ARG_KEYS` list, plus the `pattern` a glob-shaped tool joins onto one (an absolute pattern replaces that path outright).

- The list holds the snake_case and camelCase spellings of `path`, `file`/`fileName`, `dir`/`directoryPath`, `root`/`rootPath`, `source`/`sourcePath`, `dst`/`destinationPath`, `target`/`targetPath` and `worktree_path`/`worktreePath`.
- The permission layer matches `arg_pattern` against the same list, so the two cannot drift, and an MCP server or plugin tool written with `filePath` is covered too.

What it blocks:

- **Writes outside the writable roots**, for `EDIT` and `UNKNOWN`-capability tools (`Write`, `Edit`, `RM`, `MV`, unvetted MCP tools). That includes `worktree_path` for `EnterWorktree` resume and `ExitWorktree` removal. `EnterWorktree` also judges, before it creates anything, the repository root git resolves from its `cwd`; a resume writes nothing, so `cwd` is not judged when `worktree_path` is given.
- **Reads inside the deny-read list** (credential directories such as `~/.ssh`, `~/.aws`, `~/.kube`), for every tool except `EXECUTE` ones. `Shell` is contained by the OS layer below, not by argument inspection.

How the read gate stays tight:

- **Parent and recursive-reader defense.** A read argument (including the implicit `"."` target when `LS`, `Glob` or `Grep` omits `path`) is blocked when it is inside a deny-read root **or contains one**. This stops `Grep`/`search_files` and `AnalyzeCode` from opening denied files before Python filters run. `LS`, `Glob`, `Grep` (which also passes anchored exclusions to `rg`) and `AnalyzeCode` all enforce `is_read_allowed` per entry, so symlinks into deny-read roots are skipped.
- **Approval-time and glob checks.** The `Read` and `Edit` validation policies and the `Edit`/`Write` diff formatters skip sandbox-protected paths, so neither errors nor diffs leak denied files. `Glob` refuses absolute patterns or joins that land outside `path`.
- **Case-insensitive volumes.** Comparisons fold case and confirm by device and inode, which blocks `~/.SSH/KNOWN_HOSTS` on macOS while leaving a distinct `~/.SSH` readable on case-sensitive filesystems.
- **Recovery.** A blocked call returns a `ToolReturn` with `metadata={"blocked": True}` and a `[SYSTEM SUGGESTION]`, so the model can adapt.

### Layer 2: the OS subprocess wrapper (macOS, Linux)

Every subprocess a tool spawns is wrapped through `create_sandboxed_argv`, which takes any discrete `argv` and prepends only the sandbox-dispatch prefix. It is immune to `cd`, symlink tricks and check-then-use races. The `Shell` tool passes its `[shell, shell_flag, command]` (foreground or `background=True`); the worktree tools pass their discrete `git` argv directly.

- **macOS**: `sandbox-exec -p <generated SBPL profile>` (Seatbelt). It is deprecated but functional, and Chrome, Bazel and Codex still ship on it. The profile denies both reads and writes of the deny-read roots, so a credential directory inside a writable root (`~` writable, `.env` in the working directory) cannot be written either, matching `check_write` and the Linux masks.
- **Linux**: `bwrap` (bubblewrap) with a read-only root bind, read-write binds for the writable roots, `tmpfs` and `/dev/null` masks over the deny-read paths, and a private PID namespace (`--unshare-pid`). The mounted `/proc` lists only the sandbox's own processes, and `/proc/<pid>/root` cannot cross into another process's mount namespace. The network stays open, and the host-side process-group kill, timeout and PID tracking keep working (the PIDs the shell reports are namespace-local).

**Background commands on Linux.** The private PID namespace changes what the shell tool can *see*, not what it can keep alive.

- `Shell(background=True)` works. The sandboxed process is a POSIX `sh` holder that runs the command, then polls `/proc` until every non-zombie descendant in the namespace has exited, preserving the command's own exit code. A dev server or backgrounded child outlives the shell that launched it.
- A command that outruns its `timeout` is adopted into a handle the same way: the handle is the host process the parent spawned, and the namespace dies with it.
- A background PID cannot be shown: a PID inside the namespace is not a host PID, so `Shell` reports `Background PIDs: (none)`.
- A command backgrounded in a *foreground* call still dies when that call's shell returns.

## Platforms and fallback

| Platform | File tools (in-process) | Shell commands |
| --- | --- | --- |
| macOS | Python filesystem gate | Seatbelt (`sandbox-exec`); fallback below if unusable (for example a nested sandbox) |
| Linux | Python filesystem gate | bubblewrap (`bwrap`); fallback below if missing or unusable |
| Windows | Python filesystem gate | **No OS mechanism**; fallback below |

When no working OS mechanism is available (Windows, Linux without usable `bwrap`, or macOS inside a nested sandbox), the policy's `fallback` mode applies, never a silent passthrough. Those are the only cases where the *Shell commands* column is inactive; the file gate still runs there, and the model is told which half is held.

- **`warn`** (default): the command runs unsandboxed, and a visible `[WARNING] sandbox unavailable (...)` line is prepended to the tool output once per session (conversation or sub-agent). A new session hears it again without re-warning concurrent sessions. The process keeps a bounded LRU of recent sessions so memory stays capped.
- **`deny`**: the spawning tool (shell, worktree) refuses with an explanatory error. Deployments that want hard guarantees on Windows set this and rely on the file tools plus approval prompts.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `ZRB_LLM_SANDBOX_ENABLED` | `true` | The one switch. On by default; `false` contains nothing |
| `ZRB_LLM_SANDBOX_WRITABLE_PATHS` | (empty) | Colon-separated (semicolon on Windows) writable roots. Empty means automatic; see [Writable roots](#writable-roots) |
| `ZRB_LLM_SANDBOX_DENY_READ_PATHS` | built-in list | Colon-separated (semicolon on Windows) never-read paths. Setting it replaces the default credential-store list |
| `ZRB_LLM_SANDBOX_FALLBACK` | `warn` | `warn` or `deny` when no OS mechanism exists. Anything else is rejected at startup with the variable's name, rather than falling through to either branch |
| `ZRB_LLM_SANDBOX_ALLOW_ESCAPE_ENABLED` | `true` | Whether `dangerously_skip_sandbox` is honored at all. Set `false` for non-interactive (CI) deployments |

### Writable roots

With `ZRB_LLM_SANDBOX_WRITABLE_PATHS` empty, the roots are automatic:

- the directory zrb was started in,
- the system temp dir,
- `LLM_WORKTREE_DIR` and `LLM_NOTES_DIR`,
- the package caches under the home directory: `~/.cache`, `~/.npm`, `~/.cargo/registry`, `~/.cargo/git`, `~/.gradle/caches`, `~/.m2/repository`, `~/go/pkg/mod`, plus `~/Library/Caches` on macOS.

Rules that shape the list:

- **Missing cache directories** are created only right before launching a sandboxed subprocess, never during read-only prompt rendering or hook setup.
- **Caches only.** Nothing there is on `PATH` or holds application state, since an automatic writable root is somewhere a file can be planted to run later. `~/.local`, `~/.cargo` and `~/.rustup` hold `bin` directories, so they stay out; name them in the setting if a toolchain needs them.
- **An explicit list is exact.** Add the worktree root to use worktrees, and the caches you need.
- **A link cannot hand over the filesystem.** An automatic cache root that resolves elsewhere (`~/.cache` symlinked to `/`, say) is skipped rather than granted.
- **A tool's `cwd` argument never adds a root.** The worktree tools' git calls write under the repository's `.git`, so start zrb at the repository root or list the root in the setting.
- **The system temp directory is always writable**, even with an explicit list. The shell tool's PID-tracking wrapper writes a temp file from inside the sandbox, and temp dirs are world-writable by design anyway.

### The default deny-read list

`~/.ssh`, `~/.aws`, `~/.azure`, `~/.config/gcloud`, `~/.kube`, `~/.gnupg`, `~/.netrc`, `~/.npmrc`, `~/.pypirc`, `~/.git-credentials`, `~/.docker/config.json`, `~/.config/gh`, `~/Library/Keychains` and `~/AppData/Roaming/gcloud`. Entries absent on a machine are skipped at resolve time, so the list is cross-platform-safe.

## Use it from Python and from a session

- **Per task.** `LLMTask(..., sandbox=...)` and `LLMChatTask(..., sandbox=...)` accept `True` or `False` (a config-derived policy with `enabled` forced) or a `SandboxPolicy` instance. `sandbox` is also a read/write property on both.
- **Sub-agents** inherit the parent run's policy through the `current_sandbox_policy` ContextVar, exactly like the permission policy.
- **A read allow-list.** `SandboxPolicy.read_paths` is the read **allow**-list. Empty means no allow-list: a read may go anywhere the deny list does not refuse. A non-empty list confines reads to those roots, and a deny root still refuses first, so the allow-list narrows a read and never lifts the floor. Unlike a deny root, a listed root that is not on disk yet is kept, because dropping it would widen the boundary. It is set in code rather than by configuration: the deployment's deny list is a floor, and a caller whose whole reason to read is one directory says so where it builds its agent, with `AgentHookConfig.read_paths` ([Hooks → Agent hooks](hooks.md#agent-hooks)).
- **In a conversation**, `/sandbox` (`ZRB_LLM_UI_COMMAND_SANDBOX`) flips containment for that session, and `/sandbox on` or `/sandbox off` names the state. The choice belongs to the session and to nothing else: the next tool call obeys it (including one inside a turn already running), it leaves the settings above as the deployment set them, and a second chat session in the same process keeps its own. The info bar's `Sandbox:` is the one place the chat shows what a tool call would actually get — a task that passes `sandbox=True` over a deployment that has it off reads as `Sandbox: On` too — and the status bar says nothing about it, since the same answer twice on one screen is the second copy saying nothing.

## What the model is told

Every turn states what the sandbox holds, in the `<live-context>` block above the user's message, and never in the system prompt. The status is a probe result rather than a setting: in the prompt it would either go stale as the machine changes under a running conversation, or force a rewrite that drops the cached prompt prefix. There is no silent state. A per-turn block that says nothing reads as no information rather than as safety, so the fully contained case is stated too.

| State | When | What the model is told |
| --- | --- | --- |
| contained | A trusted probe, or an earlier launch, proved the mechanism works here | Files contained to the writable roots, and shell commands run inside the same boundary |
| unverified | A mechanism is present and nothing has tried it yet | Files contained, shell commands unproven; treat a shell as reaching the machine directly until a launch verifies the wrap |
| uncontained | No mechanism, or a probe said it cannot start one | Files contained, shell commands not (or, under `fallback="deny"`, that a shell command is refused rather than run directly) |
| off | The sandbox is disabled for this task or session | Nothing is contained; file writes and shell commands reach the machine directly |

### How the probe stays safe

On every turn, `execute_llm_task_turn` runs `probe_shell_sandbox` off the event loop before the live context is rendered. Turn 1 therefore already knows `contained` from `uncontained`.

- Binaries in trusted system directories (`/usr/bin`, `/bin`, `/usr/sbin`, `/sbin`, `/usr/local/bin`, `/opt/homebrew/bin`) are probed once per process through `is_bwrap_usable` (Linux) or `is_seatbelt_usable` (macOS).
- The directory is not enough on its own: the file must also be owned by root and unwritable by group and others, so a binary planted in a user-owned prefix such as `/opt/homebrew/bin` is never executed.
- Every directory from `/` down to both the `$PATH` entry and the real file must pass the same rule. A directory anyone but root can write lets the file be swapped between the check and the run, so a user-owned Homebrew prefix is never probed even when the file in it is root's.
- Binaries resolved from cwd, home, temp or arbitrary `$PATH` entries are never executed during prompt setup. They stay `unverified` until an approved tool launch runs them, and a launch that runs one turns the next turn's line from `unverified` to `contained`.

## Skip the sandbox for one command

`Shell` (foreground or `background=True`) accepts `dangerously_skip_sandbox: bool = False`. A truthy value:

- is **never auto-approved**: `bash_safe_command_policy` and `auto_approve` always route it to the human prompt, no matter how read-only the command looks;
- is blocked outright when `ZRB_LLM_SANDBOX_ALLOW_ESCAPE_ENABLED=false`;
- prepends `[NOTE] executed outside the sandbox` to the tool output.

## What the sandbox does not do

The sandbox contains LLM-initiated filesystem damage: prompt injection, model mistakes and over-broad approved commands. It is **not** a complete security boundary. Known limits, by design:

- **No network isolation.** Data exfiltration over the network is not prevented.
- **Python-layer TOCTOU.** The filesystem gate resolves real paths at check time, so a race between the check and `open()` is theoretically possible for in-process tools. The OS shell layer has no such race (the kernel enforces it per syscall).
- **Windows shell gap.** No OS-level shell isolation exists; see [Platforms and fallback](#platforms-and-fallback).
- **Setuid binaries on macOS.** A Seatbelt-sandboxed process cannot exec set[ug]id binaries regardless of profile. `/bin/ps` (setuid root) and `sudo` fail with `Operation not permitted`; `pgrep` and `pkill` keep working.
- **zrb-internal writes** (session logs, memory, snapshots) bypass the gate. Only LLM-initiated tool calls are constrained.

## Related

- [Permissions](permissions.md): the intent gate that runs before the sandbox gate
- [Approval](approval.md): the prompt a `dangerously_skip_sandbox` call always reaches
- [Hooks](hooks.md): agent hooks take `read_paths`, which switches the sandbox on for that hook
- [MCP](mcp.md): unvetted MCP tools are confined to the writable roots
- [Tools](tools.md): the `Shell` tool and the worktree tools the sandbox wraps
- [LLM Tools & Extensions](../configuration/llm-tools.md): where the sandbox settings are summarized with the other tool knobs
- [The chat](chat.md): using `zrb llm chat`: commands, modes and sessions
- [Choosing a harness](harness-comparison.md): when zrb fits, compared with other agent harnesses
- [LLMTask reference](llm-task-reference.md): every `LLMTask` parameter and method
- [LLMChatTask reference](llmchat-task-reference.md): every `LLMChatTask` parameter and builder method

---

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Sandbox
