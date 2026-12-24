#!/usr/bin/env bash
# Builds the release .deb or .rpm inside a disposable container, as .github/workflows/linux-packages.yml
# does on its runners: the same dependency lists, a fresh venv from win_app/requirements-linux.txt plus
# pyinstaller, cryptography and packaging, packaging/linux/build.py, then the workflow's inspect, install
# and smoke checks. It adds what a release needs: the build receipt must name the checkout's commit and
# commit count, the installed app must carry the same SOURCE_SHA.json, and the package is copied out
# under its release name, Beamer-<version>-<arch>.<deb|rpm>, with build.json and a .sha256 beside it.
#
# Run as root in ubuntu:24.04 (deb) or fedora:44 (rpm), with a full-history checkout (the build number
# is the commit count) mounted under /work:
#   rc_build_linux_packages_container.sh <deb|rpm> /work/src-<name> /work/out-<name> [/work/<previous release package>]
# With the previous package it also runs tools/rc_test_linux_package_update.sh before the install checks.
set -euo pipefail

format=${1:?usage: rc_build_linux_packages_container.sh <deb|rpm> /work/src-<name> /work/out-<name>}
src=${2:?source directory under /work}
out=${3:?new output directory under /work}
previous=${4:-}
[[ -z "$previous" || -f "$previous" ]] || { echo "Previous package not found: $previous" >&2; exit 1; }
case "$src" in /work/src-*) ;; *) echo "Refusing source outside /work/src-*" >&2; exit 1 ;; esac
case "$out" in /work/out-*) ;; *) echo "Refusing output outside /work/out-*" >&2; exit 1 ;; esac
[[ ! -e "$out" ]] || { echo "Refusing to reuse $out" >&2; exit 1; }
. /etc/os-release
case "$format:$ID:$VERSION_ID" in
    deb:ubuntu:24.04)
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -q >/dev/null
        apt-get install -y -q --no-install-recommends \
            ca-certificates git python3 python3-venv python3-dev build-essential cmake pkg-config \
            qt6-base-dev libx11-dev libxrandr-dev libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev \
            libei1 libxkbcommon-x11-0 libxcb-cursor0 libopus0 dpkg-dev pipewire-bin >/dev/null ;;
    rpm:fedora:44)
        dnf install -y -q \
            ca-certificates git python3 python3-devel gcc-c++ cmake pkgconf-pkg-config \
            qt6-qtbase-devel libX11-devel libXrandr-devel gstreamer1-devel \
            gstreamer1-plugins-base-devel libei libxkbcommon-x11 xcb-util-cursor \
            opus rpm-build rpmdevtools systemd-rpm-macros pipewire-utils >/dev/null ;;
    *) echo "Build deb on ubuntu:24.04 and rpm on fedora:44, not $format on $ID $VERSION_ID" >&2; exit 1 ;;
esac
git config --global --add safe.directory "$src"
cd "$src"
[[ "$(git rev-parse --is-shallow-repository)" == false ]] || { echo "A shallow checkout gives the wrong build number" >&2; exit 1; }
sha=$(git rev-parse HEAD)
count=$(git rev-list --count HEAD)
version=$(tr -d '[:space:]' < VERSION)
echo "Building Beamer $version ($count) $format from $sha"

venv=$(mktemp -d)/venv
python3 -m venv "$venv"
"$venv/bin/pip" install -q --no-cache-dir -r win_app/requirements-linux.txt pyinstaller cryptography packaging
work=$(mktemp -d)/beamer-$format
"$venv/bin/python" packaging/linux/build.py --format "$format" --output "$work"

package=$(find "$work/package" -maxdepth 1 -name "beamer-*.$format" -print -quit)
test -f "$package"
if [[ -n "$previous" ]]; then
    bash tools/rc_test_linux_package_update.sh "$format" "$previous" "$package"
else
    echo "UPDATE TEST NOT RUN: no previous package given"
fi
if [[ "$format" == deb ]]; then
    dpkg-deb --info "$package"
    dpkg-deb --contents "$package" > "$work/contents.txt"
    head -n 40 "$work/contents.txt"
    apt-get install -y -q "$package" >/dev/null
else
    rpm -qip "$package"
    rpm -qlp "$package" > "$work/contents.txt"
    head -n 40 "$work/contents.txt"
    dnf install -y -q "$package" >/dev/null
fi
test -x /usr/bin/beamer
test -x /usr/bin/beamerd
test -f /usr/share/applications/uk.co.kalkman.beamer.desktop
test -f /usr/lib/systemd/system/beamerd.service
missing=$(ldd /usr/lib/beamer/_internal/libheadless-viewer.so | grep 'not found' || true)
[[ -z "$missing" ]] || { echo "$missing"; exit 1; }
/usr/bin/beamerd --help >/dev/null
QT_QPA_PLATFORM=offscreen /usr/bin/beamer --help >/dev/null

python3 - "$work/build.json" /usr/lib/beamer/_internal/SOURCE_SHA.json "$sha" "$count" "$version" "$package" <<'PY'
import hashlib, json, sys
build_json, installed_receipt, sha, count, version, package = sys.argv[1:]
build = json.load(open(build_json))
receipt = json.load(open(installed_receipt))
digest = hashlib.sha256(open(package, "rb").read()).hexdigest()
problems = [name for name, ok in (
    ("build.json sourceSHA", build["sourceSHA"] == sha),
    ("build.json buildCount", build["buildCount"] == int(count)),
    ("build.json version", build["version"] == version),
    ("build.json sha256", build["sha256"] == digest),
    ("not a private build", build["privateQualification"] is False),
    ("installed SOURCE_SHA.json source_sha", receipt.get("source_sha") == sha),
    ("installed SOURCE_SHA.json build_count", receipt.get("build_count") == int(count)),
) if not ok]
if problems:
    sys.exit("Release receipt check failed: " + ", ".join(problems))
print(f"receipt ok: {sha} build {count}")
PY

arch=$(uname -m)
name="Beamer-$version-$arch.$format"
mkdir -p "$out"
cp "$package" "$out/$name"
cp "$work/build.json" "$out/$name.build.json"
(cd "$out" && sha256sum "$name" > "$name.sha256")
cat "$out/$name.sha256"
echo "RELEASE PACKAGE $out/$name"
