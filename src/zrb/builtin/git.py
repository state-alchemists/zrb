"""Tasks for the everyday git verbs: diff, commit, pull, push and branch pruning.

Each collects its inputs, calls one function in `zrb.git.commands` and reports
what changed. Subtrees are `git_subtree`'s and changelogs are `changelog`'s."""

from zrb.builtin.group import git_branch_group, git_group
from zrb.config.env_field import comma_list
from zrb.context.any_context import AnyContext
from zrb.git.commands import (
    add,
    commit,
    delete_branch,
    get_branches,
    get_current_branch,
    get_diff,
    get_repo_dir,
    get_worktrees,
    is_branch_merged,
    pull,
    push,
    remove_worktree,
)
from zrb.input.bool_input import BoolInput
from zrb.input.str_input import StrInput
from zrb.task.make_task import make_task
from zrb.util.cli.style import (
    stylize_green,
    stylize_muted,
    stylize_red,
    stylize_warning,
    stylize_yellow,
)


@make_task(
    name="get-git-diff",
    input=[
        StrInput(
            name="source",
            description="Source branch/tag/commit",
            prompt="Source branch/tag/commit",
            default="main",
        ),
        StrInput(
            name="current",
            description="Current branch/tag/commit",
            prompt="Current branch/tag/commit",
            default="HEAD",
        ),
        BoolInput(
            name="created",
            description="Include created files",
            prompt="Include created files",
            default=True,
        ),
        BoolInput(
            name="removed",
            description="Include removed files",
            prompt="Include removed files",
            default=True,
        ),
        BoolInput(
            name="updated",
            description="Include updated files",
            prompt="Include updated files",
            default=True,
        ),
    ],
    description="🔍 Get modified files",
    group=git_group,
    alias="diff",
)
async def get_git_diff(ctx: AnyContext) -> str:
    ctx.print(stylize_muted("Get directory"))
    repo_dir = await get_repo_dir(print_method=ctx.print)
    diff = await get_diff(
        repo_dir, ctx.input.source, ctx.input.current, print_method=ctx.print
    )
    result = []
    decorated = []
    if ctx.input.created and diff.created:
        decorated += [stylize_green(f"++ {name}") for name in diff.created]
        result += diff.created
    if ctx.input.updated and diff.updated:
        decorated += [stylize_yellow(f"+- {name}") for name in diff.updated]
        result += diff.updated
    if ctx.input.removed and diff.removed:
        decorated += [stylize_red(f"-- {name}") for name in diff.removed]
        result += diff.removed
    if len(decorated) > 0:
        decorated = [""] + decorated + [""]
    ctx.print(
        "\n" + "\n".join((f"    {decorated_line}" for decorated_line in decorated))
    )
    return "\n".join(result)


@make_task(
    name="prune-local-git-branches",
    input=StrInput(
        name="preserved-branch",
        description="Branches to be preserved",
        prompt="Branches to be preserved, comma separated",
        default="master,main,dev,develop",
    ),
    description="🧹 Prune local branches",
    group=git_branch_group,
    alias="prune",
)
async def prune_local_branches(ctx: AnyContext) -> None:
    ctx.print(stylize_muted("Get directory"))
    repo_dir = await get_repo_dir(print_method=ctx.print)
    ctx.print(stylize_muted("Get existing branches"))
    branches = await get_branches(repo_dir, print_method=ctx.print)
    ctx.print(stylize_muted("Get current branch"))
    current_branch = await get_current_branch(repo_dir, print_method=ctx.print)
    ctx.print(stylize_muted("Get existing worktrees"))
    worktrees = await get_worktrees(repo_dir, print_method=ctx.print)
    preserved_branches = comma_list(ctx.input.preserved_branch)
    for branch in branches:
        if branch == current_branch or branch in preserved_branches:
            continue
        ctx.print(stylize_muted(f"Checking if branch is merged to HEAD: {branch}"))
        is_merged = await is_branch_merged(repo_dir, branch, print_method=ctx.print)
        if not is_merged:
            ctx.print(stylize_warning(f"Skipping non-merged branch: {branch}"))
            continue
        try:
            for worktree_path in worktrees.get(branch, []):
                ctx.print(stylize_muted(f"Removing worktree: {worktree_path}"))
                await remove_worktree(repo_dir, worktree_path, print_method=ctx.print)
            ctx.print(stylize_muted(f"Removing local branch: {branch}"))
            await delete_branch(repo_dir, branch, print_method=ctx.print)
        except Exception as e:
            ctx.log_error(e)


@make_task(
    name="git-commit",
    input=StrInput(
        name="message",
        description="Commit message",
        prompt="Commit message",
        default="Add feature/fix bug",
    ),
    description="📝 Commit changes",
    group=git_group,
    alias="commit",
)
async def git_commit(ctx: AnyContext) -> None:
    ctx.print(stylize_muted("Get directory"))
    repo_dir = await get_repo_dir(print_method=ctx.print)
    ctx.print(stylize_muted("Add changes to staging"))
    await add(repo_dir, print_method=ctx.print)
    ctx.print(stylize_muted("Commit changes"))
    await commit(repo_dir, ctx.input.message, print_method=ctx.print)


@make_task(
    name="git-pull",
    description="📥 Pull changes from remote repository",
    input=StrInput(
        name="remote",
        description="Remote name",
        prompt="Remote name",
        default="origin",
    ),
    upstream=git_commit,
    group=git_group,
    alias="pull",
)
async def git_pull(ctx: AnyContext) -> None:
    ctx.print(stylize_muted("Get directory"))
    repo_dir = await get_repo_dir(print_method=ctx.print)
    ctx.print(stylize_muted("Get current branch"))
    current_branch = await get_current_branch(repo_dir, print_method=ctx.print)
    remote = ctx.input.remote
    ctx.print(stylize_muted(f"Pulling from {remote}/{current_branch}"))
    await pull(repo_dir, remote, current_branch, print_method=ctx.print)


@make_task(
    name="git-push",
    description="📤 Push changes to remote repository",
    input=StrInput(
        name="remote",
        description="Remote name",
        prompt="Remote name",
        default="origin",
    ),
    upstream=git_commit,
    group=git_group,
    alias="push",
)
async def git_push(ctx: AnyContext) -> None:
    repo_dir = await get_repo_dir(print_method=ctx.print)
    ctx.print(stylize_muted("Get current branch"))
    current_branch = await get_current_branch(repo_dir, print_method=ctx.print)
    remote = ctx.input.remote
    ctx.print(stylize_muted(f"Pushing to {remote}/{current_branch}"))
    await push(repo_dir, remote, current_branch, print_method=ctx.print)
