#!/usr/bin/env bash
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/../beamer-paths.sh"

if [[ ! -d /Volumes/Builds ]]; then
    echo 'SKIP: /Volumes/Builds is not mounted on this test host' >&2
    exit 77
fi

unset LIMA_HOME
beamer_init_paths
[[ "$LIMA_HOME" == /Volumes/Builds/lima ]]
[[ "$BEAMER_WORKTREE_ROOT" == /Volumes/Builds/beamer ]]
beamer_report_paths

LIMA_HOME=/tmp/existing-lima-home
beamer_init_paths
[[ "$LIMA_HOME" == /tmp/existing-lima-home ]]
[[ "$BEAMER_WORKTREE_ROOT" == /Volumes/Builds/beamer ]]
beamer_report_paths

error=$(beamer_init_paths /definitely-unmounted-builds 2>&1 && exit 1 || true)
[[ "$error" == *'is not mounted; refusing to use Lima defaults on the internal disk'* ]]
printf '%s\n' "$error"
