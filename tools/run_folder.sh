#!/usr/bin/env bash
# run_folder.sh [--beside <path>] <label> [<fallback root>]   make a new run folder and print its path
# run_folder.sh --finish <run folder> <exit status>           record how the run ended
#
# The folder is <root>/DD-MM-YYYY-beamer-<label>-XXXXXX. The root is BEAMER_RUN_ROOT, then the
# house scratch folder, then the fallback root, then TMPDIR. --beside requires the root to be on
# the same volume as <path>.
set -euo pipefail

usage() {
    echo 'usage: run_folder.sh [--beside <path>] <label> [<fallback root>] | --finish <run folder> <exit status>' >&2
    exit 2
}

if [ "${1:-}" = --finish ]; then
    [ "$#" -eq 3 ] && [ -d "$2" ] && [[ "$3" =~ ^[0-9]+$ ]] || usage
    if [ "$3" -eq 0 ]; then state=DONE; else state="FAILED exit $3"; fi
    printf '%s\n' "$state" > "$2/job-status.md"
    exit 0
fi

beside=
if [ "${1:-}" = --beside ]; then
    [ "$#" -ge 3 ] || usage
    beside="$2"
    shift 2
fi
[ "$#" -ge 1 ] && [ "$#" -le 2 ] && [[ "$1" =~ ^[a-z0-9-]+$ ]] || usage
label="$1"
fallback="${2:-}"

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="${BEAMER_RUN_ROOT:-}"
if [ -z "$root" ] && [ -f "$here/../docs/release/run-root.sh" ]; then
    root="$(/bin/bash "$here/../docs/release/run-root.sh")"
fi
root="${root:-${fallback:-${TMPDIR:-/private/tmp}}}"
mkdir -p "$root"
root="$(cd "$root" && pwd -P)"
if [ -n "$beside" ] && [ "$(stat -f %d "$root")" != "$(stat -f %d "$beside")" ]; then
    echo "$root is not on the same volume as $beside; set BEAMER_RUN_ROOT to a folder that is" >&2
    exit 1
fi
mktemp -d "${root%/}/$(TZ=Europe/London date +%d-%m-%Y)-beamer-$label-XXXXXX"
