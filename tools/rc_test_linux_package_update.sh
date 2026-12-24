#!/usr/bin/env bash
# Installs the previous release, updates it to the new package, then removes it, checking the files,
# the replaced program and the beamerd service steps. Run as root in a disposable ubuntu:24.04 (deb)
# or fedora:44 (rpm) container: it replaces systemctl with a recorder, as no service manager runs there.
#   rc_test_linux_package_update.sh <deb|rpm> <previous package> <new package>
set -euo pipefail

format=${1:?usage: rc_test_linux_package_update.sh <deb|rpm> <previous package> <new package>}
previous=$(realpath "${2:?previous package}")
new=$(realpath "${3:?new package}")
fail() { echo "UPDATE TEST FAILED: $*" >&2; exit 1; }
[[ -f /.dockerenv || -f /run/.containerenv ]] || fail "run this in a disposable container"
. /etc/os-release
case "$format:$ID:$VERSION_ID" in
    deb:ubuntu:24.04)
        export DEBIAN_FRONTEND=noninteractive
        install_package() { apt-get install -y -q --no-install-recommends "$1" >/dev/null; }
        remove_package() { apt-get remove -y -q beamer >/dev/null; }
        package_version() { dpkg-deb --field "$1" Version; }
        installed_version() { dpkg-query -W -f '${Version}' beamer; }
        is_installed() { [[ "$(dpkg-query -W -f '${db:Status-Status}' beamer 2>/dev/null)" == installed ]]; }
        restarted='restart .*beamerd\.service'
        stopped='stop .*beamerd\.service'
        apt-get update -q >/dev/null
        apt-get install -y -q --no-install-recommends systemd >/dev/null
        printf '#!/bin/sh\nexit 0\n' > /usr/sbin/policy-rc.d
        chmod 755 /usr/sbin/policy-rc.d ;;
    rpm:fedora:44)
        install_package() { dnf install -y -q "$1" >/dev/null; }
        remove_package() { dnf remove -y -q beamer >/dev/null; }
        package_version() { rpm -qp --qf '%{VERSION}-%{RELEASE}' "$1"; }
        installed_version() { rpm -q --qf '%{VERSION}-%{RELEASE}' beamer; }
        is_installed() { rpm -q beamer >/dev/null; }
        restarted='beamerd\.service.*needs-restart'
        stopped='disable .*--now.*beamerd\.service'
        dnf install -y -q systemd >/dev/null ;;
    *) fail "use deb on ubuntu:24.04 or rpm on fedora:44, not $format on $ID $VERSION_ID" ;;
esac
! is_installed || fail "Beamer is already installed"
[[ "$(package_version "$previous")" != "$(package_version "$new")" ]] || fail "both packages have the same version"

calls=$(mktemp)
mkdir -p /run/systemd/system
systemctl=$(command -v systemctl)
rm "$systemctl"
cat > "$systemctl" <<EOF
#!/bin/sh
echo "\$*" >> "$calls"
case " \$* " in
    *" is-enabled "*) echo enabled ;;
    *" is-active "*) echo active ;;
esac
EOF
chmod 755 "$systemctl"

check_app() {
    PYTHONDONTWRITEBYTECODE=1 /usr/bin/beamerd --help >/dev/null
    QT_QPA_PLATFORM=offscreen /usr/bin/beamer --help >/dev/null
    test -f /usr/lib/systemd/system/beamerd.service
    test -f /usr/share/applications/uk.co.kalkman.beamer.desktop
}

install_package "$previous"
[[ "$(installed_version)" == "$(package_version "$previous")" ]] || fail "the previous version did not install"
check_app
mkdir -p /etc/beamerd
echo '# kept by the update test' > /etc/beamerd/actions.toml
exec 9< /usr/lib/beamer/Beamer
before=$(stat -c '%d:%i' /usr/lib/beamer/Beamer)

: > "$calls"
install_package "$new"
[[ "$(installed_version)" == "$(package_version "$new")" ]] || fail "the update did not install"
[[ "$(stat -c '%d:%i' /usr/lib/beamer/Beamer)" != "$before" ]] || fail "a running Beamer could not notice the update"
exec 9<&-
grep -Eq "$restarted" "$calls" || { cat "$calls"; fail "the update did not restart beamerd"; }
check_app
[[ -z "$(find /usr/lib/beamer -name '*.dpkg-new' -o -name '*.dpkg-tmp' -o -name '*.rpmnew' -o -name '*.rpmsave')" ]] \
    || fail "the update left unfinished files"

: > "$calls"
remove_package
! is_installed || fail "Beamer is still installed"
grep -Eq "$stopped" "$calls" || { cat "$calls"; fail "removal did not stop beamerd"; }
for path in /usr/bin/beamer /usr/bin/beamerd /usr/lib/beamer /usr/lib/beamer-server \
        /usr/lib/systemd/system/beamerd.service /usr/share/applications/uk.co.kalkman.beamer.desktop; do
    [[ ! -e "$path" ]] || fail "removal left $path"
done
grep -q 'kept by the update test' /etc/beamerd/actions.toml || fail "removal deleted the server settings"
rm -r /etc/beamerd
echo "update test ok: $format $(basename "$previous") to $(basename "$new"), then removed"
