#!/usr/bin/env bash
set -euo pipefail
dmg=${1:?candidate DMG}
version=${2:?expected version}
build=${3:?expected build number}
backup=${4:?new backup directory}
dmg_sha=${5:?expected DMG SHA256}
owner_pid=${6:-}
owner_birth=${7:-}
test -f "$dmg"
test "$(shasum -a 256 "$dmg" | awk '{print $1}')" = "$dmg_sha"
test ! -e "$backup"
mkdir -m 700 -p "$backup"
mount="$backup/mount.noindex"
stage_dir=/Applications/.Beamer-rc-installing.noindex
staged="$stage_dir/Beamer.app"
replaced="$stage_dir/previous/Beamer.app"
support="$HOME/Library/Application Support/Beamer"
test ! -e "$stage_dir"
mkdir -m 700 "$stage_dir"
mkdir "$mount"
installed=0
cleanup() {
    result=$?
    trap - EXIT
    if [ "$installed" -eq 0 ] && [ -d "$replaced" ]; then
        if [ -e /Applications/Beamer.app ]; then
            mv /Applications/Beamer.app "$staged" || exit "$result"
        fi
        mv "$replaced" /Applications/Beamer.app || exit "$result"
    fi
    hdiutil detach -quiet "$mount" || true
    rm -rf "${stage_dir:?}"
    exit "$result"
}
trap cleanup EXIT
hdiutil attach -quiet -nobrowse -readonly -noautoopen -mountpoint "$mount" "$dmg"
ditto "$mount/Beamer.app" "$staged"
codesign --verify --deep --strict "$staged"
test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$staged/Contents/Info.plist")" = uk.co.kalkman.beamer
staged_sign="$(codesign -dvv "$staged" 2>&1)"
staged_auth="$(printf '%s\n' "$staged_sign" | sed -n 's/^Authority=//p' | head -n 1)"
staged_team="$(printf '%s\n' "$staged_sign" | sed -n 's/^TeamIdentifier=//p' | head -n 1)"
if printf '%s\n' "$staged_sign" | grep -Fxq 'Signature=adhoc' \
    || ! [[ "$staged_auth" = 'Developer ID Application: '?* ]] \
    || [ -z "$staged_team" ] || [ "$staged_team" = 'not set' ]; then
    echo "Refusing to install a non-Developer-ID build to /Applications/Beamer.app under uk.co.kalkman.beamer (Authority: ${staged_auth:-none})" >&2
    exit 1
fi
xcrun stapler validate "$staged"
test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$staged/Contents/Info.plist")" = "$version"
test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$staged/Contents/Info.plist")" = "$build"
codesign --verify --deep --strict /Applications/Beamer.app
# A hidden folder still contains a registerable bundle, including its Finder helper.
# Keep rollback as an archive; only the in-flight atomic replacement may be a loose app.
ditto -c -k --keepParent /Applications/Beamer.app "$backup/Beamer.zip"
unzip -tq "$backup/Beamer.zip"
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
# Beamer.sock is live IPC and cannot be copied by ditto.
rsync -a --no-specials --no-devices "$support/" "$backup/support/"
mkdir "$stage_dir/previous"
mv /Applications/Beamer.app "$replaced"
mv "$staged" /Applications/Beamer.app
codesign --verify --deep --strict /Applications/Beamer.app
xcrun stapler validate /Applications/Beamer.app
installed=1
printf 'MAC_INSTALLED %s build %s; app stopped; backup %s\n' "$version" "$build" "$backup"
