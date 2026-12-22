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
codesign --verify --deep --strict "$source_app"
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
lock="$parent/.Beamer-update.lock"
mkdir "$lock"
trap 'rmdir "$lock"' EXIT
if [ -n "$expected_previous_source" ]; then
    test "$(cat "$destination/Contents/Resources/SOURCE_SHA")" = "$expected_previous_source"
fi
if [ -n "$expected_candidate_build" ]; then
    test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$source_app/Contents/Info.plist")" = "$expected_candidate_build"
    test "$expected_candidate_build" -gt "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$destination/Contents/Info.plist")"
fi
work="$(mktemp -d "$parent/.Beamer-update.XXXXXX")"
mkdir "$work/payload.noindex"
staged="$work/payload.noindex/Beamer.app"
previous="$work/payload.noindex/previous.app"
committed=0
placed=0
cleanup() {
    result=$?
    trap - EXIT
    if [ "$committed" -eq 0 ] && [ "$placed" -eq 1 ]; then
        rm -rf "${destination:?}"
    fi
    if [ "$committed" -eq 0 ] && [ -d "$previous" ]; then
        if ! mv "$previous" "$destination"; then
            echo "Could not restore Beamer; recovery copy retained at $previous" >&2
            rmdir "$lock"
            exit 1
        fi
    fi
    rm -rf "${work:?}"
    rmdir "$lock"
    exit "$result"
}
trap cleanup EXIT
ditto "$source_app" "$staged"
codesign --verify --deep --strict "$staged"
if [ -e "$destination" ]; then
    test -d "$destination"
    test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$destination/Contents/Info.plist")" = uk.co.kalkman.beamer
    mv "$destination" "$previous"
fi
mv "$staged" "$destination"
placed=1
codesign --verify --deep --strict "$destination"
committed=1
