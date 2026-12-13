"""The `shell autocomplete bash` task: print bash's completion script.

The script is built from the live CLI tree and the configured root command name
is substituted into it. Nothing is written to disk, so the caller decides where
it goes; the other shells are sibling modules, one each."""

from zrb.builtin.group import shell_autocomplete_group
from zrb.config.config import CFG
from zrb.context.any_context import AnyContext
from zrb.task.make_task import make_task

_COMPLETION_SCRIPT = """
_{command_name}_complete() {
    local cur cmd_input subcmd_output cache_dir cache_file
    local -a subcommands cmd_words

    cur="${COMP_WORDS[COMP_CWORD]}"
    # The words typed so far are data: they are passed to the command as
    # separate arguments and never parsed by the shell again, so a pasted
    # $(...) or backtick in the line being completed does not run on Tab.
    cmd_words=("${COMP_WORDS[@]:0:$COMP_CWORD}")
    cmd_input="{command_name} shell autocomplete subcmd ${cmd_words[*]}"

    # Cache the subcommand list for a minute, keyed by cwd + the command
    # being completed, so repeated Tab presses don't pay a fresh process
    # spawn (and zrb_init.py reload) on every keystroke. Lives under the
    # user's own cache dir (not shared /tmp) -- a world-writable directory
    # with a filename any local user can predict lets another user pre-plant
    # a symlink there and hijack the write.
    cache_dir="${XDG_CACHE_HOME:-$HOME/.cache}/{command_name}"
    mkdir -p "$cache_dir" 2>/dev/null
    chmod 700 "$cache_dir" 2>/dev/null
    cache_file="$cache_dir/autocomplete-cache-$(printf '%s' "$PWD $cmd_input" | tr -c '[:alnum:]' '_')"

    if [ -n "$(find "$cache_file" -mmin -1 2>/dev/null)" ]; then
        subcmd_output=$(cat "$cache_file")
    else
        subcmd_output=$({command_name} shell autocomplete subcmd "${cmd_words[@]}" 2>/dev/null)
        printf '%s' "$subcmd_output" > "$cache_file"
    fi

    IFS=' ' read -r -a subcommands <<< "$subcmd_output"
    COMPREPLY=( $(compgen -W "${subcommands[*]}" -- "$cur") )
}

complete -F _{command_name}_complete {command_name}

"""


@make_task(
    name="make-bash-autocomplete",
    description="🐚 Create Zrb autocomplete script for bash",
    group=shell_autocomplete_group,
    alias="bash",
)
def make_bash_autocomplete(ctx: AnyContext):
    return _COMPLETION_SCRIPT.replace("{command_name}", CFG.ROOT_GROUP_NAME)
