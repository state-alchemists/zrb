🔖 [Documentation Home](../README.md) > [Tasks](README.md) > CLI and Groups

# CLI and Groups

Every task you register is also a CLI command, so a pipeline doubles as a command-line application for your team. This page covers the `cli` root, how to organize commands into groups, and how to rename, override or remove them.

## Table of Contents

- [How does a task become a command?](#how-does-a-task-become-a-command)
- [How do I organize commands into groups?](#how-do-i-organize-commands-into-groups)
- [How do I give a command another name?](#how-do-i-give-a-command-another-name)
- [How do I override a built-in task?](#how-do-i-override-a-built-in-task)
- [How do I remove a task or a group?](#how-do-i-remove-a-task-or-a-group)
- [Quick reference](#quick-reference)
- [Related](#related)

## How does a task become a command?

The `cli` object (`from zrb import cli`) is the root group. Typing `zrb` runs it, and every task added to it becomes a command.

```python
from zrb import cli, CmdTask

cli.add_task(
    CmdTask(name="deploy_app", cmd="echo 'Deploying!'")
)
```

```bash
zrb deploy_app
```

The task's `name` is the command token, verbatim. zrb does not convert `snake_case` to `kebab-case`, so the task above is `zrb deploy_app`, not `zrb deploy-app`. Name the task in kebab-case if you want a kebab-case command.

## How do I organize commands into groups?

A `Group` is a sub-command namespace, like `git` in `git commit` and `git push`. Use groups when fifty commands at the root become hard to scan.

```python
from zrb import cli, Group, CmdTask

# Create a group and add it to the root CLI
docker_group = cli.add_group(Group(name="docker", description="Manage containers"))

# Add tasks to the group
docker_group.add_task(CmdTask(name="build", cmd="docker build ."))
docker_group.add_task(CmdTask(name="run", cmd="docker run my-app"))
```

```bash
zrb docker build
zrb docker run
```

Groups nest without limit. A group may hold another group:

```python
from zrb import cli, Group, CmdTask

cloud_group = cli.add_group(Group(name="cloud"))
aws_group = cloud_group.add_group(Group(name="aws"))

aws_group.add_task(CmdTask(name="deploy", cmd="aws s3 sync ..."))
```

This one runs as `zrb cloud aws deploy`. The runnable version is [examples/task-groups](../../examples/task-groups/README.md).

**Group options**

- **String shorthand.** `cli.add_group("cloud")` is the same as `cli.add_group(Group("cloud"))`. Either form returns the registered group.
- **Constructor.** `Group(name, description=None, banner=None)`. The `banner` is text printed above the group's help listing, shown by `zrb cloud` with no task.
- **Lookup.** `group.get_task_by_alias("deploy")` and `group.get_group_by_alias("aws")` return the registered object, or `None`. They match aliases only, not names.

## How do I give a command another name?

Pass `alias` when you add a task or a group. Use it when the command should differ from the Python object name, or to offer more than one name.

```python
from zrb import cli, CmdTask

task = CmdTask(name="remove-all-containers", cmd="docker rm -f $(docker ps -aq)")

cli.add_task(task, alias="rm-all")
```

```bash
zrb rm-all
```

The alias replaces the task's name in that group, so `zrb remove-all-containers` no longer resolves. To keep both, register the task twice:

```python
cli.add_task(task)
cli.add_task(task, alias="rm-all")
```

## How do I override a built-in task?

Register a different task under a name or alias already in use in the same group, and it replaces the first. This is how a project shadows a built-in task. Two of your own tasks colliding this way is reported as a warning at startup, since it is usually a mistake. The list of built-ins is in [Built-in tasks](builtin-tasks.md).

## How do I remove a task or a group?

Remove what a parent directory's `zrb_init.py` added, if you do not want it in this project.

```python
from zrb import cli

# Removing a name that does not exist raises ValueError
cli.remove_task("legacy-deploy")
cli.remove_group("old-tools")
```

`remove_task` and `remove_group` accept the object itself, an alias, or a name. A string is matched against aliases first, then names.

## Quick reference

| Operation | Code |
| --- | --- |
| Add a task to the root | `cli.add_task(task)` |
| Create a group | `cli.add_group(Group(name="name"))` |
| Add a task to a group | `group.add_task(task)` |
| Add a task with an alias | `cli.add_task(task, alias="short")` |
| Remove a task | `cli.remove_task("task-name")` |
| Remove a group | `cli.remove_group("group-name")` |

## Related

- [Defining tasks](defining-tasks.md) — where `zrb_init.py` files load from, and the `group` and `alias` parameters of `@make_task`
- [Built-in tasks](builtin-tasks.md) — the groups zrb registers for you, and how to re-group them
- [Inputs](inputs.md) — the flags and positional arguments a command accepts
- [Tasks section index](README.md) — every page of this section
- [Examples: task-groups](../../examples/task-groups/README.md) — nested groups, runnable
- [White-labeling](../operations/white-labeling.md) — ship your tasks under your own command name

---

🔖 [Documentation Home](../README.md) > [Tasks](README.md) > CLI and Groups
