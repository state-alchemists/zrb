🔖 [Documentation Home](../README.md) > [Installation](./installation.md)

# Installation & Setup

From a quick `pipx` install to Docker and Android setups. Zrb requires Python 3.11.5 to <3.15.

---

## Table of Contents

- [🚀 Quick Start](#-quick-start)
- [Which Method Should I Choose?](#which-method-should-i-choose)
- [1. Standard Installation Methods](#1-standard-installation-methods)
- [2. Advanced Installation Methods](#2-advanced-installation-methods)
- [3. Verify Installation](#3-verify-installation)
- [4. Shell Autocomplete](#4-shell-autocomplete)
- [5. Upgrade Zrb](#5-upgrade-zrb)
- [6. Uninstall Zrb](#6-uninstall-zrb)
- [7. Troubleshooting](#7-troubleshooting)
- [8. General Configuration](#8-general-configuration)

---

## 🚀 Quick Start

**Python already installed:**

```bash
# Install pipx first (if you don't have it)
pip install pipx

# Install zrb in an isolated environment
pipx install zrb
zrb version
```

**Fresh system or no Python:** use the one-liner installer — [Bash (Linux/macOS)](#using-the-installation-script---bash-recommended-for-new-pythonsystem-setups) or [PowerShell (Windows)](#using-the-installation-script---powershell-windows).

---

## Which Method Should I Choose?

| Situation | Recommended Method | Why |
|-----------|-------------------|-----|
| ✅ Python already installed | `pipx install zrb` | Fastest, simplest, isolated |
| 🆕 Fresh system / No Python | Installation script | Handles Python setup automatically |
| 🪟 Windows | PowerShell script | Native Windows support |
| 🐳 CI/CD pipelines | Docker image | Reproducible, isolated environment |
| 📱 Android / Mobile | Termux + Proot | Run automation on your phone |
| 🍎 Apple Silicon (M1/M2/M3) | `pipx install` or Docker | Fully supported |

---

## 1. Standard Installation Methods

### Using pipx (Recommended for Existing Python Setups)

pipx gives zrb its own isolated environment. First, install pipx:

```bash
# macOS
brew install pipx
pipx ensurepath

# Linux (Debian/Ubuntu)
sudo apt install pipx
pipx ensurepath

# Windows (PowerShell)
pip install --user pipx

# Any platform (via pip)
python -m pip install pipx
```

Then install zrb:

```bash
pipx install zrb
# For the latest pre-release version, which often includes the newest features:
pipx install --pip-args='--pre' zrb

# Or set the env var:
PIP_PRE=1 pipx install zrb
```

#### Optional extras

The core install covers the task engine, the web UI, and `zrb llm chat` with OpenAI and every OpenAI-compatible provider (Ollama, DeepSeek, OpenRouter, …). Everything else is an extra:

| Extra | Adds |
|-------|------|
| `anthropic`, `google`, `groq`, `mistral`, `xai`, `cohere`, `bedrock`, `huggingface` | That LLM provider's SDK (see [Supported Providers](../configuration/llm-models.md#supported-providers)) |
| `vertexai` | Google Vertex auth (`google-auth`); use with `google` |
| `voyageai` | Voyage AI SDK (Python < 3.14 only) |
| `playwright` | Headless Chromium for the Browser tools (`BrowserNavigate`, `BrowserClick`, `BrowserType`, `BrowserSnapshot`, `BrowserScreenshot`, …) and for `WebFetch` on JavaScript-rendered pages when `ZRB_LLM_WEB_ALLOW_PRIVATE_HOSTS=on` (by default `WebFetch` uses pinned plain HTTP for public hosts). Also download the browser with the zrb venv's `playwright install chromium`; without it, Browser tools are unavailable and `WebFetch` uses plain HTTP |
| `voice` | `vosk`, `sounddevice`, `numpy` for dictation and local speech playback |
| `python` | `black` and `isort` |

```bash
pipx install "zrb[anthropic,voice]"            # pick extras at install time
pipx inject zrb "zrb[anthropic]"               # or add one to an existing install
pipx install "zrb[playwright,cohere,vertexai,google,anthropic,groq,mistral,xai,bedrock,huggingface,voyageai,voice,python]"   # everything
```

The installation scripts below offer to install every extra for you.

### Using the Installation Script - Bash (Recommended for New Python/System Setups)

`install.sh` installs Zrb plus its prerequisites, asking for consent before each change:

-   **Python:** uses an existing Python 3.13 (or a pyenv 3.13.x); otherwise offers to install `pyenv` and set Python 3.13.0 globally, falling back to any Python 3.11–3.14 already on the system. Legacy `~/.local-venv` installs are migrated to `pipx`: zrb is uninstalled from the old venv, but the venv directory and its rc-file activation block are left for you to remove (`rm -rf ~/.local-venv`).
-   **System prerequisites:** build tools and libraries (`build-essential`, `libssl-dev`, etc.) via your package manager (`brew` on macOS; `apt`, `yum`, `dnf`, `pacman`, `apk` on Linux).
-   **Zrb:** via `pipx`, into an isolated venv, optionally with every [extra](#optional-extras).
-   **Shell autocomplete:** added to `~/.bashrc` and `~/.zshrc` when they exist, and to fish's `config.fish` when fish is installed.
-   **LSP servers (optional):** `python-lsp-server`, plus `typescript-language-server`, `gopls` and `rust-analyzer` when their toolchains are found.
-   **Termux (Android):** detected and handled automatically.

**Run from GitHub (recommended):**

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/state-alchemists/zrb/main/install.sh)"
```

**Run locally:**

```bash
bash install.sh
```

**Flags:**

| Flag | Effect |
|------|--------|
| `-y`, `--yes` | Answer yes to every prompt (non-interactive) |
| `--pre` | Install the latest pre-release instead of the latest stable |

When piping from GitHub, put `--` before the flags so they reach the script, not `bash`:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/state-alchemists/zrb/main/install.sh)" -- --pre
```

`--pre` becomes `--pip-args='--pre'`, which pipx stores in its metadata, so a later `pipx upgrade zrb` keeps tracking pre-releases.

What the script does, asking before each change:

1. Finds Python 3.13, or offers to install it through pyenv (with pyenv's build dependencies).
2. Asks whether to install every optional extra.
3. Installs zrb with `pipx` (tracking pre-releases when you pass `--pre`).
4. Registers shell autocompletion.
5. Installs language servers for the toolchains it finds.

### Using the Installation Script - PowerShell (Windows)

`install.ps1` needs Python 3.11.5 to <3.15 installed first:

```powershell
# Option 1: Using winget (recommended)
winget install Python.Python.3.13

# Option 2: Download from python.org
# Visit: https://www.python.org/downloads/

# Option 3: Microsoft Store
# Search for "Python 3.13" in Microsoft Store
```

**Run from GitHub (recommended):**

```powershell
powershell -ExecutionPolicy Bypass -Command "iex ([System.Text.Encoding]::UTF8.GetString((New-Object System.Net.WebClient).DownloadData('https://raw.githubusercontent.com/state-alchemists/zrb/main/install.ps1')))"
```

**Run locally:**

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```

**Flags:** `-Yes` answers yes to every prompt; `-Pre` installs the latest pre-release instead of the latest stable.

<details> <summary>📝 Manual Windows Installation</summary>

```powershell
# Install pipx first
python -m pip install --user pipx

# Install zrb via pipx
python -m pipx install zrb
```

**Windows-Specific Notes:**
-   The PowerShell profile location is `$PROFILE` (typically `Documents\PowerShell\Microsoft.PowerShell_profile.ps1`)
-   The install script auto-registers shell autocomplete
-   If using PowerShell 7+, the profile path may differ from Windows PowerShell 5.1

</details>

---

## 2. Advanced Installation Methods

### Running Zrb in a Docker Container

Container images give a sandboxed, reproducible environment — ideal for CI/CD (see [CI/CD Integration](../advanced-topics/ci-cd.md)). The images include no optional extras, and run `zrb server start` when no command is given.

**Standard Image** (general-purpose automation):

```bash
docker run -v ${HOME}:/zrb-home -it --rm stalchmst/zrb:latest zrb
```

**DIND (Docker-in-Docker) Image** (for tasks that need Docker commands):

```bash
docker run \
    -v ${HOME}:/zrb-home \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -it --rm stalchmst/zrb:latest-dind docker ps
```

<details> <summary>🔧 Docker Options Explained</summary>

| Option | Purpose |
|--------|---------|
| `-v ${HOME}:/zrb-home` | Mount home directory for access to `zrb_init.py` files |
| `-it` | Interactive mode with TTY |
| `--rm` | Remove container on exit |
| `-v /var/run/docker.sock:...` | Enable Docker-in-Docker functionality |

> 💡 **Tip:** Always pin to a specific release (`stalchmst/zrb:<version>`, tags on [Docker Hub](https://hub.docker.com/r/stalchmst/zrb/tags)) for reproducibility.

</details>

> ⚠️ **Apple Silicon:** Use `--platform linux/amd64` if you encounter architecture issues:
> ```bash
> docker run --platform linux/amd64 -v ${HOME}:/zrb-home -it --rm stalchmst/zrb:latest zrb
> ```

### Running Zrb on Android (via Termux and Proot)

Termux (a terminal emulator and Linux environment) plus Proot (a chroot-like environment) turn your phone into a portable coding agent. You need an internet connection and **Termux from [F-Droid](https://f-droid.org/en/packages/com.termux/)** (the Google Play version is outdated).

**Quick Setup:**

```bash
# 1. Update Termux
pkg update && pkg upgrade -y

# 2. Install Proot and Ubuntu
pkg install proot proot-distro -y
proot-distro install ubuntu

# 3. Login to Ubuntu
proot-distro login ubuntu

# 4. Install Python and pipx (inside Ubuntu)
apt update && apt install python3 python3-pip python3-venv pipx -y

# 5. Install Zrb
pipx install zrb

# 6. Verify
zrb version
```

<details> <summary>📖 Detailed Android Setup</summary>

**Optional Termux Packages:** `Termux-Styling`, `Termux-API`, `Termux-Storage` (from F-Droid)

**Using Zrb on Android:**
-   Access phone storage at `/data/data/com.termux/files/home/storage/shared`
-   Exit Ubuntu: `exit`
-   Exit Termux: `exit` again

> 💡 **`/photo` in `zrb llm chat`:** the camera-capture command needs the Termux-API package **and** the Termux:API app — install both to use it, whether you're running zrb from native Termux or from inside this `proot-distro` Ubuntu setup. See [Voice & Photo Troubleshooting](../llm/voice-photo-troubleshooting.md).

> ⚠️ **Note:** Docker is challenging on Android due to kernel limitations. Proot Linux distributions have better software compatibility than bare Termux.

</details>

---

## 3. Verify Installation

```bash
# Check version
zrb version

# View help
zrb --help

# Quick test - create a simple task
cat > zrb_init.py <<'EOF'
from zrb import cli, CmdTask
cli.add_task(CmdTask(name="hello", cmd="echo 'Hello from Zrb!'"))
EOF

# Run the task
zrb hello
```

**Expected output:**
```
260926 19:43:20.741 1/3   🐶 hello ⬤  Hello from Zrb!
To run again: zrb hello
Hello from Zrb!
```

The first line is the task's log on stderr: timestamp, attempt number (tasks retry twice by default, so `1/3`), and the command's output. The last line is the result on stdout, the only line a pipe or `$(zrb hello)` receives.

### First LLM Chat

The core install already includes `zrb llm chat` for OpenAI and OpenAI-compatible providers. Give it a key and start a session:

```bash
export OPENAI_API_KEY=sk-...
zrb llm chat
```

For another provider, a local model (Ollama), or a gateway, set `ZRB_LLM_MODEL` (and `ZRB_LLM_API_KEY` / `ZRB_LLM_BASE_URL` if needed) — see [Core LLM Routing](../configuration/llm-models.md#core-llm-routing).

---

## 4. Shell Autocomplete

Zrb supports tab completion for Bash, Zsh, Fish, and PowerShell.

### Bash

Add to `~/.bashrc`:

```bash
eval "$(zrb shell autocomplete bash)"
```

Then reload: `source ~/.bashrc`

### Zsh

Add to `~/.zshrc`:

```zsh
eval "$(zrb shell autocomplete zsh)"
```

Then reload: `source ~/.zshrc`

### Fish

Add to `~/.config/fish/config.fish`:

```fish
zrb shell autocomplete fish | source
```

Then reload: `source ~/.config/fish/config.fish`

### PowerShell

Add to your PowerShell profile (`$PROFILE`):

```powershell
(zrb shell autocomplete powershell) -join "`n" | Invoke-Expression
```

To edit your profile:

```powershell
notepad $PROFILE
```

> 💡 **Tip:** If `$PROFILE` does not exist yet, create it first: `New-Item -Path $PROFILE -ItemType File -Force`

---

## 5. Upgrade Zrb

**Upgrade with pipx:**

```bash
pipx upgrade zrb

# For latest pre-release:
PIP_PRE=1 pipx upgrade zrb
```

**Upgrade with Docker:**

Pull the latest image:
```bash
docker pull stalchmst/zrb:latest
# Or pin a release (tags: https://hub.docker.com/r/stalchmst/zrb/tags):
docker pull stalchmst/zrb:<version>
```

---

## 6. Uninstall Zrb

**Uninstall with pipx:**

```bash
pipx uninstall zrb
```

**Clean up leftover virtual environments** (pipx-managed, and the legacy `~/.local-venv`):

```bash
rm -rf ~/.local/pipx/venvs/zrb
rm -rf ~/.local-venv
```

**Remove pyenv (if installed by script):**

```bash
# Remove pyenv directory
rm -rf ~/.pyenv

# Remove pyenv lines from your shell rc file (~/.bashrc, ~/.zshrc, etc.)
# Look for and delete lines containing 'pyenv'
```

---

## 7. Troubleshooting

### Common Issues

| Problem | Solution |
|---------|----------|
| `zrb: command not found` | Run `pipx ensurepath` then restart your terminal, or ensure `~/.local/bin` is in your `PATH` |
| `pipx: command not found` | Install pipx: `python -m pip install --user pipx && python -m pipx ensurepath` |
| Python version too old | Zrb requires Python 3.11.5 to <3.15. Check with `python --version` |
| `pipx install zrb` fails with Python version error | Uninstall stale venv first: `pipx uninstall zrb` then reinstall |
| Docker container exits immediately | Add `-it` flags: `docker run -it ...` |
| Module not found errors (extras) | Run `pipx inject zrb "zrb[anthropic]"` (or whichever extra you need) |

### Platform-Specific Issues

**Windows:**
```powershell
# If PowerShell execution policy blocks scripts
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser

# If pip is not recognized
python -m pip install --user pipx

# If zrb is not found after install
pipx ensurepath
# Then restart PowerShell
```

**macOS (Apple Silicon):** install pipx via Homebrew (`brew install pipx && pipx ensurepath`, then `pipx install zrb`); for Docker, add `--platform linux/amd64` ([see above](#running-zrb-in-a-docker-container)).

**Linux:**
```bash
# If you get SSL certificate errors
PIP_TRUSTED_HOST=pypi.org pipx install zrb
```

### Getting Help

-   Check [GitHub Issues](https://github.com/state-alchemists/zrb/issues) for similar problems
-   Open a new issue with your OS, Python version, and full error message
-   Join discussions on [GitHub Discussions](https://github.com/state-alchemists/zrb/discussions)

---

## 8. General Configuration

Zrb is configured through environment variables (logging, editors, web UI, LLM, …). See:

-   [Environment Variables & Overrides](../configuration/env-vars.md)
-   [LLM Configuration](../configuration/llm-config.md)

---

🔖 [Documentation Home](../README.md) > [Installation](./installation.md)
