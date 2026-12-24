#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
for tool in flatpak flatpak-builder appstreamcli; do
    command -v "$tool" >/dev/null || { echo "$tool is required" >&2; exit 2; }
done
arch="${1:-$(flatpak --default-arch)}"
case "$arch" in
    x86_64|aarch64) ;;
    *) echo "Supported architectures: x86_64, aarch64" >&2; exit 2 ;;
esac
# Flatpak executes target binaries; Linux binfmt may provide QEMU emulation.
flatpak --version
flatpak-builder --version
if [ "$(flatpak --version)" = "Flatpak 1.18.2" ]; then
    echo "Flatpak 1.18.2 cannot copy a BaseApp on Fedora's SELinux filesystem (upstream #6818). Use 1.18.3 or later." >&2
    exit 2
fi
version="$(tr -d '\r\n' < VERSION)"
python3 tools/i18n_extract.py --check --complete
if [ -z "${SOURCE_DATE_EPOCH:-}" ]; then
    SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)"
fi
case "$SOURCE_DATE_EPOCH" in
    ''|*[!0-9]*) echo "SOURCE_DATE_EPOCH must be an integer" >&2; exit 2 ;;
esac
export SOURCE_DATE_EPOCH
source_sha="${BEAMER_SOURCE_SHA:-$(git rev-parse HEAD 2>/dev/null || true)}"
build_count="${BEAMER_BUILD_COUNT:-$(git rev-list --count HEAD 2>/dev/null || true)}"
if [[ ! "$source_sha" =~ ^[[:xdigit:]]{40}$ ]]; then
    echo "BEAMER_SOURCE_SHA must be a 40-character hexadecimal commit SHA (or available from git)" >&2
    exit 2
fi
if [[ ! "$build_count" =~ ^[0-9]+$ ]]; then
    echo "BEAMER_BUILD_COUNT must be an integer (or available from git)" >&2
    exit 2
fi
receipt="$root/SOURCE_SHA.json"
output="$root/dist/flatpak/$arch"
mkdir -p "$output"
trap 'mv -f "$receipt" "$output/SOURCE_SHA.json"' EXIT
printf '{\n  "source_sha": "%s",\n  "build_count": %s\n}\n' "$source_sha" "$build_count" > "$receipt"
flatpak-builder --user --arch="$arch" --install-deps-from=flathub --assumeyes \
    --override-source-date-epoch="$SOURCE_DATE_EPOCH" \
    --disable-rofiles-fuse --force-clean --repo="$output/repo" "$output/build" "$root/uk.co.kalkman.beamer.json"
appstreamcli validate --no-net "$output/build/files/share/metainfo/uk.co.kalkman.beamer.metainfo.xml"
python3 tools/flatpak_metadata.py flatpak/uk.co.kalkman.beamer.metainfo.xml VERSION \
    "$output/build/files/share/metainfo/uk.co.kalkman.beamer.metainfo.xml" --check
# Builder uses the SDK. Check the actual target runtime before exporting either architecture.
flatpak build --runtime --env=PYTHONNOUSERSITE=1 --env=LD_BIND_NOW=1 "$output/build" \
    python3 /app/share/beamer/flatpak/check_qt.py
flatpak build --runtime --env=PYTHONNOUSERSITE=1 "$output/build" \
    python3 /app/share/beamer/tools/dependency_licences.py --platform linux \
    --requirements /app/share/beamer/flatpak/requirements.txt > "$output/python-dependency-inventory.txt"
cmp "$output/python-dependency-inventory.txt" \
    "$output/build/files/share/licenses/uk.co.kalkman.beamer/python-dependency-inventory.txt"
for session in wayland x11; do
    flatpak build --runtime --env=PYTHONPATH=/app/share/beamer/win_app:/app/share/beamer \
        --env=PYTHONNOUSERSITE=1 --env=XDG_SESSION_TYPE="$session" "$output/build" \
        python3 /app/share/beamer/tools/flatpak_import_probe.py
done
bundle="$output/Beamer-$version-$arch.flatpak"
flatpak build-bundle --arch="$arch" --runtime-repo=https://flathub.org/repo/flathub.flatpakrepo \
    "$output/repo" "$bundle" uk.co.kalkman.beamer master
printf 'Bundle: %s\nBytes: ' "$bundle"
wc -c < "$bundle"
