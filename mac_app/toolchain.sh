#!/bin/bash
# Finds or builds universal Opus for build_dmg.sh, printing its folder on stdout.
# Python is selected and fingerprinted independently from the official PSF framework.
#
#   mac_app/toolchain.sh          print the Opus folder, building it if missing
#   mac_app/toolchain.sh --check  check the existing Opus folder without building
#
# BEAMER_MAC_TOOLCHAIN overrides the versioned Opus cache. Existing mixed caches may
# supply Opus, but no Python or OpenSSL in them is selected or executed by this script.

set -euo pipefail

OPUS_VERSION=1.6.1
OPUS_SHA256=6ffcb593207be92584df15b32466ed64bbec99109f007c82205f0194572411a1

TOOLCHAIN="${BEAMER_MAC_TOOLCHAIN:-/Volumes/Builds/beamer/toolchain/mac-universal-opus$OPUS_VERSION}"
OPUS="$TOOLCHAIN/libopus.0.dylib"
MARKER="$TOOLCHAIN/.complete"

universal() {
    lipo "$1" -verify_arch arm64 2>/dev/null && lipo "$1" -verify_arch x86_64 2>/dev/null
}

ready() {
    [ -f "$MARKER" ] && universal "$OPUS"
}

if ready; then
    printf '%s\n' "$TOOLCHAIN"
    exit 0
fi
if [ "${1:-}" = --check ]; then
    echo "No complete universal Opus toolchain at $TOOLCHAIN; run mac_app/toolchain.sh to build it" >&2
    exit 1
fi
[ "${1:-}" = "" ] || { echo "usage: $0 [--check]" >&2; exit 2; }

if [ -z "${BEAMER_MAC_TOOLCHAIN:-}" ] && [ ! -d /Volumes/Builds ]; then
    echo "The Builds volume is not mounted at /Volumes/Builds; mount it or set BEAMER_MAC_TOOLCHAIN" >&2
    exit 1
fi
PARENT="$(dirname "$TOOLCHAIN")"
mkdir -p "$PARENT"
RUN_FOLDER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../tools/run_folder.sh"
RUN_DIR="$(/bin/bash "$RUN_FOLDER" toolchain)"
LOCK="$TOOLCHAIN.lock"
mkdir "$LOCK" 2>/dev/null || {
    echo "Another toolchain build holds $LOCK; wait for its owner" >&2
    /bin/bash "$RUN_FOLDER" --finish "$RUN_DIR" 1
    exit 1
}
LOG=
finish() {
    local status=$?
    trap - EXIT
    mv "$LOCK" "$RUN_DIR/lock" || status=1
    /bin/bash "$RUN_FOLDER" --finish "$RUN_DIR" "$status"
    if [ "$status" -ne 0 ] && [ -n "$LOG" ]; then
        echo "Toolchain build failed; the last lines of $LOG:" >&4
        tail -n 30 "$LOG" >&4
    fi
    exit "$status"
}
trap finish EXIT
# Another build may have finished between the check above and taking the lock.
if ready; then
    printf '%s\n' "$TOOLCHAIN"
    exit 0
fi
if [ -f "$MARKER" ]; then
    echo "The toolchain at $TOOLCHAIN is marked complete but fails its check; rebuilding it" >&2
fi
LOG="$TOOLCHAIN.log"
echo "Building the universal toolchain at $TOOLCHAIN; log $LOG" >&2
exec 3>&1 4>&2 >"$LOG" 2>&1

# A half-built toolchain has no marker and is rebuilt from nothing. Only a folder this script made
# (it holds .beamer-toolchain) is ever moved aside, whatever BEAMER_MAC_TOOLCHAIN names.
if [ -e "$TOOLCHAIN" ]; then
    if [ ! -f "$TOOLCHAIN/.beamer-toolchain" ]; then
        echo "$TOOLCHAIN exists but was not made by this script; refusing to replace it" >&4
        exit 1
    fi
    mv "$TOOLCHAIN" "$RUN_DIR/replaced-toolchain"
fi
SOURCES="$PARENT/sources"
mkdir -p "$TOOLCHAIN" "$SOURCES"
touch "$TOOLCHAIN/.beamer-toolchain"

if [ -d "/Applications/Xcode.app/Contents/Developer" ]; then
    export DEVELOPER_DIR="/Applications/Xcode.app/Contents/Developer"
else
    export DEVELOPER_DIR="/Library/Developer/CommandLineTools"
fi
# Only Apple's tools: a Homebrew pkg-config or library on PATH would link arm64-only code in.
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
SDK="$(xcrun --show-sdk-path)"
# If sysctl is unavailable, fall back to getconf, then to 8.
JOBS="$(sysctl -n hw.ncpu 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || true)"
case "$JOBS" in ''|*[!0-9]*|0) JOBS=8 ;; esac

fetch() {
    local url="$1" sha256="$2" file="$SOURCES/$(basename "$1")"
    if [ ! -f "$file" ]; then
        curl -fsSL --retry 3 -o "$file.part" "$url"
        mv "$file.part" "$file"
    fi
    if [ "$(shasum -a 256 "$file" | cut -d' ' -f1)" != "$sha256" ]; then
        mv "$file" "$RUN_DIR/"
        echo "$(basename "$file") does not match its pinned SHA-256; moved it to $RUN_DIR" >&4
        exit 1
    fi
    printf '%s\n' "$file"
}

opus_archive="$(fetch "https://downloads.xiph.org/releases/opus/opus-$OPUS_VERSION.tar.gz" "$OPUS_SHA256")"

# Bundle minimums: 10.15 for x86_64 and 11.0, the first release, for arm64.
deployment_for() {
    if [ "$1" = arm64 ]; then echo 11.0; else echo 10.15; fi
}

WORK="$RUN_DIR/work"
for arch in arm64 x86_64; do
    deployment="$(deployment_for "$arch")"
    target="$WORK/opus-$arch"
    mkdir -p "$target"
    tar -xf "$opus_archive" -C "$target"
    (
        cd "$target/opus-$OPUS_VERSION"
        CFLAGS="-O2 -arch $arch -mmacosx-version-min=$deployment -ffile-prefix-map=$RUN_DIR=." \
            LDFLAGS="-arch $arch -mmacosx-version-min=$deployment" \
            ./configure --build="$(uname -m)-apple-darwin" --host="$arch-apple-darwin" \
            --prefix="$target/install" --enable-shared --disable-static --disable-extra-programs --disable-doc
        make -j"$JOBS"
        make install
    )
done
lipo -create "$WORK/opus-arm64/install/lib/libopus.0.dylib" "$WORK/opus-x86_64/install/lib/libopus.0.dylib" \
    -output "$OPUS"
install_name_tool -id '@rpath/libopus.0.dylib' "$OPUS"

if ! universal "$OPUS"; then
    echo "The toolchain at $TOOLCHAIN built but fails its own check (universal Opus)" >&4
    exit 1
fi
touch "$MARKER"
echo "Universal toolchain ready at $TOOLCHAIN" >&4
printf '%s\n' "$TOOLCHAIN" >&3
