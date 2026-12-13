#!/usr/bin/env bash
set -euo pipefail
src=${1:?source directory under /work}
case "$src" in /work/src-*) ;; *) echo "Refusing source outside /work/src-*" >&2; exit 1;; esac
dnf install -y --setopt=install_weak_deps=False flatpak flatpak-builder appstream git tar gzip diffutils >/dev/null
if [ "$(flatpak --version)" = 'Flatpak 1.18.2' ]; then
    dnf --enablerepo=updates-testing upgrade -y flatpak >/dev/null
fi
flatpak --version
flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
cd "$src"
bash tools/build_flatpak.sh "${2:-$(flatpak --default-arch)}"
