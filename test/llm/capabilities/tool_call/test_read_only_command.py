"""Which `Shell` calls only look: the classifier the batch nudge counts with."""

import pytest

from zrb.llm.capabilities.tool_call.read_only_command import (
    is_read_only_command,
    is_read_only_shell,
)


@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "git log --oneline -5",
        "git diff --stat main...HEAD",
        "git -C /repo show HEAD~1 --stat",
        "git branch -a",
        "git tag -l 'v*'",
        "git stash list",
        "git worktree list",
        "ls -la 2>/dev/null",
        "cat a.txt 2>&1",
        "pwd; ls",
        "cd /repo && git diff | head -50",
        "rg 'a|b' src | wc -l",
        'grep -n "a;b" notes.txt',
        'echo "=== x && y ===" && ls',
        "sed -n '1,20p' file.py",
        "sed -n '/start/,/end/p' f",
        "sed -n -e '1p' -e '$p' f",
        "sed -ne '2,4p' f",
        "sed --expression='s/a/b/g' f",
        "sed 's/a/b/gI;s|c|d|2p' f",
        "sed ':a;N;$!ba;s/\\n/ /g' f",
        "sed -n '1{p;q}' f",
        "sed 'y/abc/xyz/' f",
        "sed '/x/!d' f",
        "sed -n '1~2p' f",
        "find . -name '*.py'",
        "gh pr view 12 --json state",
        "gh api repos/o/r/pulls",
        "gh api -X GET repos/o/r/pulls",
        "cd /repo && ls",
        "cd repo && git status && git log --oneline",
        "date +%Y-%m-%d",
        "date -u",
        "hostname",
        "python --version",
        "uname -a && whoami",
        "echo a\\;b",
        'echo "say \\"hi\\"; ok"',
        "head -5 a.txt | tail -2",
        "sort -r a | uniq -c",
    ],
)
def test_a_command_that_only_reads_is_read_only(command):
    assert is_read_only_command(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m x",
        "git push",
        "git checkout main",
        "git add .",
        "git stash",
        "git stash pop",
        "git remote add origin url",
        "git config user.name x",
        "git branch -D old",
        "git branch newbranch",
        "git tag v1",
        "git tag -a v1 -m x",
        "git log --output=out.txt",
        "git -c core.pager=x log",
        "git",
        "rm -rf build",
        "ls > out.txt",
        "echo hi >> out.txt",
        "cat a | tee b",
        "sed -i 's/a/b/' f",
        "sed --in-place 's/a/b/' f",
        "sed -n 'w out.txt' f",
        "sed -n 's/a/b/w out.txt' f",
        "sed 's/x/y/e' f",
        "sed 's/x/y/ge' f",
        "sed 's|x|y|e' f",
        "sed -n 's/TODO/echo hacked/e' f",
        "sed '1e date' f",
        "sed e f",
        "sed '1!e date' f",
        "sed -n '1p;e date' f",
        "sed '1{e date}' f",
        "sed -e p -e 'e date' f",
        "sed -ne 'e date' f",
        "sed --expression 'e date' f",
        "sed 'r /etc/passwd' f",
        "sed 'R /etc/passwd' f",
        "sed 'W out.txt' f",
        "sed -f script.sed f",
        "sed --file=script.sed f",
        "sed -n -i p f",
        "sed 's/a/b' f",
        "sed",
        "find . -delete",
        "find . -exec rm {} +",
        "sort -o out in",
        "sort -ro out in",
        "sort --output=out in",
        "sort --out out in",
        "uniq in out",
        "rg --pre=cmd x",
        "rg --pre cmd x",
        "file -C x",
        "git diff -o /tmp/x",
        "git diff -o/tmp/x",
        "git diff --output=/tmp/x",
        "git show --output=/tmp/x HEAD",
        "git diff --ext-diff",
        "git -c core.pager=x diff",
        "git grep -O foo",
        "git diff ${X:---output=/tmp/x}",
        "git branch --list -D x",
        "git tag -v v1",
        "git config --get a.b --unset",
        "gh api -XPOST repos/o/r/issues",
        "gh api -ftitle=x repos/o/r/issues",
        "gh api -Fk=v repos/o/r/issues",
        "gh api --method=POST repos/o/r/issues",
        "gh api repos/o/r --input body.json",
        "gh api repos/o/r --field=a=b",
        "gh api repos/o/r --raw-field=a=b",
        "gh pr view 1 --web",
        "gh pr comment 1 -b x",
        "cd",
        "cd \\",
        "ls \\",
        "cd /repo",
        "cd /repo; ls",
        "cd /repo || ls",
        "ls && cd /repo",
        "cd /repo && cd /other && ls",
        "cd /repo && rm x",
        "cd -",
        "cd a b && ls",
        "cd $HOME && ls",
        "date -s '2020-01-01'",
        "date --set=2020-01-01",
        "date 010112002026",
        "hostname newname",
        "hostname -F file",
        "python --version -c 'import os'",
        "find . -fprint out.txt",
        "find . -fprintf out %p",
        "find . -fls out",
        "find . -ok rm {} ;",
        "find . -execdir rm {} +",
        "find . -name x -delete",
        "find . $X",
        "rg x > out.txt",
        "cat a > b",
        "cat a >b",
        "cat a >> b",
        "head -1 a > b",
        "tail f >>g",
        "cat a 1>b",
        "cat a &>b",
        "ls 2>err",
        "ls >/dev/null/x",
        "echo hi > /dev/null > out",
        "tee out",
        "ls | xargs rm",
        "env FOO=1 rm x",
        "env",
        "awk 'BEGIN{system(\"rm x\")}'",
        "awk '{print > \"out\"}' f",
        "sh -c 'rm x'",
        "gh pr merge 1",
        "gh api -X POST repos/o/r/issues",
        "gh api repos/o/r/issues -f title=x",
        "pytest -q",
        "cd repo && pytest",
        "FOO=1 ls",
        "ls &",
        "ls < in",
        "(ls)",
        "ls $(pwd)",
        "ls `pwd`",
        "git diff\nrm x",
        "for d in a b; do ls $d; done",
        "echo 'unterminated",
        "",
        ";",
    ],
)
def test_a_command_that_writes_or_runs_something_is_not_read_only(command):
    assert is_read_only_command(command) is False


def test_an_operator_inside_quotes_is_an_argument_not_a_split():
    assert is_read_only_command("grep 'a && rm x' f") is True
    assert is_read_only_command("grep a f && rm x") is False


def test_one_writing_piece_spoils_the_whole_line():
    assert is_read_only_command("git status && git push") is False
    assert is_read_only_command("ls | xargs rm") is False


def test_a_call_is_judged_by_its_command_and_its_shell():
    assert is_read_only_shell({"command": "git status"}) is True
    assert is_read_only_shell({"command": "git status", "shell": "bash"}) is True
    assert is_read_only_shell({"command": "git push"}) is False
    assert is_read_only_shell({"command": "git status", "shell": "pwsh"}) is False
    assert is_read_only_shell({"command": "git status", "background": True}) is False
    assert (
        is_read_only_shell({"command": "git status", "dangerously_skip_sandbox": True})
        is False
    )
    assert is_read_only_shell({"command": "  "}) is False
    assert is_read_only_shell({}) is False
