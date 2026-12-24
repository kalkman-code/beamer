#!/bin/bash
# Builds Beamer.app (arm64 and x86_64 in one bundle) and Beamer.dmg.
#
#   ./build_dmg.sh            local build in a new folder, signed with the same Developer ID identity
#   ./build_dmg.sh --app-only signed local app for Mac UI rounds, without a DMG or notarisation
#   ./build_dmg.sh --unsigned-app-only build for later signing; never launched or installed here
#   ./sign_app.sh <Beamer.app> sign a built app in place; never builds or notarises
#   ./build_dmg.sh --notary-preflight check brokered notarisation access without building
#   ./build_dmg.sh --release  Developer ID, notarised and stapled, written to
#                             docs/beamer-releases/<version>/ beside the repository as Beamer-<version>.dmg
#   --output <new folder>     build there instead of in a new DD-MM-YYYY-beamer-build-XXXXXX folder
#
# Every build prints its folder: the app is dist/Beamer.app inside it, the image dist/Beamer.dmg.
# tools/run_folder.sh chooses where the folders go.
#
# For a separate signing service, build from a clean worktree at the release commit:
#   1. mac_app/build_dmg.sh --unsigned-app-only         unsigned universal app, at the path it prints
#   2. mac_app/presign_entitlements.sh <Beamer.app>     ad hoc; puts the release entitlements in place
#   3. Sign with Developer ID, preserving entitlements, then notarise and staple the app.
#   4. tools/mac_probe_signed.sh <Beamer.app>           the gates --release runs: runtime, import and
#                                                       600 s link probes, arm64 and x86_64 (Rosetta)
# then ditto -c -k --keepParent for Beamer-<version>-mac.zip, and
#   5. mac_app/release_dmg.sh <Beamer.app> <Beamer-<version>.dmg>  builds the DMG, signs, notarises and
#      staples the image itself, then gates it (release_dmg.sh --check checks any DMG on its own).
#
# The version is the repo-root VERSION file and the build number is the commit count, so a release
# rebuilt from the same commit carries the same numbers. Nothing here uploads anywhere but Apple's
# notary service.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
RUN_FOLDER="$PROJECT_DIR/tools/run_folder.sh"
OUTPUT_DIR=
RELEASE=0
APP_ONLY=0
UNSIGNED_APP_ONLY=0
NOTARY_PREFLIGHT=0
UPDATE_MANIFEST=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --app-only) APP_ONLY=1 ;;
        --unsigned-app-only) APP_ONLY=1; UNSIGNED_APP_ONLY=1 ;;
        --notary-preflight) NOTARY_PREFLIGHT=1 ;;
        --release) RELEASE=1 ;;
        --update-manifest) UPDATE_MANIFEST=1 ;;
        --output) [ -n "${2:-}" ] || { echo '--output needs a new folder' >&2; exit 2; }; OUTPUT_DIR="$2"; shift ;;
        *) echo "usage: $0 [--app-only|--unsigned-app-only|--notary-preflight|--release [--update-manifest]] [--output <new folder>]" >&2; exit 2 ;;
    esac
    shift
done
if [ "$UPDATE_MANIFEST" -eq 1 ] && [ "$RELEASE" -ne 1 ]; then
    echo "--update-manifest is only valid with --release" >&2
    exit 2
fi
case "$OUTPUT_DIR" in ''|/*) ;; *) OUTPUT_DIR="$PWD/$OUTPUT_DIR" ;; esac
if [ -n "$OUTPUT_DIR" ] && { [ -e "$OUTPUT_DIR" ] || [ -L "$OUTPUT_DIR" ]; }; then
    echo "$OUTPUT_DIR already exists; choose a new folder" >&2
    exit 1
fi

APP_SIGN_IDENTITY="${BEAMER_SIGN_IDENTITY:-}"
if [ "$APP_ONLY" -eq 1 ] || [ "$RELEASE" -eq 1 ] || [ "$UNSIGNED_APP_ONLY" -eq 1 ]; then
    APP_SIGN_IDENTITY=""
fi
DEV_BUILD=0
BUNDLE_NAME="Beamer"
if [ -n "$APP_SIGN_IDENTITY" ] && ! [[ "$APP_SIGN_IDENTITY" = 'Developer ID Application: '?* ]]; then
    DEV_BUILD=1
    BUNDLE_NAME="Beamer Dev"
fi

cd "$SCRIPT_DIR"
if [ -d "/Applications/Xcode.app/Contents/Developer" ]; then
    export DEVELOPER_DIR="/Applications/Xcode.app/Contents/Developer"
else
    export DEVELOPER_DIR="/Library/Developer/CommandLineTools"
fi
if [ "$NOTARY_PREFLIGHT" -eq 1 ]; then
    exec /bin/bash "$SCRIPT_DIR/notarise.sh" history
fi

VERSION="$(tr -d '[:space:]' < "$PROJECT_DIR/VERSION")"
# A source zip has no git history: a local build then carries build 0 and no source SHA.
if [ "$RELEASE" -eq 1 ]; then
    export BEAMER_BUILD="$(git -C "$PROJECT_DIR" rev-list --count HEAD)"
else
    export BEAMER_BUILD="$(git -C "$PROJECT_DIR" rev-list --count HEAD 2>/dev/null || echo 0)"
fi

if [ "$RELEASE" -eq 1 ]; then
    # docs/ holds working notes, not build output, and is excluded from this check; anything else
    # uncommitted would ship code that no commit records.
    if [ -n "$(git -C "$PROJECT_DIR" status --porcelain -- . ':(exclude)docs')" ]; then
        echo "uncommitted changes outside docs/ - commit them so the release matches a commit" >&2
        exit 1
    fi
    /bin/bash "$SCRIPT_DIR/notarise.sh" history
    RELEASE_DIR="${BEAMER_RELEASE_DIR:-$(cd "$PROJECT_DIR/.." && pwd)/docs/beamer-releases/$VERSION}"
    echo "Release build of Beamer $VERSION ($BEAMER_BUILD) from $(git -C "$PROJECT_DIR" rev-parse --short HEAD)"
else
    echo "Local build of Beamer $VERSION ($BEAMER_BUILD); not for release distribution"
fi

xcrun clang --version

PIN_CHECK="$PROJECT_DIR/tools/mac_runtime.py"
BEAMER_PYTHON="${BEAMER_PYTHON:-/Library/Frameworks/Python.framework/Versions/3.12/bin/python3}"
[ -x "$BEAMER_PYTHON" ] || { echo 'Install the pinned Python.org 3.12.10 universal2 framework, or set BEAMER_PYTHON to it' >&2; exit 1; }
"$BEAMER_PYTHON" -B "$PIN_CHECK" --builder
if [ ! -x ".venv/bin/python3" ]; then
    "$BEAMER_PYTHON" -B -m venv .venv
fi
# A reused venv must have the same provenance as a fresh one.
.venv/bin/python3 -B "$PIN_CHECK" --builder
# The native cache supplies Opus only; it never selects the interpreter.
TOOLCHAIN="$("$SCRIPT_DIR/toolchain.sh")"
.venv/bin/python3 -m pip install -q -r requirements-mac.txt

# Fail here, not after py2app, when pip picked a single-architecture wheel. cffi is the one known
# exception and is fused below.
SINGLE_ARCH=()
SCANNED=0
while IFS= read -r -d '' binary; do
    case "$(basename "$binary")" in _cffi_backend*) continue ;; esac
    file -b "$binary" | grep -F 'Mach-O' >/dev/null || continue
    SCANNED=$((SCANNED + 1))
    for arch in arm64 x86_64; do
        lipo "$binary" -verify_arch "$arch" 2>/dev/null || SINGLE_ARCH+=("$binary lacks $arch")
    done
done < <(find "$SCRIPT_DIR/.venv/lib" -type f \( -name '*.so' -o -name '*.dylib' \) -print0)
# PyObjC alone brings dozens; none found means the scan itself failed.
[ "$SCANNED" -gt 0 ] || { echo "Found no Mach-O files in mac_app/.venv/lib to check" >&2; exit 1; }
if [ "${#SINGLE_ARCH[@]}" -gt 0 ]; then
    printf '%s\n' "${SINGLE_ARCH[@]}" >&2
    echo "${#SINGLE_ARCH[@]} Mach-O slices missing from mac_app/.venv: every one must be universal (arm64 + x86_64). Pin a package version that ships a universal2 wheel." >&2
    exit 1
fi
.venv/bin/python3 "$PROJECT_DIR/tools/i18n_extract.py" --check --complete
.venv/bin/python3 -B "$PROJECT_DIR/tools/macos_names.py"

if [ -n "$OUTPUT_DIR" ]; then
    mkdir "$OUTPUT_DIR"
    OUTPUT_DIR="$(cd "$OUTPUT_DIR" && pwd -P)"
else
    OUTPUT_DIR="$(/bin/bash "$RUN_FOLDER" build "$SCRIPT_DIR/dist")"
fi
echo "Build folder: $OUTPUT_DIR"
STAGING_DIR="$OUTPUT_DIR/work"
REMOVED_DIR="$OUTPUT_DIR/removed"
PROBE_APP=
retire_probe_app() {
    [ -n "$PROBE_APP" ] && [ -d "$PROBE_APP" ] || return 0
    /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
        -u "$PROBE_APP" 2>/dev/null || true
    mv "$PROBE_APP" "$STAGING_DIR/rosetta-probe-build"
    PROBE_APP=
}
finish() {
    local status=$?
    trap - EXIT
    retire_probe_app || status=1
    /bin/bash "$RUN_FOLDER" --finish "$OUTPUT_DIR" "$status"
    exit "$status"
}
trap finish EXIT
mkdir "$STAGING_DIR" "$REMOVED_DIR"
export BEAMER_RUN_ROOT="$STAGING_DIR"
BUILT_APP="$OUTPUT_DIR/dist/Beamer.app"
APP="$OUTPUT_DIR/dist/$BUNDLE_NAME.app"
DMG="$OUTPUT_DIR/dist/${BUNDLE_NAME/ /-}.dmg"
MAC_ZIP="$OUTPUT_DIR/dist/Beamer-$VERSION-mac.zip"

BEAMER_SIGN_IDENTITY="$APP_SIGN_IDENTITY" BEAMER_DEV_BUILD="$DEV_BUILD" \
    PYTHONDONTWRITEBYTECODE=1 .venv/bin/python3 -B setup.py py2app \
    --bdist-base "$OUTPUT_DIR/build" --dist-dir "$OUTPUT_DIR/dist"
if [ "$DEV_BUILD" -eq 1 ] && [ -d "$BUILT_APP" ]; then
    mv "$BUILT_APP" "$APP"
fi
[ -d "$APP" ] || { echo "py2app did not write $APP" >&2; exit 1; }
if [ "$RELEASE" -eq 1 ]; then
    git -C "$PROJECT_DIR" rev-parse HEAD > "$APP/Contents/Resources/SOURCE_SHA"
else
    git -C "$PROJECT_DIR" rev-parse HEAD > "$APP/Contents/Resources/SOURCE_SHA" 2>/dev/null || echo unknown > "$APP/Contents/Resources/SOURCE_SHA"
fi

for arch in arm64 x86_64; do
    target="$arch-apple-macos11.0"
    [ "$arch" = x86_64 ] && target="$arch-apple-macos10.15"
    xcrun clang++ -std=c++17 -O2 -Werror=unguarded-availability -fobjc-arc -dynamiclib -target "$target" \
        -Wl,-install_name,@rpath/headless-viewer.dylib \
        "$PROJECT_DIR/native/headless_viewer_mac/headless_viewer.mm" \
        -framework AppKit -framework CoreMedia -framework CoreVideo -framework Metal \
        -framework QuartzCore -framework VideoToolbox \
        -o "$STAGING_DIR/headless-viewer-$arch.dylib"
done
mkdir -p "$APP/Contents/Resources"
lipo -create "$STAGING_DIR/headless-viewer-arm64.dylib" \
    "$STAGING_DIR/headless-viewer-x86_64.dylib" \
    -output "$APP/Contents/Resources/headless-viewer.dylib"

HEADLESS_BUILD="$(PYTHONPATH="$PROJECT_DIR" .venv/bin/python3 -c 'from core.feature_flags import HEADLESS_ENABLED; print(int(HEADLESS_ENABLED))')"
if [ "$HEADLESS_BUILD" = 1 ]; then
    # ScreenCaptureKit source binaries require 13.0 and cannot ship in the dormant Catalina build.
for arch in arm64 x86_64; do
    source_target="$arch-apple-macos13.0"
    xcrun clang++ -std=c++17 -O2 -Werror=unguarded-availability -fobjc-arc -dynamiclib -target "$source_target" \
        -Wl,-install_name,@rpath/libheadless-source.dylib \
        -I "$PROJECT_DIR/native/headless_mac" \
        "$PROJECT_DIR/native/headless_mac/display_provider.mm" \
        "$PROJECT_DIR/native/headless_mac/mode_measurement.mm" \
        "$PROJECT_DIR/native/headless_mac/source_capture_config.mm" \
        "$PROJECT_DIR/native/headless_mac/headless_source.mm" \
        -framework Foundation -framework CoreGraphics -framework ScreenCaptureKit \
        -framework VideoToolbox -framework CoreMedia -framework CoreVideo \
        -o "$STAGING_DIR/headless-source-$arch.dylib"
    xcrun clang++ -std=c++17 -O2 -Werror=unguarded-availability -fobjc-arc -target "$source_target" \
        -I "$PROJECT_DIR/native/headless_mac" \
        "$PROJECT_DIR/native/headless_mac/mode_measurement.mm" \
        "$PROJECT_DIR/native/headless_mac/mode_query.mm" \
        -framework Foundation -framework CoreGraphics \
        -o "$STAGING_DIR/headless-mode-query-$arch"
done
mkdir -p "$APP/Contents/Resources/headless-source"
lipo -create "$STAGING_DIR/headless-source-arm64.dylib" \
    "$STAGING_DIR/headless-source-x86_64.dylib" \
    -output "$APP/Contents/Resources/headless-source/libheadless-source.dylib"
lipo -create "$STAGING_DIR/headless-mode-query-arm64" \
    "$STAGING_DIR/headless-mode-query-x86_64" \
    -output "$APP/Contents/Resources/headless-source/headless-mode-query"
chmod 755 "$APP/Contents/Resources/headless-source/headless-mode-query"
for arch in arm64 x86_64; do
    xcrun clang++ -std=c++17 -O2 -Werror=unguarded-availability -fobjc-arc -dynamiclib -target "$arch-apple-macos13.0" \
        -Wl,-install_name,@rpath/phone-video-source.dylib \
        "$PROJECT_DIR/native/video_source_mac/physical_source.mm" \
        "$PROJECT_DIR/native/video_codec/vt_codec.cpp" \
        "$PROJECT_DIR/native/video_codec/guard.cpp" \
        -framework ScreenCaptureKit -framework ApplicationServices -framework Foundation \
        -framework VideoToolbox -framework CoreVideo -framework CoreMedia \
        -o "$STAGING_DIR/phone-video-source-$arch.dylib"
done
lipo -create "$STAGING_DIR/phone-video-source-arm64.dylib" \
    "$STAGING_DIR/phone-video-source-x86_64.dylib" \
    -output "$APP/Contents/Resources/phone-video-source.dylib"
fi

PY2APP_DIR="$(.venv/bin/python3 -c 'from pathlib import Path; import py2app; print(Path(py2app.__file__).parent)')"
for target in x86_64-apple-macos10.15 arm64-apple-macos11.0; do
    xcrun clang -O2 -Werror=unguarded-availability -target "$target" "$PY2APP_DIR/apptemplate/src/main.c" -framework Cocoa \
        -o "$STAGING_DIR/launcher-${target%%-*}"
done
lipo -create "$STAGING_DIR/launcher-x86_64" "$STAGING_DIR/launcher-arm64" -output "$APP/Contents/MacOS/Beamer"

FINDER_APP="$APP/Contents/MacOS/BeamerFinder.app"
mkdir -p "$FINDER_APP/Contents/MacOS" "$FINDER_APP/Contents/Resources"
cp "$PROJECT_DIR/native/beamto_mac/Info.plist" "$FINDER_APP/Contents/Info.plist"
if [ "$DEV_BUILD" -eq 1 ]; then
    /usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier uk.co.kalkman.beamer.dev.finder" "$FINDER_APP/Contents/Info.plist"
    /usr/libexec/PlistBuddy -c "Set :CFBundleName Beamer Dev Finder" "$FINDER_APP/Contents/Info.plist"
    /usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName Beamer Dev Finder" "$FINDER_APP/Contents/Info.plist"
fi
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString ${VERSION%%-*}" "$FINDER_APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion $BEAMER_BUILD" "$FINDER_APP/Contents/Info.plist"
cp -R "$PROJECT_DIR"/native/beamto_mac/*.lproj \
    "$FINDER_APP/Contents/Resources/"
# An alpha marks Finder's Services item as the settings window marks what is new in 1.6
# (core/alpha.py). The strings files are keyed by the Info.plist title, so both change together.
if [[ "$VERSION" == *-alpha.* ]]; then
    /usr/libexec/PlistBuddy -c "Set :NSServices:0:NSMenuItem:default Beam to… (Alpha)" "$FINDER_APP/Contents/Info.plist"
    for strings in "$FINDER_APP"/Contents/Resources/*.lproj/ServicesMenu.strings; do
        sed -i '' -E 's/^"Beam to…" = "(.*)";$/"Beam to… (Alpha)" = "\1 (Alpha)";/' "$strings"
    done
fi
for finder_target in x86_64-apple-macos10.15 arm64-apple-macos11.0; do
    xcrun clang -O2 -Werror=unguarded-availability -fobjc-arc -fblocks -target "$finder_target" \
        "$PROJECT_DIR/native/beamto_mac/main.m" "$PROJECT_DIR/native/beamto_mac/BeamIPC.m" \
        -framework Cocoa -framework CoreServices -o "$STAGING_DIR/finder-${finder_target%%-*}"
done
lipo -create "$STAGING_DIR/finder-x86_64" "$STAGING_DIR/finder-arm64" \
    -output "$FINDER_APP/Contents/MacOS/BeamerFinder"

AUDIO_FOLLOW_BUILD="$(PYTHONPATH="$PROJECT_DIR" .venv/bin/python3 -c 'from core.feature_flags import AUDIO_FOLLOW_ENABLED; print(int(AUDIO_FOLLOW_ENABLED))')"
if [ "$AUDIO_FOLLOW_BUILD" = 1 ]; then
    AUDIO_SWITCH_BUILD="$(PYTHONPATH="$PROJECT_DIR" .venv/bin/python3 -c 'from core.feature_flags import AUDIO_SWITCH_ENABLED; print(int(AUDIO_SWITCH_ENABLED))')"
    audio_swift_flags=(-parse-as-library -O)
    if [ "$AUDIO_SWITCH_BUILD" = 1 ]; then
        audio_swift_flags+=(-D BEAMER_AUDIO_SWITCH)
    fi
    # The helper can ship with the 13.0 app floor, but the adapter refuses to launch it before 14.2.
    for audio_arch in arm64 x86_64; do
        xcrun clang -O2 -Werror=unguarded-availability -target "$audio_arch-apple-macos13.0" -c \
            "$PROJECT_DIR/tools/audio_follow/mac_sender_opus.c" -o "$STAGING_DIR/mac-sender-opus-$audio_arch.o"
        xcrun swiftc "${audio_swift_flags[@]}" -target "$audio_arch-apple-macos13.0" \
            "$PROJECT_DIR/tools/audio_follow/mac_audio.swift" \
            "$PROJECT_DIR/tools/audio_follow/mac_sender.swift" "$STAGING_DIR/mac-sender-opus-$audio_arch.o" \
            -o "$STAGING_DIR/beamer-audio-$audio_arch"
    done
    lipo -create "$STAGING_DIR/beamer-audio-arm64" "$STAGING_DIR/beamer-audio-x86_64" \
        -output "$APP/Contents/MacOS/beamer-audio"
fi
if [ "$AUDIO_FOLLOW_BUILD" = 1 ] || [ -n "${BEAMER_AUDIO_OPUS_LIBRARY:-}" ]; then
    BEAMER_AUDIO_OPUS_LIBRARY="${BEAMER_AUDIO_OPUS_LIBRARY:-$TOOLCHAIN/libopus.0.dylib}"
    [ -f "$BEAMER_AUDIO_OPUS_LIBRARY" ] || { echo "$BEAMER_AUDIO_OPUS_LIBRARY is missing; BEAMER_AUDIO_OPUS_LIBRARY must name a universal Opus dylib" >&2; exit 1; }
    for arch in arm64 x86_64; do
        lipo "$BEAMER_AUDIO_OPUS_LIBRARY" -verify_arch "$arch" \
            || { echo "$BEAMER_AUDIO_OPUS_LIBRARY lacks $arch: the bundle needs a universal Opus" >&2; exit 1; }
    done
    mkdir -p "$APP/Contents/Frameworks" "$APP/Contents/Resources/Licences"
    cp "$BEAMER_AUDIO_OPUS_LIBRARY" "$APP/Contents/Frameworks/libopus.0.dylib"
    install_name_tool -id '@rpath/libopus.0.dylib' "$APP/Contents/Frameworks/libopus.0.dylib"
    cp "$PROJECT_DIR/tools/audio_follow/opus-COPYING.txt" "$APP/Contents/Resources/Licences/Opus-COPYING.txt"
fi

# cffi ships no universal2 wheel, so the extension pip installed for this Mac is single-architecture.
# The other half comes from cffi's own wheel for the other architecture, and lipo fuses the two.
# Everything else in the bundle (Python itself, PyObjC, PyNaCl) ships universal2 and is checked below.
HOST_ARCH="$(uname -m)"
[ "$HOST_ARCH" = arm64 ] && OTHER_ARCH=x86_64 || OTHER_ARCH=arm64
CFFI_VERSION="$(.venv/bin/python3 -c 'import importlib.metadata as m; print(m.version("cffi"))')"
PY_TAG="$(.venv/bin/python3 -c 'import sys; print(f"{sys.version_info[0]}{sys.version_info[1]}")')"
mkdir -p "$STAGING_DIR/cffi-other"
if [ "$OTHER_ARCH" = x86_64 ]; then
    OTHER_PLATFORMS="--platform macosx_10_13_x86_64 --platform macosx_10_15_x86_64 --platform macosx_11_0_x86_64 --platform macosx_13_0_x86_64"
else
    OTHER_PLATFORMS="--platform macosx_11_0_arm64 --platform macosx_13_0_arm64"
fi
.venv/bin/python3 -m pip download -q --no-deps --only-binary=:all: --python-version "$PY_TAG" \
    $OTHER_PLATFORMS "cffi==$CFFI_VERSION" -d "$STAGING_DIR/cffi-other"
unzip -q -o "$STAGING_DIR"/cffi-other/cffi-*.whl '_cffi_backend*.so' -d "$STAGING_DIR/cffi-other/x"
while IFS= read -r -d '' ours; do
    theirs="$(ls "$STAGING_DIR"/cffi-other/x/_cffi_backend*.so)"
    if [ "$(lipo -archs "$ours" | wc -w)" -lt 2 ]; then
        lipo -create "$ours" "$theirs" -output "$STAGING_DIR/cffi-fused.so"
        cp "$STAGING_DIR/cffi-fused.so" "$ours"
    fi
done < <(find "$APP/Contents" -name '_cffi_backend*.so' -print0)

# py2app can retain a relocated builder's loader-relative paths after moving its launcher.
# Canonicalise only the pinned runtime links; the content/closure check below rejects drift.
for binary in "$APP/Contents/MacOS/python" \
    "$APP/Contents/Frameworks/Python.framework/Versions/3.12/Python" \
    "$APP"/Contents/Resources/lib/python3.12/lib-dynload/_ssl*.so \
    "$APP"/Contents/Resources/lib/python3.12/lib-dynload/_hashlib*.so \
    "$APP/Contents/Frameworks/libssl.3.dylib" "$APP/Contents/Frameworks/libcrypto.3.dylib"; do
    while IFS= read -r dependency; do
        case "${dependency##*/}" in
            Python) target='@executable_path/../Frameworks/Python.framework/Versions/3.12/Python' ;;
            libssl.3.dylib|libcrypto.3.dylib) target="@executable_path/../Frameworks/${dependency##*/}" ;;
            *) continue ;;
        esac
        install_name_tool -change "$dependency" "$target" "$binary"
    done < <(otool -L "$binary" | awk '/^\t/ {print $1}' | LC_ALL=C sort -u)
done

.venv/bin/python3 -B "$PIN_CHECK" --bundle "$APP"

xattr -cr "$APP"

# PyObjC's wheels carry dSYM debug symbols, which py2app copies into the zipped stdlib. They are
# Mach-O files nothing loads, and codesign cannot reach inside a zip to sign them.
REMOVED_COUNT=0
set_aside() {
    REMOVED_COUNT=$((REMOVED_COUNT + 1))
    mv "$1" "$REMOVED_DIR/$REMOVED_COUNT-$(basename "$1")"
}
while IFS= read -r -d '' symbols; do
    set_aside "$symbols"
done < <(find "$APP" -name '*.dSYM' -prune -print0)
for archive in "$APP"/Contents/Resources/lib/python3*.zip; do
    zip -q -d "$archive" '*.dSYM/*' || [ $? -eq 12 ]
done

# The packages py2app copies whole (rumps, cffi, nacl, setuptools) arrive with the
# __pycache__ pip compiled at install time, whose code objects name the venv's path on this Mac, and
# py2app writes the building python's path into Info.plist. A shipped build once carried both. The
# caches go, inside the zip too, where zipimport never reads a __pycache__ anyway; the loose packages
# are compiled again under a relative name, since the app never writes bytecode into its own bundle.
while IFS= read -r -d '' cache; do
    set_aside "$cache"
done < <(find "$APP" -name __pycache__ -type d -prune -print0)
for archive in "$APP"/Contents/Resources/lib/python3*.zip; do
    # py2app also follows multiprocessing's test-only import. CPython's regression
    # suite includes sample TLS keys, certificates, crash fixtures and test mail.
    zip -q -d "$archive" '*/__pycache__/*' 'test/*' 'setuptools/tests/*' 'setuptools/_distutils/tests/*' || [ $? -eq 12 ]
done
# setuptools is copied whole. Omit its test fixtures and expand the ambiguous
# abbreviation in two install option comments that trip the release name scan.
for package in "$APP"/Contents/Resources/lib/python3.*/setuptools; do
    [[ -d "$package" ]] || continue
    for fixtures in "$package/tests" "$package/_distutils/tests"; do
        if [ -d "$fixtures" ]; then set_aside "$fixtures"; fi
    done
    installer="$package/_distutils/command/install.py"
    if [[ -f "$installer" ]]; then
        sed -i '' '/^[[:space:]]*#.*base /s/(y|ies)$/ies/' "$installer"
    fi
done
.venv/bin/python3 "$SCRIPT_DIR/dmg/bundle_tools.py" bytecode "$APP/Contents/Resources"
.venv/bin/python3 "$SCRIPT_DIR/dmg/bundle_tools.py" bytecode-magic "$APP"
/usr/libexec/PlistBuddy -c 'Delete :PythonInfoDict:PythonExecutable' "$APP/Contents/Info.plist"
# Inspect each slice before signing or running anything bundled: the build Python and wheels can
# require a newer OS even when the launcher and Info.plist claim an older minimum.
.venv/bin/python3 "$SCRIPT_DIR/dmg/bundle_tools.py" native-targets "$APP"

# Anything still naming this Mac's home folder, in a file or inside the zipped stdlib, stops the build.
.venv/bin/python3 - "$APP" "$HOME" <<'EOF'
import pathlib, sys, zipfile
app, home = pathlib.Path(sys.argv[1]), sys.argv[2].encode()
found = []
for path in app.rglob("*"):
    if path.is_file() and not path.is_symlink():
        if home in path.read_bytes():
            found.append(str(path.relative_to(app)))
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                found += [f"{path.name}:{name}" for name in archive.namelist() if home in archive.read(name)]
if found:
    sys.exit(f"{len(found)} files in the app name {home.decode()}, first {found[:5]}")
EOF

if [ "$UNSIGNED_APP_ONLY" -eq 1 ]; then
    echo "Built unsigned Beamer $VERSION ($BEAMER_BUILD) at $APP; signing and runtime qualification remain required"
    exit 0
fi

# Every build runs under the hardened runtime. Local builds use no secure timestamp; releases require one.
if [ "$RELEASE" -eq 1 ]; then TIMESTAMP="--timestamp"; else TIMESTAMP="--timestamp=none"; fi
PROBE_ID=uk.co.kalkman.beamer.rosetta-probe
APP_SIGN_IDENTITY="${BEAMER_SIGN_IDENTITY:-}"
if [ "$APP_ONLY" -eq 1 ] || [ "$RELEASE" -eq 1 ]; then
    APP_SIGN_IDENTITY=""
fi
EXPECTED_BUNDLE_ID=uk.co.kalkman.beamer
EXPECTED_BUNDLE_NAME="Beamer"
if [ -n "$APP_SIGN_IDENTITY" ] && ! [[ "$APP_SIGN_IDENTITY" = 'Developer ID Application: '?* ]]; then
    EXPECTED_BUNDLE_ID=uk.co.kalkman.beamer.dev
    EXPECTED_BUNDLE_NAME="Beamer Dev"
fi
if ! python3 -B "$SCRIPT_DIR/plist_check.py" equals \
    "$APP/Contents/Info.plist" CFBundleIdentifier "$EXPECTED_BUNDLE_ID"; then
    echo "the Beamer app plist has no expected bundle identifier ($EXPECTED_BUNDLE_ID)" >&2
    exit 1
fi
if [ "$EXPECTED_BUNDLE_ID" = uk.co.kalkman.beamer.dev ]; then
    if ! python3 -B "$SCRIPT_DIR/plist_check.py" equals \
        "$APP/Contents/Info.plist" CFBundleDisplayName "$EXPECTED_BUNDLE_NAME" \
        || ! python3 -B "$SCRIPT_DIR/plist_check.py" equals \
        "$APP/Contents/Info.plist" CFBundleName "$EXPECTED_BUNDLE_NAME"; then
        echo "dev builds must carry CFBundleName and CFBundleDisplayName '$EXPECTED_BUNDLE_NAME'" >&2
        exit 1
    fi
fi
SIGNING_RESULT="$STAGING_DIR/signed-with"
BEAMER_SIGN_AUDIO_HELPER_REQUIRED="$AUDIO_FOLLOW_BUILD" \
    BEAMER_SIGN_EXISTING=0 \
    BEAMER_SIGN_IDENTITY="$APP_SIGN_IDENTITY" BEAMER_SIGN_TIMESTAMP="$TIMESTAMP" \
    BEAMER_SIGN_RESULT_FILE="$SIGNING_RESULT" "$SCRIPT_DIR/sign_app.sh" "$APP"
codesign -dvv "$APP" 2>&1 | grep -E '^(Identifier|Signature|Authority|Timestamp|CodeDirectory)' || true

# Imports and a real encrypted controller link, including native window/menu refresh, must pass
# on both slices before notarisation. An absent probe or absent Rosetta is a build failure.
PROBE="$PROJECT_DIR/tools/runtime_probe.py"
# Imports the launch script and every Beamer module in the bundle, so a module py2app left out fails
# the build here instead of showing the user "Launch error. See the py2app website".
IMPORT_PROBE="$PROJECT_DIR/tools/bundle_import_probe.py"
LINK_PROBE="$PROJECT_DIR/tools/mac_link_probe.py"
[ -f "$PROBE" ] && [ -f "$IMPORT_PROBE" ] && [ -f "$LINK_PROBE" ] || { echo 'Required Mac release probes missing' >&2; exit 1; }
if [ "$APP_ONLY" -eq 0 ]; then
    /usr/bin/arch -x86_64 /usr/bin/true || { echo 'Rosetta is required to qualify Intel Mac builds' >&2; exit 1; }
fi
.venv/bin/python3 -B "$PIN_CHECK" --bundle "$APP"

# dyld aborts a python whose Python.framework library validation refuses before Python starts,
# which leaves a crash report and its dialog on the desktop of whoever is at this Mac.
# Validation passes when python carries disable-library-validation or both carry the
# same Team ID, so the probe is only run when one of those holds.
library_pair_loads() {
    local executable="$1" library="$2" architecture="$3" team_executable team_library
    [ -f "$executable" ] && [ -e "$library" ] || return 1
    if .venv/bin/python3 "$SCRIPT_DIR/dmg/bundle_tools.py" entitlement-enabled "$executable" --architecture "$architecture"; then
        return 0
    fi
    team_executable="$(codesign -dv --architecture "$architecture" "$executable" 2>&1)" || return 1
    team_library="$(codesign -dv --architecture "$architecture" "$library" 2>&1)" || return 1
    team_executable="$(printf '%s\n' "$team_executable" | sed -n 's/^TeamIdentifier=//p')"
    team_library="$(printf '%s\n' "$team_library" | sed -n 's/^TeamIdentifier=//p')"
    [ -n "$team_executable" ] && [ "$team_executable" != "not set" ] && [ "$team_executable" = "$team_library" ]
}

probe_loads() {
    local app="$1" architecture="${2:-$(uname -m)}" framework
    codesign --verify --deep --strict --all-architectures "$app" || return 1
    framework=("$app/Contents/Frameworks/Python.framework/Versions/"[0-9]*)
    library_pair_loads "$app/Contents/MacOS/python" "${framework[0]}" "$architecture" || return 1
    if [ -f "$app/Contents/MacOS/beamer-audio" ]; then
        library_pair_loads "$app/Contents/MacOS/beamer-audio" "$app/Contents/Frameworks/libopus.0.dylib" "$architecture" || return 1
    fi
    return 0
}

# The link probe creates offscreen views. Activation and all input capture are disabled.
run_probe() {
    local app="$1" probe="$2" architecture="$3" probe_home probe_status=0
    shift 3
    if ! probe_loads "$app" "$architecture"; then
        echo "The runtime probe was not run: library validation would refuse Python.framework or the bundled audio codec in $app" >&2
        return 1
    fi
    probe_home="$(mktemp -d "$STAGING_DIR/home.XXXXXX")"
    snapshot_reports "$app" > "$STAGING_DIR/reports-before.txt"
    env -i HOME="$probe_home" PATH=/usr/bin:/bin TMPDIR="$STAGING_DIR" PYTHONDONTWRITEBYTECODE=1 \
        PYTHONHOME="$app/Contents/Resources" RESOURCEPATH="$app/Contents/Resources" \
        /usr/bin/arch "-$architecture" "$app/Contents/MacOS/python" "$probe" --expected-arch "$architecture" "$@" || probe_status=$?
    # ReportCrash can create its file shortly after a failed child exits.
    if [ "$probe_status" -ne 0 ]; then /bin/sleep 3; fi
    snapshot_reports "$app" > "$STAGING_DIR/reports-after.txt"
    if ! cmp -s "$STAGING_DIR/reports-before.txt" "$STAGING_DIR/reports-after.txt"; then
        echo 'DiagnosticReports changed during the native probe; stop and investigate' >&2
        diff "$STAGING_DIR/reports-before.txt" "$STAGING_DIR/reports-after.txt" >&2 || true
        return 1
    fi
    return "$probe_status"
}

snapshot_reports() {
    .venv/bin/python3 -B "$SCRIPT_DIR/dmg/diagnostic_reports.py" \
        --bundle "$1" "$HOME/Library/Logs/DiagnosticReports"
}

# Local UI rounds retain their quick native import check and cannot claim release qualification.
if [ "$APP_ONLY" -eq 1 ]; then
    run_probe "$APP" "$PROBE" "$(uname -m)"
    run_probe "$APP" "$IMPORT_PROBE" "$(uname -m)" --source-root "$PROJECT_DIR"
    echo "Built local Mac UI app Beamer $VERSION ($BEAMER_BUILD) at $APP; not qualified for release"
    exit 0
fi

run_probe "$APP" "$PROBE" arm64
run_probe "$APP" "$IMPORT_PROBE" arm64 --source-root "$PROJECT_DIR"
run_probe "$APP" "$LINK_PROBE" arm64
# Use a different bundle identifier so Rosetta never marks the user's Beamer as Intel-only.
PROBE_APP="$STAGING_DIR/Beamer Rosetta Probe.app"
ditto "$APP" "$PROBE_APP"
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier $PROBE_ID" "$PROBE_APP/Contents/Info.plist"
python3 -B "$SCRIPT_DIR/plist_check.py" equals \
    "$PROBE_APP/Contents/Info.plist" CFBundleIdentifier "$PROBE_ID" \
    || { echo 'unable to verify the Rosetta bundle identifier' >&2; exit 1; }
# The Rosetta copy must use the verified signing identity of the original bundle.
BEAMER_SIGN_AUDIO_HELPER_REQUIRED="$AUDIO_FOLLOW_BUILD" BEAMER_SIGN_EXISTING=0 \
    BEAMER_SIGN_IDENTITY="$APP_SIGN_IDENTITY" BEAMER_SIGN_RESULT_FILE= \
    BEAMER_SIGN_TIMESTAMP=--timestamp=none \
    "$SCRIPT_DIR/sign_app.sh" --sign-like "$SIGNING_RESULT" "$PROBE_APP"
PROBE_FAILED=0
run_probe "$PROBE_APP" "$PROBE" x86_64 || PROBE_FAILED=1
if [ "$PROBE_FAILED" -eq 0 ]; then
    run_probe "$PROBE_APP" "$IMPORT_PROBE" x86_64 --source-root "$PROJECT_DIR" || PROBE_FAILED=1
fi
if [ "$PROBE_FAILED" -eq 0 ]; then
    run_probe "$PROBE_APP" "$LINK_PROBE" x86_64 || PROBE_FAILED=1
fi
retire_probe_app
[ "$PROBE_FAILED" -eq 0 ] || exit 1
echo 'Mac release link gate: PASS (arm64 and x86_64, 600 seconds each)'

# The app is notarised and stapled before it goes into the image, so the copy a user drags out
# carries its own ticket; the image then gets a submission of its own.
if [ "$RELEASE" -eq 1 ]; then
    IDENTITY_MANIFEST="${BEAMER_IDENTITY_MANIFEST:-$SCRIPT_DIR/identity-manifest.json}"
    CHANGELOG_FILE="${BEAMER_CHANGELOG:-$PROJECT_DIR/CHANGELOG.md}"
    if [ "$UPDATE_MANIFEST" -eq 1 ]; then
        python3 -B "$PROJECT_DIR/tools/mac_identity_manifest.py" \
            --update-manifest "$IDENTITY_MANIFEST" --changelog "$CHANGELOG_FILE" "$APP"
    fi
    python3 -B "$PROJECT_DIR/tools/mac_identity_manifest.py" --check "$IDENTITY_MANIFEST" "$APP"
    ditto -c -k --keepParent "$APP" "$STAGING_DIR/Beamer.zip"
    /bin/bash "$SCRIPT_DIR/notarise.sh" submit "$STAGING_DIR/Beamer.zip"
    xcrun stapler staple "$APP"
    ditto -c -k --keepParent "$APP" "$MAC_ZIP"
fi

# The window a downloader sees: Beamer, an arrow and Applications on a background that says what to
# do, laid out by dmgbuild so no Finder scripting (and no Automation prompt) is involved.
[ ! -e "$DMG" ] || { echo "$DMG already exists" >&2; exit 1; }
.venv/bin/python3 -m dmgbuild -s "$SCRIPT_DIR/dmg/settings.py" -D app="$APP" \
    -D background="$SCRIPT_DIR/dmg/background.png" "${BUNDLE_NAME:-Beamer}" "$DMG"

if [ "$RELEASE" -eq 1 ]; then
    if ! IFS= read -r verified_leaf < "$SIGNING_RESULT" || ! [[ "$verified_leaf" =~ ^[0-9A-F]{40}$ ]]; then
        echo 'unable to read the verified Developer ID certificate fingerprint for DMG signing' >&2
        exit 1
    fi
    signing_keychain_args=()
    if [ -n "${BEAMER_SIGN_KEYCHAIN:-}" ]; then
        signing_keychain_args=(--keychain "$BEAMER_SIGN_KEYCHAIN")
    fi
    if ! codesign ${signing_keychain_args[@]+"${signing_keychain_args[@]}"} --force --sign "$verified_leaf" --timestamp "$DMG"; then
        echo "signing failed for $DMG" >&2
        exit 1
    fi
    # Verify the image against the app's leaf, independently of its ticket.
    image_requirement="certificate leaf = H\"$verified_leaf\""
    codesign --verify --strict -R="$image_requirement" "$DMG"
    /bin/bash "$SCRIPT_DIR/notarise.sh" submit "$DMG"
    xcrun stapler staple "$DMG"
    xcrun stapler validate "$APP"
    xcrun stapler validate "$DMG"
    codesign --verify --strict -R="$image_requirement" "$DMG"
    spctl -a -vv "$APP"
    spctl -a -vv -t install "$DMG"
    mkdir -p "$RELEASE_DIR"
    cp "$MAC_ZIP" "$RELEASE_DIR/Beamer-$VERSION-mac.zip"
    cp "$DMG" "$RELEASE_DIR/Beamer-$VERSION.dmg"
    echo "Released Beamer $VERSION ($BEAMER_BUILD) at $RELEASE_DIR/Beamer-$VERSION.dmg"
else
    echo "Built Beamer $VERSION ($BEAMER_BUILD) at $DMG"
fi
