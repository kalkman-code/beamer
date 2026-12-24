#!/usr/bin/env bash
# rc_rollback_mac.sh <signed release DMG> <version> <build> <DMG SHA-256> [<owner pid> <owner birth>]
# Installs an earlier signed release over the current one. Settings are left as they are.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
/bin/bash "$here/rc_install_mac.sh" "$@"
printf 'MAC_ROLLED_BACK build %s; app stopped\n' "$3"
