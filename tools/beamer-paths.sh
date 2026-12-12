#!/usr/bin/env bash

beamer_init_paths() {
    local builds_root=${1:-/Volumes/Builds}
    local volume_device parent_device
    volume_device=$(stat -f '%d' "$builds_root" 2>/dev/null || true)
    parent_device=$(stat -f '%d' "$(dirname "$builds_root")" 2>/dev/null || true)
    if [[ ! -d "$builds_root" || -z "$volume_device" || "$volume_device" == "$parent_device" ]]; then
        printf 'ERROR: %s is not mounted; refusing to use Lima defaults on the internal disk\n' "$builds_root" >&2
        return 2
    fi
    export LIMA_HOME="${LIMA_HOME:-$builds_root/lima}"
    export BEAMER_WORKTREE_ROOT="$builds_root/beamer"
}

beamer_report_paths() {
    printf 'LIMA_HOME=%s\nBEAMER_WORKTREE_ROOT=%s\n' "$LIMA_HOME" "$BEAMER_WORKTREE_ROOT"
}
