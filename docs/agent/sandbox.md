🔖 [Documentation Home](../README.md) > [Agent](README.md) > Sandbox

# Sandbox: Filesystem Containment for LLM Tool Calls

The [permission policy](permissions.md) controls **intent** — which tool calls the user agrees to. The sandbox controls **blast radius** — what an approved (or auto-approved) call can actually touch on disk. Both are needed: a prompt-injected `npm install` the user rubber-stamps looks legitimate, but under the sandbox it still cannot overwrite `~/.zshrc` or read `~/.ssh`.

The sandbox is **on by default**, and one switch covers both layers: with `ZRB_LLM_SANDBOX_ENABLED` unset, `Write`, `Edit`, `RM`, `MV` and unvetted MCP tools can only touch the writable roots, the deny-read list applies on every platform, and spawned commands are wrapped in the platform's own OS sandbox (`sandbox-exec` on macOS, `bwrap` on Linux). Where no mechanism exists — Windows, or Linux without `bwrap` — `ZRB_LLM_SANDBOX_FALLBACK` decides; see the platform matrix.

## The Two Layers

One `SandboxPolicy` (`zrb/llm/capabilities/sandbox/`) drives two enforcement layers:

1. **Python-level filesystem gate** (all platforms). `sandbox_gate` (`agent/gates.py`) runs right after the permission gate for every tool call. It realpaths every argument in the shared `PATH_ARG_KEYS` list — the snake_case and camelCase spellings of `path`, `file`/`fileName`, `dir`/`directoryPath`, `root`/`rootPath`, `source`/`sourcePath`, `dst`/`destinationPath`, `target`/`targetPath`, `worktree_path`/`worktreePath`; the permission layer matches `arg_pattern` against the same list, so the two cannot drift, and an MCP server or plugin tool written with `filePath` is covered too — plus the `pattern` a glob-shaped tool joins onto one, since an absolute pattern replaces that path outright — and blocks:
   - **writes** outside the writable roots for `EDIT` and `UNKNOWN`-capability tools (`Write`, `Edit`, `RM`, `MV`, unvetted MCP tools) — including `worktree_path` for `EnterWorktree` resume / `ExitWorktree` removal. `EnterWorktree` additionally judges, before it creates anything, the repository root git resolves from its `cwd`; a resume writes nothing, so `cwd` is not judged when `worktree_path` is given,
   - **reads** inside the deny-read list (credential directories such as `~/.ssh`, `~/.aws`, `~/.kube`) for every tool except `EXECUTE` ones (`Shell` is contained by the OS layer below, not by argument inspection):
     - **Parent and recursive-reader defense:** A read argument (including the implicit `"."` target when `LS`, `Glob`, or `Grep` omits `path`) is blocked when it is inside a deny-read root **or contains one** (preventing `Grep`/`search_files` and `AnalyzeCode` from opening denied files before Python filters run), and `LS`, `Glob`, `Grep` (which also passes anchored exclusions to `rg`), and `AnalyzeCode` all enforce `is_read_allowed` per entry so symlinks into deny-read roots are skipped.
     - **Approval-time & glob checks:** `Read`/`Edit` validation policies and `Edit`/`Write` diff formatters skip sandbox-protected paths so neither errors nor diffs leak denied files. `Glob` refuses absolute patterns or joins landing outside `path`.
     - **Case-insensitive volumes & recovery:** Comparisons fold case and confirm by device/inode (blocking `~/.SSH/KNOWN_HOSTS` on macOS while leaving a distinct `~/.SSH` readable on case-sensitive filesystems). A blocked call returns a `ToolReturn` with `metadata={"blocked": True}` and a `[SYSTEM SUGGESTION]` so the model can adapt.
2. **OS-level subprocess wrapper** (macOS, Linux). Every subprocess a tool spawns is wrapped through `create_sandboxed_argv`, which takes any discrete `argv` and prepends only the sandbox-dispatch prefix — immune to `cd`, symlink tricks, and check-then-use races. The `Shell` tool passes its `[shell, shell_flag, command]` (foreground or `background=True`); the worktree tools pass their discrete `git` argv directly:
   - **macOS** — `sandbox-exec -p <generated SBPL profile>` (Seatbelt). Deprecated-but-functional; Chrome, Bazel, and Codex still ship on it. The profile denies both reads and writes of the deny-read roots, so a credential directory inside a writable root (`~` writable, `.env` in the working directory) cannot be written either, matching `check_write` and the Linux masks.
   - **Linux** — `bwrap` (bubblewrap): read-only root bind, read-write binds for the writable roots, `tmpfs`/`/dev/null` masks over the deny-read paths, and a private PID namespace (`--unshare-pid`) so the mounted `/proc` lists only the sandbox's own processes and `/proc/<pid>/root` cannot cross into another process's mount namespace. Network stays open, and the host-side process-group kill, timeout and PID tracking keep working (the PIDs the shell reports are namespace-local).

The sandbox isolates the **filesystem only** — network stays open (commands like `git pull` and `pip install` keep working).

On Linux, the private PID namespace changes what the shell tool can *see*, not what it can keep alive. `Shell(background=True)` works: the sandboxed process is a POSIX `sh` holder that runs the command and then polls `/proc` until every non-zombie descendant in the namespace has exited, preserving the command's own exit code — a dev server or backgrounded child outlives the shell that launched it. A command that outruns its `timeout` is adopted into a handle the same way: the handle is the host process the parent spawned, and the namespace dies with it. What cannot be shown is a background PID: a PID inside the namespace is not a host PID, so `Shell` reports `Background PIDs: (none)`. A command backgrounded in a *foreground* call still dies when that call's shell returns.

## Platform Matrix

| Platform | File tools (in-process) | Shell commands |
|---|---|---|
| macOS | Python FS gate | Seatbelt (`sandbox-exec`), fallback below if unusable (e.g. nested sandbox) |
| Linux | Python FS gate | bubblewrap (`bwrap`), fallback below if missing or unusable |
| Windows | Python FS gate | **No OS mechanism** — fallback below |

When no working OS mechanism is available (Windows, Linux without usable `bwrap`, or macOS inside a nested sandbox), the policy's `fallback` mode applies — never a silent passthrough. Those are the only cases where the *Shell commands* column is inactive: the file gate still runs there, and the model is told which half is held.

- `warn` (default): the command runs unsandboxed, and a visible `[WARNING] sandbox unavailable (...)` line is prepended to the tool output once per session (conversation or sub-agent), so a new session hears it again without re-warning concurrent sessions. The process keeps a bounded LRU of recent sessions so memory stays capped.
- `deny`: the spawning tool (shell, worktree) refuses with an explanatory error. Deployments that want hard guarantees on Windows set this and rely on the file tools plus approval prompts.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `ZRB_LLM_SANDBOX_ENABLED` | `true` | The one switch. On by default, which contains the file tools and wraps spawned commands wherever a mechanism exists; `false` restores the old behaviour, where nothing was contained. |
| `ZRB_LLM_SANDBOX_WRITABLE_PATHS` | (empty) | Colon-separated (semicolon on Windows) writable roots. Empty = automatic: the directory zrb was started in, the system temp dir, `LLM_WORKTREE_DIR`, `LLM_NOTES_DIR`, and the package caches under the home directory (`~/.cache`, `~/.npm`, `~/.cargo/registry`, `~/.cargo/git`, `~/.gradle/caches`, `~/.m2/repository`, `~/go/pkg/mod`, plus `~/Library/Caches` on macOS). Missing cache directories are created only right before launching a sandboxed subprocess (never during read-only prompt rendering or hook setup). Caches only: nothing there is on `PATH` or holds application state, since an automatic writable root is somewhere a file can be planted to run later. `~/.local`, `~/.cargo` and `~/.rustup` hold `bin` directories, so they stay out — name them here if a toolchain needs them. An explicit list is exact — add the worktree root to use worktrees, and the caches you need. An automatic cache root that resolves elsewhere — `~/.cache` symlinked to `/`, say — is skipped rather than granted, so a link cannot hand over the filesystem. A tool's `cwd` argument never adds a root. The worktree tools' git calls write under the repository's `.git`, so start zrb at the repository root or list the root here. |
| `ZRB_LLM_SANDBOX_DENY_READ_PATHS` | built-in list | Colon-separated (semicolon on Windows) never-read paths; setting it replaces the default credential-store list. |
| `ZRB_LLM_SANDBOX_FALLBACK` | `warn` | `warn` / `deny` when no OS mechanism exists. Anything else is rejected at startup with the variable's name, rather than falling through to either branch. |
| `ZRB_LLM_SANDBOX_ALLOW_ESCAPE_ENABLED` | `true` | Whether `dangerously_skip_sandbox` is honored at all. Set `false` for non-interactive (CI) deployments. |

`ZRB_LLM_SANDBOX_OS_SHELL` is retired. It used to choose whether spawned commands were wrapped; the one switch now decides that for them too. A deployment that still sets it is told so at startup and the value is ignored.

The default deny-read list covers `~/.ssh`, `~/.aws`, `~/.azure`, `~/.config/gcloud`, `~/.kube`, `~/.gnupg`, `~/.netrc`, `~/.npmrc`, `~/.pypirc`, `~/.git-credentials`, `~/.docker/config.json`, `~/.config/gh`, `~/Library/Keychains`, and `~/AppData/Roaming/gcloud`. Entries absent on a machine are skipped at resolve time, so the list is cross-platform-safe.

The system temp directory is **always writable**, even with explicit `WRITABLE_PATHS` — the shell tool's PID-tracking wrapper writes a temp file from inside the sandbox, and temp dirs are world-writable by design anyway.

Python API: both `LLMTask(..., sandbox=...)` and `LLMChatTask(..., sandbox=...)` accept `True`/`False` (config-derived policy with `enabled` forced) or a `SandboxPolicy` instance; `sandbox` is also a read/write property on both. Sub-agents inherit the parent run's policy through the `current_sandbox_policy` ContextVar, exactly like the permission policy.

`SandboxPolicy.read_paths` is the read **allow**-list. Empty is the old behaviour: a read may go anywhere the deny list does not refuse. A non-empty list confines reads to those roots, and a deny root still refuses first — the allow-list narrows a read, it never lifts the floor. Unlike a deny root, a listed root that is not on disk yet is kept, because dropping it would widen the boundary. It is set in code rather than by configuration: the deployment's deny list is a floor, and a caller whose whole reason to read is one directory says so where it builds its agent — `AgentHookConfig.read_paths`, which a hook needs because `auto_approve` leaves it no user to ask.

Inside a conversation, `/sandbox` (`ZRB_LLM_UI_COMMAND_SANDBOX`) flips containment for that session, and `/sandbox on` / `/sandbox off` names the state. The choice belongs to the session and to nothing else: it is obeyed by the next tool call, including one inside a turn already running, and it leaves the settings above exactly as the deployment set them — a second chat session in the same process keeps its own. The info bar's `Sandbox:` and the status bar's `🐚 sandboxed` both show it, and both answer with what a tool call would actually get — so a task that passes `sandbox=True` over a deployment that has it off reads as sandboxed too.

## What the Live Context Says

Every turn states what the sandbox holds, in the `<live-context>` block above the
user's message, and never in the system prompt. The status is a probe result rather
than a setting: in the prompt it would either go stale as the machine changes under
a running conversation, or force a rewrite that drops the cached prompt prefix.

There is no silent state. A per-turn block that says nothing reads as no information
rather than as safety, so the fully contained case is stated too.

| State | When | What the model is told |
| --- | --- | --- |
| contained | a trusted probe, or an earlier launch, proved the mechanism works here | files contained to the writable roots, and shell commands run inside the same boundary |
| unverified | a mechanism is present and nothing has tried it yet | files contained, shell commands unproven; treat a shell as reaching the machine directly until a launch verifies the wrap |
| uncontained | no mechanism, or a probe said it cannot start one | files contained, shell commands not — or, under `fallback="deny"`, that a shell command is refused rather than run directly |
| off | the sandbox is disabled for this task or session | nothing is contained; file writes and shell commands reach the machine directly |

On every turn, `execute_llm_task_turn` runs `probe_shell_sandbox` off the event loop before the live context is rendered: binaries in trusted system directories (`/usr/bin`, `/bin`, `/usr/sbin`, `/sbin`, `/usr/local/bin`, `/opt/homebrew/bin`) are probed once per process via `is_bwrap_usable` (Linux) or `is_seatbelt_usable` (macOS) so Turn 1 already knows `contained` vs `uncontained`. The directory is not enough on its own: the file must also be owned by root and unwritable by group and others, so a binary planted in a user-owned prefix such as `/opt/homebrew/bin` is never executed. Every directory from `/` down to both the `$PATH` entry and the real file must pass the same rule: a directory anyone but root can write lets the file be swapped between the check and the run, so a user-owned Homebrew prefix is never probed even when the file in it is root's. Binaries resolved from cwd, home, temp, or arbitrary `$PATH` entries are never executed during prompt setup and stay `unverified` until an approved tool launch runs them; and a launch that runs one of them turns the next turn's line from `unverified` to `contained`.

## Escape Hatch

`Shell` (foreground or `background=True`) accepts `dangerously_skip_sandbox: bool = False`. A truthy value:

- is **never auto-approved** — `bash_safe_command_policy` and `auto_approve` always route it to the human prompt, no matter how read-only the command looks;
- is blocked outright when `ZRB_LLM_SANDBOX_ALLOW_ESCAPE_ENABLED=false`;
- prepends `[NOTE] executed outside the sandbox` to the tool output.

## Threat Model and Non-Goals

The sandbox contains LLM-initiated filesystem damage: prompt injection, model mistakes, and over-broad approved commands. It is **not** a complete security boundary. Known limits, by design:

- **No network isolation** — data exfiltration over the network is not prevented.
- **Python-layer TOCTOU** — the FS gate realpaths at check time; a race between check and `open()` is theoretically possible for in-process tools. The OS shell layer has no such race (kernel-enforced per syscall).
- **Windows shell gap** — no OS-level shell isolation exists; see the platform matrix.
- **Setuid binaries on macOS** — a Seatbelt-sandboxed process cannot exec set[ug]id binaries regardless of profile. Notably `/bin/ps` (setuid root) and `sudo` fail with `Operation not permitted`; `pgrep`/`pkill` keep working.
- **zrb-internal writes** (session logs, memory, snapshots) bypass the gate — only LLM-initiated tool calls are constrained.

🔖 [Documentation Home](../README.md) > [Agent](README.md) > Sandbox
