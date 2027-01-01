🔖 [Documentation Home](../README.md) > Get Started > Installation

# Installation

How to install zrb with `pipx`, an installer script, Docker or Termux, then verify it, enable shell autocomplete, upgrade and uninstall. Zrb needs Python 3.11.5 up to, but not including, 3.15.

## Table of Contents

- [Quick start](#quick-start)
- [Which method should I choose?](#which-method-should-i-choose)
- [Install with pipx](#install-with-pipx)
- [Optional extras](#optional-extras)
- [Install with the Bash script (Linux, macOS)](#install-with-the-bash-script-linux-macos)
- [Install with the PowerShell script (Windows)](#install-with-the-powershell-script-windows)
- [Run zrb in Docker](#run-zrb-in-docker)
- [Run zrb on Android (Termux)](#run-zrb-on-android-termux)
- [Verify the installation](#verify-the-installation)
- [Enable shell autocomplete](#enable-shell-autocomplete)
- [Upgrade](#upgrade)
- [Uninstall](#uninstall)
- [Troubleshooting](#troubleshooting)
- [Related](#related)

## Quick start

With Python already installed:

```bash
pip install pipx
pipx install zrb
zrb version
```

On a fresh system with no Python, use the one-line installer for [Linux and macOS](#install-with-the-bash-script-linux-macos) or [Windows](#install-with-the-powershell-script-windows).

Then do the two tutorials: [Your First Pipeline](first-pipeline.md) and [Your First Chat](first-chat.md).

## Which method should I choose?

| Situation | Method | Why |
| --- | --- | --- |
| Python is already installed | [`pipx install zrb`](#install-with-pipx) | Fastest, and zrb gets its own isolated environment |
| Fresh Linux or macOS, no Python | [Bash script](#install-with-the-bash-script-linux-macos) | Installs Python, zrb, autocomplete and language servers, asking before each step |
| Windows | [PowerShell script](#install-with-the-powershell-script-windows) | Native Windows support (needs Python first) |
| CI/CD pipeline | [Docker image](#run-zrb-in-docker) | Reproducible and isolated; see [CI/CD](../operations/ci-cd.md) |
| Android phone | [Termux + Proot](#run-zrb-on-android-termux) | Runs zrb on a phone |
| Apple Silicon | `pipx install zrb` or Docker | Fully supported |

## Install with pipx

Use pipx when Python is already on the machine. First install pipx:

```bash
# macOS
brew install pipx && pipx ensurepath

# Linux (Debian/Ubuntu)
sudo apt install pipx && pipx ensurepath

# Windows (PowerShell)
pip install --user pipx

# Any platform
python -m pip install pipx
```

Then install zrb:

```bash
pipx install zrb

# The latest pre-release, which often has the newest features
pipx install --pip-args='--pre' zrb
# or
PIP_PRE=1 pipx install zrb
```

## Optional extras

The core install covers the task engine, the web UI, and `zrb llm chat` with OpenAI and every OpenAI-compatible provider (Ollama, DeepSeek, OpenRouter, and more). Everything else is an extra:

| Extra | Adds |
| --- | --- |
| `anthropic`, `google`, `groq`, `mistral`, `xai`, `cohere`, `bedrock`, `huggingface` | That provider's SDK, see [Supported Providers](../configuration/llm-models.md#supported-providers) |
| `vertexai` | Google Vertex authentication (`google-auth`); use with `google` |
| `voyageai` | Voyage AI SDK (Python below 3.14 only) |
| `playwright` | Headless Chromium for the Browser tools, and for `WebFetch` on JavaScript-rendered pages (see the note below) |
| `voice` | `vosk`, `sounddevice` and `numpy` for dictation and local speech playback |
| `python` | `black` and `isort` |

`playwright` needs one more step: download the browser with `playwright install chromium` from the zrb environment. Without it the Browser tools are unavailable. Even with it, `WebFetch` uses pinned plain HTTP for public hosts and uses the browser only when `ZRB_LLM_WEB_ALLOW_PRIVATE_HOSTS=on`.

```bash
pipx install "zrb[anthropic,voice]"       # pick extras at install time
pipx inject zrb "zrb[anthropic]"          # add one to an existing install
pipx install "zrb[playwright,cohere,vertexai,google,anthropic,groq,mistral,xai,bedrock,huggingface,voyageai,voice,python]"   # everything
```

The installer scripts offer to install every extra for you.

## Install with the Bash script (Linux, macOS)

`install.sh` installs zrb and its prerequisites, asking before each change.

- **Python:** uses an existing Python 3.13 or a pyenv 3.13.x. Otherwise it offers to install `pyenv` and set Python 3.13.0 globally, and falls back to any Python 3.11 to 3.14 already on the system.
- **System prerequisites:** build tools and libraries through your package manager (`brew`; `apt`, `yum`, `dnf`, `pacman`, `apk`).
- **zrb:** through `pipx`, optionally with every [extra](#optional-extras).
- **Shell autocomplete:** added to `~/.bashrc` and `~/.zshrc` when they exist, and to fish's `config.fish` when fish is installed.
- **LSP servers (optional):** `python-lsp-server`, plus `typescript-language-server`, `gopls` and `rust-analyzer` when their toolchains are found.
- **Termux:** detected and handled automatically.
- **Legacy `~/.local-venv`:** zrb is uninstalled from it, but the directory and its rc-file block stay for you to remove (`rm -rf ~/.local-venv`).

Run it from GitHub, or from a checkout:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/state-alchemists/zrb/main/install.sh)"

# from a local copy
bash install.sh
```

| Flag | Effect |
| --- | --- |
| `-y`, `--yes` | Answer yes to every prompt (non-interactive) |
| `--pre` | Install the latest pre-release instead of the latest stable |

When you pipe from GitHub, put `--` before the flags so they reach the script and not `bash`:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/state-alchemists/zrb/main/install.sh)" -- --pre
```

`--pre` becomes `--pip-args='--pre'`, which pipx stores, so a later `pipx upgrade zrb` keeps following pre-releases.

## Install with the PowerShell script (Windows)

`install.ps1` needs Python 3.11.5 up to 3.15 installed first:

```powershell
# winget (recommended)
winget install Python.Python.3.13
```

Or download it from [python.org](https://www.python.org/downloads/), or search for "Python 3.13" in the Microsoft Store. Then run the script from GitHub, or from a checkout:

```powershell
powershell -ExecutionPolicy Bypass -Command "iex ([System.Text.Encoding]::UTF8.GetString((New-Object System.Net.WebClient).DownloadData('https://raw.githubusercontent.com/state-alchemists/zrb/main/install.ps1')))"

# from a local copy
powershell -ExecutionPolicy Bypass -File install.ps1
```

Flags: `-Yes` answers yes to every prompt; `-Pre` installs the latest pre-release.

To install by hand instead, use pipx:

```powershell
python -m pip install --user pipx
python -m pipx install zrb
```

- The PowerShell profile is `$PROFILE`, typically `Documents\PowerShell\Microsoft.PowerShell_profile.ps1`. PowerShell 7 and Windows PowerShell 5.1 use different paths.
- The install script registers shell autocomplete for you.

## Run zrb in Docker

The images give a sandboxed, reproducible environment, which suits CI/CD. They include no optional extras, and run `zrb server start` when given no command.

```bash
# Standard image: general automation
docker run -v ${HOME}:/zrb-home -it --rm stalchmst/zrb:latest zrb

# Docker-in-Docker image: for tasks that run docker commands
docker run \
    -v ${HOME}:/zrb-home \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -it --rm stalchmst/zrb:latest-dind docker ps
```

| Option | Purpose |
| --- | --- |
| `-v ${HOME}:/zrb-home` | Mount your home directory so zrb finds your `zrb_init.py` files |
| `-it` | Interactive mode with a TTY |
| `--rm` | Remove the container on exit |
| `-v /var/run/docker.sock:...` | Give the container access to the host's Docker (DIND image) |

- **Pin a release** (`stalchmst/zrb:<version>`) for reproducible runs. Tags are on [Docker Hub](https://hub.docker.com/r/stalchmst/zrb/tags).
- **Apple Silicon:** add `--platform linux/amd64` if you hit architecture errors.

## Run zrb on Android (Termux)

Termux (a terminal emulator) plus Proot (a chroot-like layer) turns a phone into a portable zrb host. You need an internet connection and **Termux from [F-Droid](https://f-droid.org/en/packages/com.termux/)**, because the Google Play build is outdated.

```bash
pkg update && pkg upgrade -y
pkg install proot proot-distro -y
proot-distro install ubuntu
proot-distro login ubuntu

# inside Ubuntu
apt update && apt install python3 python3-pip python3-venv pipx -y
pipx install zrb
zrb version
```

- **Phone storage** is at `/data/data/com.termux/files/home/storage/shared`.
- **Leave** Ubuntu with `exit`, and Termux with `exit` again.
- **`/photo` in `zrb llm chat`** needs both the Termux-API package and the Termux:API app, from native Termux or from inside the Ubuntu setup. See [Voice & Photo Troubleshooting](../agent/voice-troubleshooting.md).
- **Docker** is hard on Android because of kernel limits. Proot distributions are more compatible than bare Termux.

## Verify the installation

```bash
zrb version
zrb --help
```

Then run a one-task file to see the engine work:

```bash
cat > zrb_init.py <<'PY'
from zrb import cli, CmdTask
cli.add_task(CmdTask(name="hello", cmd="echo 'Hello from Zrb!'"))
PY

zrb hello
```

Expected output:

```text
260926 19:43:20.741 1/3   🐶 hello ⬤  Hello from Zrb!
To run again: zrb hello
Hello from Zrb!
```

The first line is the task's log on stderr: timestamp, attempt (`1/3`, because tasks retry twice by default), and the command's output. The last line is the result on stdout, the only line a pipe or `$(zrb hello)` receives.

Next: [Your First Pipeline](first-pipeline.md) builds on this file.

## Enable shell autocomplete

Add the line for your shell to its startup file, then reload it.

```bash
# Bash: ~/.bashrc
eval "$(zrb shell autocomplete bash)"

# Zsh: ~/.zshrc
eval "$(zrb shell autocomplete zsh)"
```

```fish
# Fish: ~/.config/fish/config.fish
zrb shell autocomplete fish | source
```

```powershell
# PowerShell: $PROFILE
(zrb shell autocomplete powershell) -join "`n" | Invoke-Expression
```

- Reload with `source ~/.bashrc`, `source ~/.zshrc` or `source ~/.config/fish/config.fish`.
- If `$PROFILE` does not exist yet, create it with `New-Item -Path $PROFILE -ItemType File -Force`, then edit it with `notepad $PROFILE`.

## Upgrade

```bash
pipx upgrade zrb
PIP_PRE=1 pipx upgrade zrb      # follow pre-releases

docker pull stalchmst/zrb:latest
docker pull stalchmst/zrb:<version>   # or pin a release
```

Before crossing a major or minor version that has breaking changes, read [Upgrading](../operations/upgrading.md).

## Uninstall

```bash
pipx uninstall zrb

# leftover environments (pipx-managed, and the legacy ~/.local-venv)
rm -rf ~/.local/pipx/venvs/zrb
rm -rf ~/.local-venv

# pyenv, only if the install script added it
rm -rf ~/.pyenv
```

Then delete the lines that mention `pyenv` from your shell rc file (`~/.bashrc`, `~/.zshrc`, ...).

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `zrb: command not found` | Run `pipx ensurepath` and restart the terminal, or put `~/.local/bin` on your `PATH` |
| `pipx: command not found` | `python -m pip install --user pipx && python -m pipx ensurepath` |
| Python version too old | Zrb needs 3.11.5 up to, but not including, 3.15. Check with `python --version` |
| `pipx install zrb` fails on the Python version | `pipx uninstall zrb` to drop the stale environment, then reinstall |
| Docker container exits at once | Add `-it`: `docker run -it ...` |
| Module not found for a provider or feature | `pipx inject zrb "zrb[anthropic]"`, or whichever [extra](#optional-extras) you need |
| PowerShell blocks the script | `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser` |
| SSL certificate errors on Linux | `PIP_TRUSTED_HOST=pypi.org pipx install zrb` |
| Architecture errors with Docker on Apple Silicon | Add `--platform linux/amd64` |

Still stuck? Search [GitHub Issues](https://github.com/state-alchemists/zrb/issues), or open one with your OS, Python version and the full error. Questions go to [GitHub Discussions](https://github.com/state-alchemists/zrb/discussions).

## Related

- [Your First Pipeline](first-pipeline.md) — the next step: write and run tasks
- [Your First Chat](first-chat.md) — the other next step: set a provider key and start `zrb llm chat`
- [Upgrading](../operations/upgrading.md) — what to change when moving to a newer release
- [CI/CD](../operations/ci-cd.md) — run the Docker image in a pipeline
- [Environment Variables](../configuration/env-vars.md) — every setting, including the ones that change how zrb starts
- [LLM Configuration](../configuration/llm-config.md) — provider, model and key settings
- [Operations](../operations/README.md) — running zrb for a team

---

🔖 [Documentation Home](../README.md) > Get Started > Installation
