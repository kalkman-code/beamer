#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
fixture="$repo_root/build/headless2-linux-viewer/headless-viewer-linux-fixture"

if [[ ! -x "$fixture" ]]; then
  printf 'Build the Linux viewer first with tools/headless2/build_linux_viewer.sh\n' >&2
  exit 2
fi

QT_QPA_PLATFORM=wayland "$fixture"
