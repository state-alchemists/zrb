#!/bin/bash

if [ -n "$PREFIX" ] && [ "$PREFIX" = "/data/data/com.termux/files/usr" ]
then
    _IS_TERMUX=1
else
    _IS_TERMUX=0
fi


log_info() {
    echo -e "🤖 \e[0;33m${1}\e[0;0m"
}


command_exists() {
    command -v "$1" &> /dev/null
}


poetry_reads_the_project() {
    # The package's name, version, description and authors live in `[project]`, which is PEP 621 and
    # which only Poetry 2 reads: a 1.x looks for them in `[tool.poetry]`, where this project keeps its
    # exclusions and nothing else, and refuses to install anything -- naming four fields the file does
    # have. That is what a VM printed on 2026-12-01, having carried a Poetry 1.8 since before the move.
    # A missing poetry answers no as well, so one place covers both.
    poetry --version 2>/dev/null | grep -q 'version 2\.'
}


init() {
    export PROJECT_DIR=$(pwd)
    export ZRB_INIT_SCRIPTS=""
    export ZRB_INIT_MODULES=""
    log_info "Setting project directory to ${PROJECT_DIR}"
    if [ ! -d "${PROJECT_DIR}/.venv" ]
    then
        log_info 'Creating virtual environment'
        python -m venv "${PROJECT_DIR}/.venv"
    fi
    log_info 'Activating virtual environment'
    source "${PROJECT_DIR}/.venv/bin/activate"
    # After the activation, so that a poetry this installs is the one every later command finds: a
    # machine whose own poetry is a 1.x would otherwise shadow it, and a read-only interpreter that
    # refuses `pip install` (PEP 668) is not asked at all.
    if ! poetry_reads_the_project
    then
        log_info 'Install poetry 2, which is what this project needs'
        pip install --upgrade pip setuptools
        pip install --upgrade "poetry>=2.2,<3"
    fi
}


reload() {

    if [ ! -f "${PROJECT_DIR}/.env" ]
    then
        log_info 'Creating project configuration (.env)'
        cp "${PROJECT_DIR}/template.env" "${PROJECT_DIR}/.env"
    fi

    log_info 'Loading project configuration (.env)'
    source "${PROJECT_DIR}/.env"

    if [ "$_IS_TERMUX" = "1" ]
    then
        log_info 'Updating Build Flags'
        _OLD_CFLAGS="$CFLAGS"
        _OLD_LDFLAGS="$LDFLAGS"
        CFLAGS+=" -U__ANDROID_API__ -D__ANDROID_API__=30 -include unistd.h -Wno-incompatible-function-pointer-types"
        LDFLAGS+=" -llog"
        # export CFLAGS="$_OLD_CFLAGS -Wno-incompatible-function-pointer-types" # ruamel.yaml need this.
    fi

    log_info 'Generating README.pypi.md (Poetry reads it as the package readme)'
    python "${PROJECT_DIR}/scripts/build_pypi_readme.py"

    log_info 'Install'
    # Only re-lock when pyproject.toml drifted from poetry.lock; the bare
    # `poetry lock` re-resolves the whole graph from PyPI (slow) even when the
    # lock is already consistent, and project.sh is sourced on every shell.
    poetry check --lock >/dev/null 2>&1 || poetry lock
    poetry install --all-extras

    if [ "$_IS_TERMUX" = "1" ]
    then
        log_info 'Restoring Build Flags'
        export CFLAGS="$_OLD_CFLAGS"
        export LDFLAGS="$_OLD_LDFLAGS"
    fi

    if command -v ps >/dev/null 2>&1; then
        case $(ps -p $$ | awk 'NR==2 {print $4}') in
        *zsh)
            log_info "Setting up shell completion for zsh"
            source <(zrb shell autocomplete zsh)
            ;;
        *bash)
            log_info "Setting up shell completion for bash"
            source <(zrb shell autocomplete bash)
            ;;
        esac
    fi
}

init
reload
log_info 'Happy Coding :)'
