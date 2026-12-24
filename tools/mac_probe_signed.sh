#!/bin/bash
# Release qualification of a Developer-ID-signed Beamer.app, for the route where sign.sh signs (G10).
# Runs the gates build_dmg.sh --release runs, on both slices: runtime_probe, bundle_import_probe and
# the 600-second mac_link_probe, arm64 natively and x86_64 under Rosetta. Exactly as build_dmg.sh's
# run_probe: library validation is checked first (python and Python.framework, beamer-audio and
# libopus, same Team ID), the probe runs under env -i with a synthetic HOME, and DiagnosticReports
# attributable to the bundle must be unchanged afterwards.
#
# The x86_64 runs use a ditto copy of the signed app in a temporary folder, so the signature under
# test is the real one. The copy is started only as `arch -x86_64 .../python`, never through Launch
# Services, and is unregistered and renamed afterwards, so Rosetta never marks the user's Beamer.
#
# Usage: tools/mac_probe_signed.sh <Beamer.app> [--source-root <dir>] [--arch arm64|x86_64|both] [--link-seconds N] [--update-manifest] [--manifest <path>] [--changelog <path>]
#   --source-root  the source tree the app was built from (default: this checkout); bundle_import_probe
#                  compares the bundle's modules with it, so it must be the build SHA.
#   --link-seconds defaults to 600, as build_dmg.sh; a shorter run does not qualify a release.
#   --update-manifest intentionally updates mac_app/identity-manifest.json (requires a CHANGELOG re-prompt line).
# Prints MAC SIGNED PROBES: PASS ... on success. Never signs, notarises, installs or opens the app.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
APP="${1:?usage: mac_probe_signed.sh <Beamer.app> [--source-root <dir>] [--arch arm64|x86_64|both] [--link-seconds N] [--update-manifest]}"
shift
SOURCE_ROOT="$REPO"
ARCHES=(arm64 x86_64)
LINK_SECONDS=600
IDENTITY_MANIFEST="${BEAMER_IDENTITY_MANIFEST:-$REPO/mac_app/identity-manifest.json}"
CHANGELOG_FILE="${BEAMER_CHANGELOG:-$REPO/CHANGELOG.md}"
UPDATE_MANIFEST=0
while [ $# -gt 0 ]; do
    case "$1" in
        --source-root) SOURCE_ROOT="$(cd "${2:?}" && pwd)"; shift 2 ;;
        --arch) case "${2:?}" in arm64|x86_64) ARCHES=("$2") ;; both) ARCHES=(arm64 x86_64) ;; *) echo "bad --arch $2" >&2; exit 2 ;; esac; shift 2 ;;
        --link-seconds) LINK_SECONDS="${2:?}"; shift 2 ;;
        --manifest) IDENTITY_MANIFEST="${2:?}"; shift 2 ;;
        --changelog) CHANGELOG_FILE="${2:?}"; shift 2 ;;
        --update-manifest) UPDATE_MANIFEST=1; shift ;;
        *) echo "unknown argument $1" >&2; exit 2 ;;
    esac
done
APP="$(cd "$APP" && pwd)"
PROBE="$REPO/tools/runtime_probe.py"
IMPORT_PROBE="$REPO/tools/bundle_import_probe.py"
LINK_PROBE="$REPO/tools/mac_link_probe.py"
REPORTS_TOOL="$REPO/mac_app/dmg/diagnostic_reports.py"
MANIFEST_TOOL="$REPO/tools/mac_identity_manifest.py"
for f in "$PROBE" "$IMPORT_PROBE" "$LINK_PROBE" "$REPORTS_TOOL" "$MANIFEST_TOOL"; do [ -f "$f" ] || { echo "missing $f" >&2; exit 1; }; done

codesign --verify --deep --strict --all-architectures "$APP"
authority="$(codesign -dvv "$APP" 2>&1 | sed -n 's/^Authority=//p' | head -1)"
case "$authority" in
    "Developer ID Application:"*) echo "signed by: $authority" ;;
    *) echo "refusing: $APP is not Developer ID signed (Authority: ${authority:-none}); sign it with sign.sh first" >&2; exit 1 ;;
esac
if [ "$UPDATE_MANIFEST" -eq 0 ]; then
    [ -f "$IDENTITY_MANIFEST" ] || { echo "missing identity manifest: $IDENTITY_MANIFEST" >&2; exit 1; }
    python3 -B "$MANIFEST_TOOL" --check "$IDENTITY_MANIFEST" "$APP"
fi
if [ -f "$APP/Contents/MacOS/beamer-audio" ]; then
    app_id="$(codesign -dv "$APP" 2>&1 | sed -n 's/^Identifier=//p')"
    audio_id="$(codesign -dv "$APP/Contents/MacOS/beamer-audio" 2>&1 | sed -n 's/^Identifier=//p')"
    app_req="$(codesign -d -r- "$APP" 2>&1 | sed -n 's/^designated => //p')"
    audio_req="$(codesign -d -r- "$APP/Contents/MacOS/beamer-audio" 2>&1 | sed -n 's/^designated => //p')"
    if [ "$audio_id" != "$app_id" ] || [ -z "$app_req" ] || [ "$audio_req" != "$app_req" ]; then
        echo "refusing: beamer-audio signing identity/requirement ($audio_id) differs from Beamer.app ($app_id); re-sign preserving identifier (--preserve-metadata=entitlements,identifier)" >&2
        exit 1
    fi
fi
if [ "$UPDATE_MANIFEST" -eq 1 ]; then
    python3 -B "$MANIFEST_TOOL" --update-manifest "$IDENTITY_MANIFEST" --changelog "$CHANGELOG_FILE" "$APP"
    [ -f "$IDENTITY_MANIFEST" ] || { echo "missing identity manifest: $IDENTITY_MANIFEST" >&2; exit 1; }
    python3 -B "$MANIFEST_TOOL" --check "$IDENTITY_MANIFEST" "$APP"
fi
if [ -f "$APP/Contents/Resources/SOURCE_SHA" ] && git -C "$SOURCE_ROOT" rev-parse HEAD >/dev/null 2>&1; then
    app_sha="$(tr -d '[:space:]' < "$APP/Contents/Resources/SOURCE_SHA")"
    src_sha="$(git -C "$SOURCE_ROOT" rev-parse HEAD)"
    [ "$app_sha" = "$src_sha" ] || { echo "refusing: the app was built from $app_sha but --source-root is at $src_sha" >&2; exit 1; }
    echo "source: $app_sha"
fi
case " ${ARCHES[*]} " in *" x86_64 "*) /usr/bin/arch -x86_64 /usr/bin/true || { echo 'Rosetta is required to qualify Intel Mac builds' >&2; exit 1; } ;; esac

RUN_FOLDER="$REPO/tools/run_folder.sh"
STAGING="$(/bin/bash "$RUN_FOLDER" probe-signed)"
PROBE_APP=
cleanup() {
    local status=$?
    trap - EXIT
    if [ -n "$PROBE_APP" ] && [ -d "$PROBE_APP" ]; then
        /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
            -u "$PROBE_APP" 2>/dev/null || true
        mv "$PROBE_APP" "$STAGING/rosetta-probe-build" || status=1
    fi
    /bin/bash "$RUN_FOLDER" --finish "$STAGING" "$status"
    exit "$status"
}
trap cleanup EXIT

team() { codesign -dv --architecture "$2" "$1" 2>&1 | sed -n 's/^TeamIdentifier=//p'; }
pair_loads() {
    local a b
    [ -e "$1" ] && [ -e "$2" ] || return 1
    a="$(team "$1" "$3")"; b="$(team "$2" "$3")"
    [ -n "$a" ] && [ "$a" != "not set" ] && [ "$a" = "$b" ]
}
probe_loads() {
    local app="$1" arch="$2" framework
    codesign --verify --deep --strict --all-architectures "$app" || return 1
    framework=("$app/Contents/Frameworks/Python.framework/Versions/"[0-9]*)
    pair_loads "$app/Contents/MacOS/python" "${framework[0]}" "$arch" || return 1
    if [ -f "$app/Contents/MacOS/beamer-audio" ]; then
        pair_loads "$app/Contents/MacOS/beamer-audio" "$app/Contents/Frameworks/libopus.0.dylib" "$arch" || return 1
    fi
}
snapshot_reports() { python3 -B "$REPORTS_TOOL" --bundle "$1" "$HOME/Library/Logs/DiagnosticReports"; }
run_probe() {
    local app="$1" probe="$2" arch="$3" home rc=0 started
    shift 3
    probe_loads "$app" "$arch" || { echo "not run: library validation would refuse Python.framework or libopus in $app ($arch)" >&2; return 1; }
    home="$(mktemp -d "$STAGING/home.XXXXXX")"
    snapshot_reports "$app" > "$STAGING/reports-before.txt"
    started=$SECONDS
    env -i HOME="$home" PATH=/usr/bin:/bin TMPDIR="$STAGING" PYTHONDONTWRITEBYTECODE=1 \
        PYTHONHOME="$app/Contents/Resources" RESOURCEPATH="$app/Contents/Resources" \
        /usr/bin/arch "-$arch" "$app/Contents/MacOS/python" "$probe" --expected-arch "$arch" "$@" || rc=$?
    [ "$rc" -eq 0 ] || /bin/sleep 3
    snapshot_reports "$app" > "$STAGING/reports-after.txt"
    if ! cmp -s "$STAGING/reports-before.txt" "$STAGING/reports-after.txt"; then
        echo "DiagnosticReports changed during $(basename "$probe") $arch; stop and investigate" >&2
        diff "$STAGING/reports-before.txt" "$STAGING/reports-after.txt" >&2 || true
        return 1
    fi
    echo "$(basename "$probe") $arch: exit $rc in $((SECONDS - started)) s; DiagnosticReports unchanged"
    return "$rc"
}

for arch in "${ARCHES[@]}"; do
    target="$APP"
    if [ "$arch" = x86_64 ]; then
        PROBE_APP="$STAGING/rosetta/Beamer.app"
        mkdir -p "$STAGING/rosetta"
        ditto "$APP" "$PROBE_APP"
        target="$PROBE_APP"
    fi
    run_probe "$target" "$PROBE" "$arch"
    run_probe "$target" "$IMPORT_PROBE" "$arch" --source-root "$SOURCE_ROOT"
    run_probe "$target" "$LINK_PROBE" "$arch" --seconds "$LINK_SECONDS"
done
qualifies=""
[ "$LINK_SECONDS" -ge 600 ] && [ "${#ARCHES[@]}" -eq 2 ] || qualifies=" (NOT release qualification: needs both arches and 600 s links)"
echo "MAC SIGNED PROBES: PASS ${ARCHES[*]}, link ${LINK_SECONDS} s$qualifies"
