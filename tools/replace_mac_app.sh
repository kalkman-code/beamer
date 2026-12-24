#!/usr/bin/env bash
set -euo pipefail
source_app=${1:?candidate Beamer.app}
destination=${2:?installed Beamer.app}
expected_previous_source=${3:-}
expected_candidate_build=${4:-}
test -d "$source_app"
test ! -L "$source_app"
test ! -L "$destination"
test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$source_app/Contents/Info.plist")" = uk.co.kalkman.beamer
check_app() {
    codesign --verify --deep --strict "$1"
    if [ "${BEAMER_REQUIRE_STAPLE:-0}" = 1 ]; then xcrun stapler validate "$1"; fi
}
check_app "$source_app"
require_developer_id() {
    local app="$1" bundle_id details authority team
    bundle_id="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$app/Contents/Info.plist")"
    [ "$bundle_id" = uk.co.kalkman.beamer ] || return 0
    details="$(codesign -dvv "$app" 2>&1)" || {
        echo "refusing: unable to inspect signature on $app" >&2
        return 1
    }
    if printf '%s\n' "$details" | grep -Fxq 'Signature=adhoc'; then
        echo "refusing: will not install an ad-hoc build under release bundle id uk.co.kalkman.beamer" >&2
        return 1
    fi
    authority="$(printf '%s\n' "$details" | sed -n 's/^Authority=//p' | head -n 1)"
    team="$(printf '%s\n' "$details" | sed -n 's/^TeamIdentifier=//p' | head -n 1)"
    case "$authority" in
        'Developer ID Application: '?*) ;;
        *)
            echo "refusing: will not install a non-Developer-ID build under release bundle id uk.co.kalkman.beamer (Authority: ${authority:-none})" >&2
            return 1
            ;;
    esac
    if [ -z "$team" ] || [ "$team" = 'not set' ]; then
        echo "refusing: will not install a build without a Developer ID TeamIdentifier under uk.co.kalkman.beamer" >&2
        return 1
    fi
}
require_developer_id "$source_app"
parent="$(cd "$(dirname "$destination")" && pwd -P)"
destination="$parent/$(basename "$destination")"
run_folder="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/run_folder.sh"
run="$(/bin/bash "$run_folder" --beside "$parent" replaced)"
lock="$parent/.Beamer-update.lock"
if ! mkdir "$lock"; then
    /bin/bash "$run_folder" --finish "$run" 1
    exit 1
fi
staged="$run/new-build/Beamer.app"
old_builds="$run/old-build"
previous=
placing=0
committed=0
unregister() {
    /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
        -u "$1" 2>/dev/null || true
}
finish() {
    result=$?
    trap - EXIT
    trap '' INT TERM HUP
    if [ "$committed" -eq 0 ]; then
        if [ "$placing" -eq 1 ] && [ -e "$destination" ]; then
            mv "$destination" "$old_builds/rejected" || result=1
        fi
        if [ -n "$previous" ] && [ -d "$previous" ]; then
            if [ -e "$destination" ] || ! mv "$previous" "$destination"; then
                echo "Could not restore Beamer; the old app is at $previous" >&2
                result=1
            fi
        fi
        if [ -d "$staged" ]; then mv "$staged" "$old_builds/unused" || result=1; fi
    fi
    mv "$lock" "$run/lock" || result=1
    /bin/bash "$run_folder" --finish "$run" "$result"
    exit "$result"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
mkdir "$run/new-build" "$old_builds"
if [ -n "$expected_previous_source" ]; then
    test "$(cat "$destination/Contents/Resources/SOURCE_SHA")" = "$expected_previous_source"
fi
if [ -n "$expected_candidate_build" ]; then
    test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$source_app/Contents/Info.plist")" = "$expected_candidate_build"
    test "$expected_candidate_build" -gt "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$destination/Contents/Info.plist")"
fi
ditto "$source_app" "$staged"
check_app "$staged"
require_developer_id "$staged"
if [ -e "$destination" ]; then
    test -d "$destination"
    test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$destination/Contents/Info.plist")" = uk.co.kalkman.beamer
    previous="$old_builds/Beamer-$(TZ=Europe/London date +%d-%m-%Y-%H%M%S)"
    mv "$destination" "$previous"
fi
placing=1
mv "$staged" "$destination"
check_app "$destination"
require_developer_id "$destination"
committed=1
if [ -n "$previous" ]; then
    unregister "$previous"
    echo "The old Beamer is at $previous until the scratch folder is tidied"
fi
