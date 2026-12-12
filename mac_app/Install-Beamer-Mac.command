#!/bin/bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_SOURCE="$SCRIPT_DIR/dist/Beamer.app"
DEST_APP="/Applications/Beamer.app"

cleanup() {
    status=$?
    trap - EXIT
    rm -rf "${SCRIPT_DIR:?}/build" "${SCRIPT_DIR:?}/dist"
    exit "$status"
}
trap cleanup EXIT
trap 'status=$?; echo "Installation failed."; read -r -p "Press Return to close"; exit $status' ERR

"$SCRIPT_DIR/build_dmg.sh"
killall Beamer 2>/dev/null || true

xattr -cr "$APP_SOURCE"
bash "$SCRIPT_DIR/../tools/replace_mac_app.sh" "$APP_SOURCE" "$DEST_APP"

# An ad-hoc build is a different code identity on every build wearing the same bundle id. macOS
# keeps the old grant against the old identity, which is why such a reinstall can sit in the
# Privacy pane with a tick beside it and still receive no events -- the tick belongs to a build
# that no longer exists. Revoking turns that silent failure into a visible prompt.
# The Developer ID signature keeps grants stable across rebuilds. Reset permissions only for
# an install from a build explicitly signed ad hoc.
# Resetting resolves the id through LaunchServices, so it runs after the new bundle is in place,
# and never blocks the install: a first install on a clean machine has nothing to revoke.
BUNDLE_ID="uk.co.kalkman.beamer"
if codesign -dv "$DEST_APP" 2>&1 | grep -q "Signature=adhoc"; then
    for service in Accessibility ListenEvent LocalNetwork; do
        if tccutil reset "$service" "$BUNDLE_ID" >/dev/null 2>&1; then
            echo "Revoked $service"
        else
            echo "Nothing to revoke for $service"
        fi
    done
    REVOKED=1
else
    REVOKED=0
fi

echo "Beamer is installed at $DEST_APP"
if [ "$REVOKED" -eq 1 ]; then
    echo "This build is ad-hoc signed, so its privacy permissions were revoked on install. Grant Accessibility and Input Monitoring again, one at a time, inside the app."
else
    echo "Signed with a stable identity, so Accessibility and Input Monitoring carry over. Grant them inside the app only if it asks."
fi
read -r -p "Press Return to close" || true
