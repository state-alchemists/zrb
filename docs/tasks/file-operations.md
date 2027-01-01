🔖 [Documentation Home](../README.md) > [Tasks](README.md) > File Operations

# File Operations

Two task types work on the filesystem: `Scaffolder` generates files from a template directory, and `RsyncTask` synchronizes directories, locally or over SSH.

## Table of Contents

- [Which one do I use?](#which-one-do-i-use)
- [How do I generate files from a template?](#how-do-i-generate-files-from-a-template)
- [How do I transform only some files?](#how-do-i-transform-only-some-files)
- [How do I sync files with rsync?](#how-do-i-sync-files-with-rsync)
- [Related](#related)

## Which one do I use?

| | `Scaffolder` | `RsyncTask` |
| --- | --- | --- |
| **Purpose** | Template generation | File synchronization |
| **Direction** | Source to destination | Source to destination: upload or download, chosen by which side is remote |
| **Transformations** | Yes: find and replace in contents and names | No: an exact copy |
| **Remote** | No | Yes, over SSH |
| **Best for** | New-project wizards, boilerplate, team-wide config templates | Backups, deployments, build-artifact transfer |

## How do I generate files from a template?

`Scaffolder` copies a directory tree from a source to a destination and does find-and-replace on the file contents (`transform_content`) and on the file and directory names (`transform_path`).

Say you have a template directory `./templates/basic-app` and want to copy it while replacing `APP_NAME_PLACEHOLDER` with a user-provided name:

```python
from zrb import Scaffolder, StrInput, Tpl, cli

create_project = cli.add_task(
    Scaffolder(
        name="create-project",
        input=StrInput(name="project_name", description="Name of the app"),

        # The directory holding your template files
        source_path="./templates/basic-app",

        # Tpl renders {ctx.x} placeholders from inputs
        destination_path=Tpl("./projects/{ctx.input.project_name}"),

        # Strings to find and replace inside the copied files
        transform_content={
            "APP_NAME_PLACEHOLDER": Tpl("{ctx.input.project_name}")
        },

        # The same, applied to copied file and directory names
        transform_path={
            "APP_NAME_PLACEHOLDER": Tpl("{ctx.input.project_name}")
        },
    )
)
```

`zrb create-project --project_name my-cool-app` creates the directory and injects `my-cool-app` wherever the placeholder was: inside files, and in names such as `APP_NAME_PLACEHOLDER.py`, which becomes `my-cool-app.py`.

- **Binary files** (an image, a font, a PDF) are not UTF-8 text, so they are copied untouched.
- **Callables.** Instead of a dict, `transform_path` takes a callable `(ctx, path) -> str`, and `transform_content` a callable `(ctx, file_path)` that rewrites the file itself.
- **Only what was written is rewritten.** A single file placed inside an existing directory, or the files of a directory copied over an existing destination, are the only ones touched. Files already in the destination stay exactly as they were.

## How do I transform only some files?

The dict shorthand rewrites every copied file the same way. To limit a transform to specific files, pass `ContentTransformer` instances to `transform_content` instead of a dict.

```python
from zrb import ContentTransformer, Scaffolder, StrInput, Tpl, cli

create_project = cli.add_task(
    Scaffolder(
        name="create-project",
        input=StrInput(name="project_name", description="Name of the app"),
        source_path="./templates/basic-app",
        destination_path=Tpl("./projects/{ctx.input.project_name}"),
        transform_content=[
            ContentTransformer(
                name="rename-app",
                match="*.py",  # a glob, matched against each file's basename
                transform={"APP_NAME_PLACEHOLDER": Tpl("{ctx.input.project_name}")},
            ),
        ],
    )
)
```

`match` accepts a glob, a list of globs, or a predicate `(ctx, file_path) -> bool`, where `file_path` is the copied file's absolute path. With the default `match_mode="auto"`, a string pattern is tried in two steps:

1. **As a regex** against the whole absolute path (`re.fullmatch`).
2. **Then as a glob**: against the basename when the pattern has no path separator, otherwise against the full path.

So `"*.py"` and `"config.json"` behave as globs in practice, while a regex must span the path (`r".*/src/.*\.py"`). Because regex is tried first, `".*config.json"` also matches `configXjson`, since `.` is a regex wildcard. Pass `match_mode="glob"` to force plain glob matching, or `match_mode="regex"` to force regex only.

## How do I sync files with rsync?

`RsyncTask` is a typed Python interface over the `rsync` command. The `rsync` binary must be installed, plus `sshpass` for password authentication. It generates its own command (`rsync --mkpath -avz ...`), so it accepts every `CmdTask` parameter except `cmd` and `warn_unrecommended_command`, and passing either raises `TypeError`. Its `remote_*` parameters are the same as on [`CmdTask`](python-and-shell-tasks.md#how-do-i-run-a-command-on-a-remote-host).

**Local to local**

```python
from zrb import RsyncTask, cli

sync_local = cli.add_task(
    RsyncTask(
        name="backup-data",
        local_source_path="./data/",
        local_destination_path="./backup/data/",
    )
)
```

At most one side may be remote, and a remote side requires `remote_host`. Two remote paths, or a side that sets both its local and its remote path, raise `ValueError` before the command runs. A local-to-local pair needs no host.

**Local to remote (push over SSH).** SSH keys are the recommended authentication, and a password also works.

```python
from zrb import RsyncTask, Tpl, cli

deploy_remote = cli.add_task(
    RsyncTask(
        name="deploy",
        local_source_path="./dist/",
        remote_host="prod.example.com",
        remote_user="deploy_user",
        remote_destination_path="/var/www/html/",
        remote_port=2222,
        exclude_from=".rsyncignore",
        # Password auth: read the secret from an env var and pass it as
        # `remote_password`. zrb injects it as SSHPASS and calls `sshpass -e`.
        # A bare string is a literal, so wrap the placeholder in Tpl.
        remote_password=Tpl("{ctx.env.MY_SSH_PASSWORD}"),
    )
)
```

**Remote to local (pull over SSH).** Pair `remote_source_path` with `local_destination_path`. `remote_ssh_key` selects the private key.

```python
from zrb import RsyncTask, cli

fetch_logs = cli.add_task(
    RsyncTask(
        name="fetch-logs",
        remote_host="prod.example.com",
        remote_user="deploy_user",
        remote_ssh_key="~/.ssh/id_ed25519",
        remote_source_path="/var/log/myapp/",
        local_destination_path="./logs/",
    )
)
```

## Related

- [Python and shell tasks](python-and-shell-tasks.md) — `CmdTask`, whose parameters `RsyncTask` inherits, and remote execution
- [Context and XCom](context-and-xcom.md) — a `Scaffolder` reading another task's output with `.peek()`
- [Inputs](inputs.md) — the inputs a scaffolding wizard asks for
- [Custom tasks](custom-tasks.md) — write your own file-handling task type
- [Built-in tasks](builtin-tasks.md) — ready-made utilities, including `remote run` for many hosts
- [Defining tasks](defining-tasks.md) — the parameters both task types share

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > File Operations
