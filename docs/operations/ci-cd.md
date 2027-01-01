🔖 [Documentation Home](../README.md) > [Operations](README.md) > CI/CD

# CI/CD Integration

Zrb tasks run in a pipeline as ordinary commands. Read this page to wire them into GitHub Actions, GitLab CI/CD or Bitbucket Pipelines with the official Docker image, and to know how zrb behaves when nobody is at a terminal.

## Table of Contents

- [How do I set up the image and my tasks?](#how-do-i-set-up-the-image-and-my-tasks)
- [How does zrb behave without a terminal?](#how-does-zrb-behave-without-a-terminal)
- [GitHub Actions](#github-actions)
- [GitLab CI/CD](#gitlab-cicd)
- [Bitbucket Pipelines](#bitbucket-pipelines)
- [Which image tag should I use?](#which-image-tag-should-i-use)
- [Related](#related)

## How do I set up the image and my tasks?

Run zrb in CI with the official image, `stalchmst/zrb`. Tags are on [Docker Hub](https://hub.docker.com/r/stalchmst/zrb/tags). Examples below write `latest` as a placeholder; pin a release in production, see [Which image tag should I use?](#which-image-tag-should-i-use).

The `zrb test` and `zrb lint` commands in this page are not built into zrb. They are your project's own tasks, so define them in `zrb_init.py` under exactly those names:

```python
from zrb import cli, CmdTask

cli.add_task(CmdTask(name="test", cmd="pytest"))
cli.add_task(CmdTask(name="lint", cmd="flake8 ."))
```

- **Swap the commands** for whatever your project uses.
- **The image has no dev tools.** `pytest` and `flake8` are not in it. Install your test dependencies in the pipeline first (`pip install -r requirements-dev.txt`), or let the task do it (`cmd="pip install pytest && pytest"`).
- **Without the file**, `zrb test` and `zrb lint` fail with an unknown-subcommand error and a non-zero exit, so the step goes red instead of silently passing.

## How does zrb behave without a terminal?

**A broken `zrb_init.py` aborts the job.** A `zrb_init.py` that raises while loading is reported to stderr. At a terminal zrb then continues, because you can read the error and rerun. In CI nobody is watching, so zrb aborts instead. `ZRB_INIT_STRICT` defaults to `auto`, which resolves that from whether stderr is a terminal.

Without it, a half-loaded file is dangerous:

```python
# zrb_init.py
cli.add_task(CmdTask(name="deploy", cmd="./deploy.sh"))
config = yaml.safe_load(open("ci.yaml"))   # raises: file missing on this runner
cli.add_task(CmdTask(name="test", cmd=config["test_cmd"]))
```

`deploy` registered before the exception, so `zrb deploy` runs and exits `0` while the rest of the file never loaded. `test` never registered, so `zrb test` fails. A pipeline that runs only the tasks that happened to register can stay green on a broken init file.

With strict mode on, zrb still tries every init source and prints every failure, so one run reports them all. Then it exits `1` before running your command. To not depend on the stderr check, pin it at the job level:

```yaml
env:
  ZRB_INIT_STRICT: "1"
```

**Inputs come from stdin.** Without a terminal, an input that would prompt reads one line from stdin instead, so answers can be piped in: `printf 'v1.2\n' | zrb release`. Once stdin is exhausted, each remaining input takes its default, or fails naming the `--flag` to pass.

- CI runners give stdin no data, so this needs no setup.
- A caller that keeps stdin open and never writes to it, such as a harness spawning zrb with a pipe, makes zrb wait for that line. Pass every value as a `--flag`, or run with `< /dev/null`.

**Exit codes follow the shell convention.** A failed task exits non-zero. A run stopped by Ctrl+C or `SIGTERM` exits `130` or `143`, and running commands are stopped.

`ZRB_INIT_STRICT` and its values are documented in [File Discovery & Loading](../configuration/env-vars.md#file-discovery--loading).

## GitHub Actions

Create `.github/workflows/ci.yml`:

```yaml
name: Zrb CI Pipeline

on:
  push:
    branches: [ main ]
  pull_request:
    branches: [ main ]

jobs:
  run-zrb-tasks:
    runs-on: ubuntu-latest
    container:
      image: stalchmst/zrb:latest  # pin a release tag in production

    steps:
      - name: Check out repository code
        uses: actions/checkout@v4

      - name: Show environment info
        run: |
          echo "Triggered by: ${{ github.actor }}"
          echo "Event: ${{ github.event_name }}"
          echo "Branch/Ref: ${{ github.ref }}"
          zrb version
        shell: bash

      - name: Run tests
        run: zrb test
        shell: bash

      - name: Run lint
        run: zrb lint
        shell: bash
```

| Key | Meaning |
| --- | --- |
| `on` | What triggers the workflow (push, pull request) |
| `container.image` | The Docker image every step runs in |
| `steps[].run` | Shell commands to execute |
| `shell: bash` | Forces bash inside the container |

## GitLab CI/CD

Create `.gitlab-ci.yml` at the repository root:

```yaml
image: stalchmst/zrb:latest  # pin a release tag in production

stages:
  - setup
  - test
  - lint

before_script:
  - echo "Starting CI/CD pipeline..."
  - zrb version

show_info:
  stage: setup
  script:
    - echo "Triggered by: $GITLAB_USER_LOGIN"
    - echo "Branch: $CI_COMMIT_REF_NAME"

run_tests:
  stage: test
  script:
    - zrb test

run_linting:
  stage: lint
  script:
    - zrb lint
```

| Key | Meaning |
| --- | --- |
| `image` | The Docker image for all jobs |
| `stages` | The order of execution |
| `before_script` | Commands run before each job |
| `variables` | CI/CD variables; use them for secrets |

## Bitbucket Pipelines

Create `bitbucket-pipelines.yml` at the repository root:

```yaml
image: stalchmst/zrb:latest  # pin a release tag in production

pipelines:
  default:
    - step:
        name: "Show environment info"
        script:
          - echo "Starting CI/CD pipeline..."
          - zrb version
          - echo "Branch: $BITBUCKET_BRANCH"

    - step:
        name: "Run tests"
        script:
          - zrb test

    - step:
        name: "Run lint"
        script:
          - zrb lint
```

| Key | Meaning |
| --- | --- |
| `image` | The Docker image for all steps |
| `pipelines.default` | The pipeline that runs on every push |
| `step.name` | A label for the step |
| `step.script` | Shell commands |

## Which image tag should I use?

Pin a specific release and update it on purpose.

| Tag | Pros | Cons |
| --- | --- | --- |
| `stalchmst/zrb:<version>` | Reproducible builds | You update it by hand |
| `stalchmst/zrb:latest` | Always the newest | Can break without warning |

Move the tag deliberately, after reading [Upgrading](upgrading.md).

## Related

- [Operations](README.md) — the other pages on running zrb for a team
- [Installation → Run zrb in Docker](../get-started/installation.md#run-zrb-in-docker) — the image variants and `docker run` options
- [File Discovery & Loading](../configuration/env-vars.md#file-discovery--loading) — `ZRB_INIT_STRICT` in full
- [Inputs](../tasks/inputs.md) — how an input is read from a flag, a position or a prompt
- [Defining Tasks](../tasks/defining-tasks.md) — write the `test` and `lint` tasks
- [Upgrading](upgrading.md) — what to check before moving the image tag
- [Logging](logging.md) — keep the log lines a pipeline would otherwise lose
- [Web UI](web-ui.md) — run tasks and chat from a browser

---

🔖 [Documentation Home](../README.md) > [Operations](README.md) > CI/CD
