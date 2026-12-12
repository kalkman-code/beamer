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
