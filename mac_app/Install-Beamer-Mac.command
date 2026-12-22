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
if [ ! -d "$APP_SOURCE" ] && [ -d "$SCRIPT_DIR/dist/Beamer Dev.app" ]; then
    echo "Refusing to install a non-Developer-ID dev build (Beamer Dev / uk.co.kalkman.beamer.dev) to $DEST_APP." >&2
    exit 1
fi
[ -d "$APP_SOURCE" ] || { echo "Built app not found at $APP_SOURCE" >&2; exit 1; }
BUNDLE_ID="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP_SOURCE/Contents/Info.plist")"
if [ "$BUNDLE_ID" != uk.co.kalkman.beamer ]; then
    echo "Refusing to install bundle id '$BUNDLE_ID' to $DEST_APP (expected uk.co.kalkman.beamer)." >&2
    exit 1
fi
xattr -cr "$APP_SOURCE"
SIGN_DETAILS="$(codesign -dvv "$APP_SOURCE" 2>&1)" || { echo "Unable to inspect signature on $APP_SOURCE" >&2; exit 1; }
SIGN_AUTHORITY="$(printf '%s\n' "$SIGN_DETAILS" | sed -n 's/^Authority=//p' | head -n 1)"
SIGN_TEAM="$(printf '%s\n' "$SIGN_DETAILS" | sed -n 's/^TeamIdentifier=//p' | head -n 1)"
if printf '%s\n' "$SIGN_DETAILS" | grep -Fxq 'Signature=adhoc' \
    || ! [[ "$SIGN_AUTHORITY" = 'Developer ID Application: '?* ]] \
    || [ -z "$SIGN_TEAM" ] || [ "$SIGN_TEAM" = 'not set' ]; then
    echo "Refusing to install a non-Developer-ID build to $DEST_APP under uk.co.kalkman.beamer (Authority: ${SIGN_AUTHORITY:-none})." >&2
    exit 1
fi
killall Beamer 2>/dev/null || true

bash "$SCRIPT_DIR/../tools/replace_mac_app.sh" "$APP_SOURCE" "$DEST_APP"

echo "Beamer is installed at $DEST_APP"
echo "Signed with Developer ID, so Accessibility and Input Monitoring carry over. Grant them inside the app only if it asks."
read -r -p "Press Return to close" || true
