#!/usr/bin/env bash
# rc_install_mac.sh <DMG> <version> <build> <DMG SHA-256> [<owner pid> <owner birth>]
set -euo pipefail
usage='usage: rc_install_mac.sh <DMG> <version> <build> <DMG SHA-256> [<owner pid> <owner birth>]'
dmg=${1:?$usage}
version=${2:?$usage}
build=${3:?$usage}
dmg_sha=${4:?$usage}
owner_pid=${5:-}
owner_birth=${6:-}
[[ "$dmg_sha" =~ ^[0-9a-f]{64}$ ]] || { echo "$usage" >&2; exit 2; }
test -f "$dmg"
test "$(shasum -a 256 "$dmg" | awk '{print $1}')" = "$dmg_sha"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
run="$(/bin/bash "$here/run_folder.sh" --beside /Applications install)"
mount="$(mktemp -d /private/tmp/beamer-mount.XXXXXX)"
mounted=0
finish() {
    result=$?
    trap - EXIT
    if [ "$mounted" -eq 1 ]; then
        hdiutil detach -quiet "$mount" || { echo "Could not detach $mount" >&2; result=1; }
    fi
    /bin/bash "$here/run_folder.sh" --finish "$run" "$result"
    exit "$result"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
hdiutil attach -quiet -nobrowse -readonly -noautoopen -mountpoint "$mount" "$dmg"
mounted=1
candidate="$mount/Beamer.app"
codesign --verify --deep --strict "$candidate"
test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$candidate/Contents/Info.plist")" = uk.co.kalkman.beamer
candidate_sign="$(codesign -dvv "$candidate" 2>&1)"
candidate_auth="$(printf '%s\n' "$candidate_sign" | sed -n 's/^Authority=//p' | head -n 1)"
candidate_team="$(printf '%s\n' "$candidate_sign" | sed -n 's/^TeamIdentifier=//p' | head -n 1)"
if printf '%s\n' "$candidate_sign" | grep -Fxq 'Signature=adhoc' \
    || ! [[ "$candidate_auth" = 'Developer ID Application: '?* ]] \
    || [ -z "$candidate_team" ] || [ "$candidate_team" = 'not set' ]; then
    echo "Refusing to install a non-Developer-ID build to /Applications/Beamer.app under uk.co.kalkman.beamer (Authority: ${candidate_auth:-none})" >&2
    exit 1
fi
xcrun stapler validate "$candidate"
test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$candidate/Contents/Info.plist")" = "$version"
test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$candidate/Contents/Info.plist")" = "$build"
if pgrep -x Beamer >/dev/null; then
    descendant() {
        child=$1
        while [ "$child" -gt 1 ]; do
            [ "$child" = "$owner_pid" ] && return 0
            child=$(ps -p "$child" -o ppid= | tr -d ' ')
            case "$child" in ''|*[!0-9]*) return 1 ;; esac
        done
        return 1
    }
    case "$owner_pid" in ''|*[!0-9]*) echo 'Running Beamer ownership is unknown; leaving it running' >&2; exit 1 ;; esac
    test "$owner_pid" -gt 1
    test -n "$owner_birth"
    test "$(ps -p "$owner_pid" -o lstart= | sed 's/^ *//')" = "$owner_birth"
    descendant "$$" || { echo 'Installer is outside the supplied owner process' >&2; exit 1; }
    running=$(pgrep -x Beamer)
    for target in $running; do
        descendant "$target" || { echo 'Beamer is outside this job; leaving it running' >&2; exit 1; }
    done
    for target in $running; do
        /Applications/Beamer.app/Contents/MacOS/Beamer --quit --quit-pid "$target" || {
            echo 'Installed Beamer did not accept a supported quit request; leaving it running' >&2; exit 1;
        }
    done
    for attempt in 1 2 3 4 5 6 7 8 9 10; do pgrep -x Beamer >/dev/null || break; sleep 1; done
fi
if pgrep -x Beamer >/dev/null; then echo 'Beamer is still running' >&2; exit 1; fi
BEAMER_REQUIRE_STAPLE=1 /bin/bash "$here/replace_mac_app.sh" "$candidate" /Applications/Beamer.app
printf 'MAC_INSTALLED %s build %s; app stopped\n' "$version" "$build"
