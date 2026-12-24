#!/bin/bash
# Ad-hoc pre-sign of an unsigned Beamer.app (from build_dmg.sh --unsigned-app-only) that puts the
# release entitlements where sign_app.sh puts them, so the Developer ID signing step
# can preserve them when it re-signs the app:
#   - Contents/MacOS/python and the app itself carry mac_app/entitlements.plist;
#   - Contents/MacOS/beamer-audio carries the bundle identifier and microphone entitlement;
#   - every other Mach-O is signed plain, inside out, then Python.framework, BeamerFinder.app, the app.
# Ad hoc only (--sign -, no timestamp): this never uses a signing identity and never notarises.
# It is the release route's step between the unsigned build and sign.sh; see build_dmg.sh's header.
#
# Usage: mac_app/presign_entitlements.sh <Beamer.app>
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENT="$SCRIPT_DIR/entitlements.plist"
AUDIO_ENT="$SCRIPT_DIR/dmg/audio.entitlements.plist"
BUNDLE_ID=uk.co.kalkman.beamer
APP="${1:?usage: presign_entitlements.sh <Beamer.app>}"
APP="$(cd "$APP" && pwd)"
for plist in "$ENT" "$AUDIO_ENT"; do
    [ "$(/usr/libexec/PlistBuddy -c 'Print :com.apple.security.device.audio-input' "$plist")" = true ] \
        || { echo "missing microphone entitlement in $plist" >&2; exit 1; }
done
[ -x "$APP/Contents/MacOS/python" ] && [ -x "$APP/Contents/MacOS/Beamer" ] || { echo "not a Beamer.app: $APP" >&2; exit 1; }
id="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Contents/Info.plist")"
[ "$id" = "$BUNDLE_ID" ] || { echo "bundle identifier is $id, not $BUNDLE_ID" >&2; exit 1; }
if grep -q '^Authority=' <<<"$(codesign -dvv "$APP" 2>&1 || true)"; then
    echo "refusing: $APP already carries an identity signature; pre-sign only an unsigned build" >&2
    exit 1
fi

RUN_FOLDER="$SCRIPT_DIR/../tools/run_folder.sh"
RUN_DIR="$(/bin/bash "$RUN_FOLDER" presign)"
finish() {
    local status=$?
    trap - EXIT
    /bin/bash "$RUN_FOLDER" --finish "$RUN_DIR" "$status"
    exit "$status"
}
trap finish EXIT
LIST="$RUN_DIR/file-types"
find "$APP/Contents" -type f -print0 | xargs -0 file -E -r -0 -0 -- > "$LIST"
n=0
while IFS= read -r -d '' binary && IFS= read -r -d '' kind; do
    [[ "$kind" = Mach-O* ]] && [ "$binary" != "$APP/Contents/MacOS/Beamer" ] || continue
    entitle=()
    [ "$binary" = "$APP/Contents/MacOS/python" ] && entitle=(--entitlements "$ENT")
    [ "$binary" = "$APP/Contents/MacOS/beamer-audio" ] && entitle=(--identifier "$BUNDLE_ID" --entitlements "$AUDIO_ENT")
    codesign --force --sign - --options runtime --timestamp=none ${entitle[@]+"${entitle[@]}"} "$binary"
    n=$((n+1))
done < "$LIST"
echo "nested Mach-O signed ad hoc: $n"
codesign --force --sign - --options runtime --timestamp=none "$APP/Contents/Frameworks/Python.framework/Versions/"[0-9]*
codesign --force --sign - --options runtime --timestamp=none "$APP/Contents/MacOS/BeamerFinder.app"
codesign --force --sign - --options runtime --timestamp=none --entitlements "$ENT" --identifier "$BUNDLE_ID" "$APP"
codesign --verify --deep --strict "$APP"
# Confirm the microphone entitlement and bundle identifier that sign.sh must preserve
# (--preserve-metadata=entitlements,identifier).
for target in "$APP" "$APP/Contents/MacOS/python" "$APP/Contents/MacOS/beamer-audio"; do
    [ -e "$target" ] || continue
    grep -Fq '<key>com.apple.security.device.audio-input</key>' <<<"$(codesign -d --entitlements - --xml "$target" 2>/dev/null || true)" \
        || { echo "no microphone entitlement on $target" >&2; exit 1; }
done
if [ -e "$APP/Contents/MacOS/beamer-audio" ]; then
    audio_id="$(codesign -dv "$APP/Contents/MacOS/beamer-audio" 2>&1 | sed -n 's/^Identifier=//p')"
    [ "$audio_id" = "$BUNDLE_ID" ] || { echo "beamer-audio identifier is $audio_id, not $BUNDLE_ID" >&2; exit 1; }
fi
echo "PRESIGNED $APP (ad hoc, release entitlements in place); next: sign.sh $APP"
