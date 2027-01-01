🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > Sandbox Enforcement

# Sandbox Enforcement

> **Tier 3 · Peripheral flow** · Code: `src/zrb/llm/capabilities/sandbox/` · Read first: [Tool Call & Approval](tool-call-approval.md)

The sandbox limits which files a tool call can touch, even after the call was approved. Both the file tools and spawned commands are contained by default under one switch (`LLM_SANDBOX_ENABLED`). When it is on, an approved but prompt-injected command still cannot write outside the project or read `~/.ssh`-style secrets. The one idea to take away: approval controls *intent*, the sandbox controls *reach*, and one policy drives two different enforcement layers.

## Table of Contents

- [Design](#design)
  - [The problem](#the-problem)
  - [Principles](#principles)
  - [Invariants](#invariants)
- [Realization](#realization)
  - [The parts](#the-parts)
  - [How it runs](#how-it-runs)
  - [Variations](#variations)
  - [Change it here](#change-it-here)
- [See Also](#see-also)

## Design

### The problem

- **Approval is not containment.** A call the user approved, or one auto-approved by a rule, can touch anything the user can.
- **The file tools cannot be jailed.** They run inside the agent process, which needs the network for the model and wide read access to explore the code.
- **A shell command is an opaque string.** Reading it does not tell you which files it will touch.
- **Every platform is different.** macOS and Linux have different mechanisms. Windows has none zrb can use.
- **Some tools were never audited.** MCP and third-party tools arrive without any statement of what they do.

### Principles

1. **On by default, and limiting reach rather than intent.** With the sandbox off, every tool behaves exactly as if it did not exist. With it on, the file tools are contained and spawned commands are wrapped, with one switch over both; only a machine with no OS mechanism keeps its commands unwrapped, and there `ZRB_LLM_SANDBOX_FALLBACK` says what happens. With it on, it does not ask anyone anything; it only narrows where an already-allowed call can write and what it can read. → [ADR-0159](../../adr/adr-0159.md), [ADR-0162](../../adr/adr-0162.md)
2. **One policy, two layers.** A path check guards the in-process file tools, and an OS wrapper guards every subprocess. Each covers what the other cannot reach, and both read the same policy value, so they cannot drift apart. → [ADR-0159](../../adr/adr-0159.md)
3. **A tool that does not say what it does is checked as a writer.** An untagged tool's capability is unknown, so its path arguments get the write check. An MCP tool works, but it cannot write outside the boundary. → [ADR-0125](../../adr/adr-0125.md)
4. **Never a silent passthrough.** Where no OS mechanism exists, the policy either runs the command with a visible warning or refuses it. The same policy never quietly means less on one machine. → [ADR-0162](../../adr/adr-0162.md)
5. **A denial is a message the model can act on.** A blocked call returns text that says what was refused and carries a `[SYSTEM SUGGESTION]`, so the model can pick another path. It cannot widen the boundary itself. → [ADR-0126](../../adr/adr-0126.md)

### Invariants

| Must stay true | If it breaks | Pinned by |
| --- | --- | --- |
| The file tools and spawned commands are contained unless the deployment turns the one switch off | An upgrade silently stops containing every user's tool calls | `test/llm/capabilities/sandbox/test_policy.py::test_default_policy_is_one_switch_over_both_layers` |
| An untagged tool's path arguments are write-checked | An MCP tool writes outside the writable roots | `test/llm/capabilities/sandbox/test_gate.py::test_gate_write_checks_untagged_tools` |
| A write is judged by its real path, compared as a path rather than a string prefix | `/project-other` passes as `/project`, or a symlink walks out of the root | `test/llm/capabilities/sandbox/test_fs_policy.py::test_is_write_within_rejects_sibling_prefix`, `test/llm/capabilities/sandbox/test_fs_policy.py::test_symlink_escape_is_blocked` |
| Casing cannot defeat the deny-read comparison | On a case-insensitive volume `~/.SSH/KNOWN_HOSTS` reads the same file as `~/.ssh/known_hosts` and must be refused | `test/llm/capabilities/sandbox/test_fs_policy.py::test_a_case_variant_of_a_deny_root_is_refused`, `test/llm/capabilities/sandbox/test_fs_policy.py::test_a_case_variant_of_a_deny_root_is_not_writable` |
| A credential directory stays protected even inside a writable root | A secret can be overwritten or planted, like `authorized_keys` | `test/llm/capabilities/sandbox/test_fs_policy.py::test_write_into_deny_read_root_blocked_even_if_writable`, `test/llm/capabilities/sandbox/test_bwrap.py::test_masks_come_after_writable_binds` |
| A missing OS mechanism is never silent | A shell command runs uncontained and nobody knows | `test/llm/capabilities/sandbox/test_os_sandbox.py::test_windows_warn_mode_is_not_silent` |
| An escape request is blocked when escape is disabled | The one setting that removes the escape hatch does nothing | `test/llm/capabilities/sandbox/test_gate.py::test_gate_blocks_escape_when_disallowed` |
| A tool argument never moves the writable boundary | The model widens its own sandbox by choosing where to run | `test/llm/capabilities/tool/shell/test_shell_sandbox.py::test_run_shell_command_cwd_does_not_widen_the_sandbox` |

## Realization

### The parts

```mermaid
flowchart TD
    Run[run_agent] -->|resolves once, passes as deps| Wrapper[SafeToolsetWrapper]
    Wrapper --> Gate[sandbox_gate]
    Gate --> FS[check_read / check_write]
    Shell[run_shell_command] --> OS[create_sandboxed_argv]
    OS --> Linux[create_bwrap_argv]
    OS --> Mac[create_sbpl]
```

| Part | Where | What it is responsible for |
| --- | --- | --- |
| `SandboxPolicy` | `src/zrb/llm/capabilities/sandbox/policy.py` | The frozen policy: on or off, writable paths, deny-read paths, fallback, whether escape is allowed, optional read allow-list |
| `resolved_writable_roots`, `resolved_workspace_roots`, `resolved_deny_read_roots` | `src/zrb/llm/capabilities/sandbox/policy.py` | Turning the policy into real paths. Without an explicit writable list, the automatic writable roots are the working directory, `LLM_WORKTREE_DIR`, `LLM_NOTES_DIR` and the package caches (`resolved_workspace_roots` omits caches and never creates directories, for read-only hooks); the temp directory is writable either way |
| `get_effective_sandbox_policy` | `src/zrb/llm/capabilities/sandbox/state.py` | The policy in force: the one bound for this run, else the session's own `/sandbox` switch, else built from `CFG.LLM_SANDBOX_*` |
| `sandbox_gate` | `src/zrb/llm/engine/agent/gates.py` | The Python layer: picks the path arguments of a call and checks them |
| `check_read`, `check_write`, `is_read_within`, `is_write_within` | `src/zrb/llm/capabilities/sandbox/fs_policy.py` | Comparing a real path against the roots: case-folded spellings, confirmed by device and inode, with the read and write directions erring in opposite ways |
| `create_sandboxed_argv`, `probe_shell_sandbox` | `src/zrb/llm/capabilities/sandbox/os_sandbox.py` | The OS layer: prefixes a subprocess argv with the platform wrapper or applies the fallback, and probes trusted system binaries once on Turn 1 (pinned per conversation) so the system prompt prefix stays byte-stable |
| `create_bwrap_argv` | `src/zrb/llm/capabilities/sandbox/bwrap.py` | Linux bubblewrap arguments |
| `create_sbpl` | `src/zrb/llm/capabilities/sandbox/seatbelt.py` | The macOS Seatbelt profile |

### How it runs

**Picking the policy.** `run_agent` takes the explicit `sandbox_policy` argument, else the parent run's. It binds that for the run and passes it to `agent.run` as `deps`. When neither gave one, it passes `None`, and `sandbox_gate` resolves the policy at the moment of each call instead of at the moment the turn started: the session's own `/sandbox` switch first, then `CFG.LLM_SANDBOX_*`. That is what lets a toggle typed mid-answer reach the call that follows it, and why the switch lives on the session's UI rather than in the config — two conversations in one process each keep their own.

**In-process file tools.** `SafeToolsetWrapper.call_tool` runs `sandbox_gate` right after `permission_gate`:

1. sandbox off: let the call through;
2. `dangerously_skip_sandbox` requested while escape is disabled: block;
3. an `EXECUTE` tool: no path check here, because the OS layer contains it;
4. every path-like argument (`path`, `file_path`, `src`, ...) must sit outside the deny-read roots, and so must a `pattern`: a glob-shaped tool joins it onto a path, and an absolute pattern replaces that path outright;
5. for `EDIT` and untagged tools, every write argument, including `dst` and `worktree_path`, must also sit inside a writable root.

```mermaid
sequenceDiagram
    participant W as SafeToolsetWrapper
    participant G as sandbox_gate
    participant F as check_write
    W->>G: tool name, capability, args, ctx
    G->>F: each write argument
    F-->>G: reason, or None
    G-->>W: blocked ToolReturn, or None
```

A blocked call never runs. The model gets a result starting with "Blocked by sandbox policy" plus a `[SYSTEM SUGGESTION]` naming the settings a user could change.

**Subprocesses.** `Shell` builds `[shell, flag, command]` and hands it to `create_sandboxed_argv`, which only ever adds a prefix in front:

```mermaid
sequenceDiagram
    participant S as run_shell_command
    participant O as create_sandboxed_argv
    participant B as create_bwrap_argv
    S->>O: argv, policy
    O->>B: Linux with bwrap
    B-->>O: bwrap prefix
    O-->>S: wrapped argv, note
```

macOS unshares neither the network nor the process IDs, and probes `sandbox-exec` once per path (`is_seatbelt_usable`) so a nested macOS sandbox falls back cleanly instead of crashing every command. Linux keeps the network but gives the sandbox its own PID namespace, so the mounted `/proc` lists only sandbox processes and `/proc/<pid>/root` cannot reach another process's mount namespace; the process-group kill and timeout still works because the parent signals the host PID and process group it spawned. Because the namespace's processes die with its init, a background start runs behind a POSIX `sh` holder that waits for the command and then polls `/proc` until every non-zombie descendant in the namespace has exited, so backgrounded and detached children outlive the shell that started them; its PIDs are still not host PIDs, so `Shell(background=True)` reports none of them and does not signal them.

### Variations

| Case | Where it is decided | What is different |
| --- | --- | --- |
| Linux with `bwrap` | `create_bwrap_argv` | Read-only root, then writable binds, then credential masks last so they win |
| macOS | `create_sbpl`, `is_seatbelt_usable` | `sandbox-exec` with a last-match-wins profile, probed once so nested macOS sandboxes take the fallback. Set-uid binaries such as `ps` and `sudo` cannot run inside it |
| Windows, Linux without usable `bwrap`, or macOS inside a nested sandbox | `create_sandboxed_argv` | The `fallback` setting: `warn` runs with a visible warning (once per session), `deny` refuses with `format_sandbox_denied_message` |
| `dangerously_skip_sandbox` | `create_sandboxed_argv`, `sandbox_gate` | Shell tools only. Runs unwrapped with a note in the output. No tool policy auto-approves it, but yolo or an `allow` rule will |
| Worktree tools | `src/zrb/llm/capabilities/tool/delegate/worktree.py` | Pass their own `git` argv through the same wrapper, no shell string involved |
| Background shell | `src/zrb/llm/capabilities/tool/shell/background/registry.py` | Same wrapper as `Shell`, applied when the process starts |
| Sub-agent, or a live session resumed later | the run context; `AuthoritySnapshot` | A child inherits the parent's policy. A continuation that starts after the parent's run ended gets it passed explicitly ([ADR-0172](../../adr/adr-0172.md)) |
| Oversized tool results | `src/zrb/llm/engine/agent/spill.py` | The spill store checks its own directory with `check_read` and `check_write` |

### Change it here

| To… | Open | Then run |
| --- | --- | --- |
| Change the policy fields or defaults | `src/zrb/llm/capabilities/sandbox/policy.py`, `src/zrb/config/mixins/llm/sandbox.py` | `test/llm/capabilities/sandbox/test_policy.py` |
| Change which arguments are checked | `src/zrb/llm/engine/agent/gates.py` | `test/llm/capabilities/sandbox/test_gate.py` |
| Change the path comparison | `src/zrb/llm/capabilities/sandbox/fs_policy.py` | `test/llm/capabilities/sandbox/test_fs_policy.py` |
| Change platform dispatch or the fallback | `src/zrb/llm/capabilities/sandbox/os_sandbox.py` | `test/llm/capabilities/sandbox/test_os_sandbox.py` |
| Change the Linux or macOS wrapper | `src/zrb/llm/capabilities/sandbox/bwrap.py`, `src/zrb/llm/capabilities/sandbox/seatbelt.py` | `test/llm/capabilities/sandbox/test_bwrap.py`, `test/llm/capabilities/sandbox/test_seatbelt.py`, then `test/llm/capabilities/sandbox/test_integration.py` on that platform |

## See Also

- [Tool Call & Approval](tool-call-approval.md) — the decision before a call reaches the sandbox
- [Tools](../2-extension-surface/tools.md) — the execution checkpoint where `sandbox_gate` runs
- [Sandbox](../../agent/sandbox.md) — configuring it, the user-facing guide
- [ADR-0091](../../adr/adr-0091.md) — snapshots and rewind, the way to undo what an allowed call changed

🔖 [Documentation Home](../../README.md) > [Architecture](../README.md) > Sandbox Enforcement
