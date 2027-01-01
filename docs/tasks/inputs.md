🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Inputs

# Inputs

Inputs are the parameters of a task, the values that change with each run: a name to greet, a port, a flag. They come from a user on the command line, from a prompt, or from another task. They are distinct from [environment variables](environments.md), which configure a task rather than drive one run.

## Table of Contents

- [How do I declare an input?](#how-do-i-declare-an-input)
- [How do I give a value to an input?](#how-do-i-give-a-value-to-an-input)
- [Which input types exist?](#which-input-types-exist)
- [How does `BoolInput` read the command line?](#how-does-boolinput-read-the-command-line)
- [What does every input accept?](#what-does-every-input-accept)
- [How do I edit a long value in my editor?](#how-do-i-edit-a-long-value-in-my-editor)
- [How do I write my own input type?](#how-do-i-write-my-own-input-type)
- [Related](#related)

## How do I declare an input?

Pass `input=` a single input or a list, and read the value from `ctx.input.<name>`.

```python
from zrb import cli, CmdTask, StrInput, Tpl

cli.add_task(
  CmdTask(
    name="hello",
    input=[
      StrInput(name="name", description="The name to greet"),
      StrInput(name="prefix", description="A title to use", default="Mr./Ms."),
    ],
    cmd=Tpl("echo 'Hello {ctx.input.prefix} {ctx.input.name}'"),
  )
)
```

Inputs are inherited transitively. If task B depends on task A, B can read every input A declares, and running B prompts for the inputs of both. Where two tasks declare the same name, the upstream declaration wins. An input name with dashes is also readable in snake_case: `is-admin` is `ctx.input.is_admin`.

## How do I give a value to an input?

There are three ways.

### Command-line flags

zrb generates a flag for every input name.

```bash
zrb hello --name Edward --prefix Mr.
# Hello Mr. Edward
```

| Form | Meaning |
| --- | --- |
| `--name Edward` | `name` = `Edward` |
| `--name=Edward` | The same; use it when the value starts with `-` |
| `--verbose` (followed by another flag or nothing) | `verbose` = `"true"` |
| `-v` | `v` = `"true"`. A single dash never takes a value, so `-name Edward` sets `name` to `"true"` and leaves `Edward` positional |
| `-h`, `--help` | Print the task's description and inputs instead of running it |

A double-dash flag takes the next argument as its value whenever that argument does not start with `-`. So a `BoolInput` flag followed by a positional value consumes it: `zrb hello --verbose Edward` tries to parse `Edward` as a boolean and fails. Put positional values first (`zrb hello Edward --verbose`), or give the flag an explicit value (`--verbose true Edward`).

### Positional arguments

Every input has `allow_positional_parsing=True` by default, so values can also come in declaration order, with no flag names.

```bash
zrb hello Edward Mr.
# Hello Mr. Edward
```

### Interactive prompt

Run the task without the inputs and zrb prompts for each missing one with `prompt_toolkit`. That includes inputs that have a default, unless you set `always_prompt=False` on them (the default is then used silently).

```bash
$ zrb hello
name: Edward
prefix [Mr./Ms.]: Dr.
Hello Dr. Edward
```

The prompt shows the input's `prompt=` text, falling back to its name, and a default in brackets (Enter accepts it).

## Which input types exist?

Use these concrete classes. Do not use the abstract `AnyInput` base.

| Type | Holds | Typical use |
| --- | --- | --- |
| `StrInput` | A string | Names, messages, paths |
| `IntInput` | An integer | Counts, ports |
| `FloatInput` | A float | Ratios, thresholds |
| `BoolInput` | A boolean | Enable or disable options |
| `PasswordInput` | A hidden string | Passwords, API keys |
| `OptionInput` | One of a list | Predefined choices |
| `TextInput` | Multi-line text, edited in your editor | Commit messages, long prompts |

```python
from zrb import Task, StrInput, IntInput, FloatInput, BoolInput, PasswordInput, OptionInput, cli

task = cli.add_task(
    Task(
        name="create-user",
        input=[
            StrInput(name="username", description="Account username"),
            PasswordInput(name="password", description="User password"),
            IntInput(name="age", description="User age", default=30),
            FloatInput(name="height", description="Height in meters", default=1.75),
            BoolInput(name="is-admin", description="Grant admin rights?", default=False),
            OptionInput(
                name="role",
                description="Primary system role",
                options=["viewer", "editor", "owner"],
                default="viewer",
            ),
        ],
        action=lambda ctx: ctx.print(f"Creating user {ctx.input.username}..."),
    )
)
```

## How does `BoolInput` read the command line?

| To set | Command | Result |
| --- | --- | --- |
| `True` | `zrb create-user --username alice --is-admin` | The flag alone means `True` |
| `False` | `zrb create-user --username alice --is-admin false` | An explicit value is required |

The `--no-<flag>` form is not supported. Use `--flag false`.

## What does every input accept?

Every input takes `name` (required) plus the parameters below.

| Parameter | Meaning |
| --- | --- |
| `description` | Help text shown by `--help`. The name when unset |
| `prompt` | Text of the interactive prompt. The name when unset |
| `default` | Value used when none is given: a literal, a `Tpl`, or a callable taking `ctx` |
| `allow_empty` | Whether an empty answer is accepted. Default `False`: the prompt repeats until something is entered |
| `allow_positional_parsing` | Whether the value may be given as a bare positional argument. Default `True` |
| `always_prompt` | Whether to prompt even when a default exists. Default `True`; set `False` for inputs whose default is nearly always right |

Type-specific extras:

| Type | Extra parameters |
| --- | --- |
| `OptionInput` | `options`, the allowed values |
| `TextInput` | `editor`, `extension`, `comment_start`, `comment_end` |

## How do I edit a long value in my editor?

`TextInput` opens a temporary file in `editor` (default `ZRB_EDITOR`; when neither is set it prompts inline). `extension` names the temporary file, which drives syntax highlighting. The prompt is written at the top of the file as a comment, using `comment_start` and `comment_end`, which are inferred from `extension` (`# ` for `.py`, `.rb` and `.sh`, `<!-- ... -->` for `.md` and `.html`, `//` otherwise) unless you give them. The prompt line is removed from the value you save.

```python
from zrb import CmdTask, TextInput, Tpl, cli

cli.add_task(
    CmdTask(
        name="commit",
        input=TextInput("message", prompt="Commit message", extension=".md"),
        cmd=Tpl("git commit -m '{ctx.input.message}'"),
    )
)
```

## How do I write my own input type?

Subclass `BaseInput` (`from zrb import BaseInput`). Every value arrives as a string. Override `_parse_str_value(str_value)` to convert it, raising `ValueError` to reject it, and `_expected_value_description()` to name what is accepted in the error message.

```python
from zrb import BaseInput


class PortInput(BaseInput):
    def _parse_str_value(self, str_value: str) -> int:
        port = int(str_value)
        if not 0 < port < 65536:
            raise ValueError(str_value)
        return port

    def _expected_value_description(self) -> str:
        return "a port number between 1 and 65535"
```

Use it like any other input: `input=PortInput(name="port", default="8080")`.

## Related

- [Environments](environments.md) — the other parameter object: configuration a task reads rather than values that change per run
- [Defining tasks](defining-tasks.md) — the `input` parameter among the others
- [Context and XCom](context-and-xcom.md) — `ctx.input` and how `Tpl` reads it
- [Dependencies and flow](dependencies-and-flow.md) — how inputs flow along `upstream` edges, and `run(kwargs=...)`
- [Triggers and schedulers](triggers-and-schedulers.md) — a `Callback` fills a task's inputs from an event
- [Web UI](../operations/web-ui.md) — inputs rendered as form fields
- [Examples: basic-task](../../examples/basic-task/README.md) — inputs with defaults, runnable
- [CI/CD](../operations/ci-cd.md) — run zrb tasks in a pipeline
- [CLI and groups](cli-and-groups.md) — organize tasks as commands
- [File operations](file-operations.md) — generate files from templates and sync them

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > Inputs
