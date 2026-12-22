#!/usr/bin/env bash
set -euo pipefail
backup=${1:?backup directory from rc_install_mac.sh}
build=${2:?expected backup build number}
support="$HOME/Library/Application Support/Beamer"
test -d "$backup/support"
test ! -e "$backup/removed.app"
test ! -e "$backup/support-after"
restored="$backup/support-restoring"
test ! -e "$restored"
unpacked_created=0
cleanup() {
    result=$?
    trap - EXIT
    if [ -d "$restored" ]; then rm -rf "${restored:?}"; fi
    if [ "$unpacked_created" -eq 1 ]; then rm -rf "${unpacked:?}"; fi
    exit "$result"
}
trap cleanup EXIT
candidate="$backup/Beamer.app"
if [ -f "$backup/Beamer.zip" ]; then
    unpacked="$backup/restore.noindex"
    test ! -e "$unpacked"
    mkdir -m 700 "$unpacked"
    unpacked_created=1
    ditto -x -k "$backup/Beamer.zip" "$unpacked"
    candidate="$unpacked/Beamer.app"
fi
test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$candidate/Contents/Info.plist")" = "$build"
codesign --verify --deep --strict "$candidate"
if [ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$candidate/Contents/Info.plist")" = uk.co.kalkman.beamer ]; then
    cand_sign="$(codesign -dvv "$candidate" 2>&1)"
    cand_auth="$(printf '%s\n' "$cand_sign" | sed -n 's/^Authority=//p' | head -n 1)"
    cand_team="$(printf '%s\n' "$cand_sign" | sed -n 's/^TeamIdentifier=//p' | head -n 1)"
    if printf '%s\n' "$cand_sign" | grep -Fxq 'Signature=adhoc' \
        || ! [[ "$cand_auth" = 'Developer ID Application: '?* ]] \
        || [ -z "$cand_team" ] || [ "$cand_team" = 'not set' ]; then
        echo "Refusing to restore a non-Developer-ID build to /Applications/Beamer.app under uk.co.kalkman.beamer (Authority: ${cand_auth:-none})" >&2
        exit 1
    fi
fi
ditto -c -k --keepParent /Applications/Beamer.app "$backup/removed.zip"
unzip -tq "$backup/removed.zip"
if pgrep -x Beamer >/dev/null; then
    pkill -TERM -x Beamer
    for attempt in 1 2 3 4 5 6 7 8 9 10; do pgrep -x Beamer >/dev/null || break; sleep 1; done
fi
if pgrep -x Beamer >/dev/null; then echo 'Beamer is still running' >&2; exit 1; fi
mkdir -m 700 "$restored"
rsync -a --no-specials --no-devices "$backup/support/" "$restored/"
mv /Applications/Beamer.app "$backup/removed.app"
mv "$candidate" /Applications/Beamer.app || { mv "$backup/removed.app" /Applications/Beamer.app; exit 1; }
if ! mv "$support" "$backup/support-after"; then
    mv /Applications/Beamer.app "$candidate"
    mv "$backup/removed.app" /Applications/Beamer.app
    exit 1
fi
if ! mv "$restored" "$support"; then
    mv "$backup/support-after" "$support"
    mv /Applications/Beamer.app "$candidate"
    mv "$backup/removed.app" /Applications/Beamer.app
    exit 1
fi
codesign --verify --deep --strict /Applications/Beamer.app
rm -rf "${backup:?}/removed.app"
printf 'MAC_ROLLED_BACK build %s; app stopped\n' "$build"
