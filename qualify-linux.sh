#!/usr/bin/env bash
set -euo pipefail
payload=$(realpath "${1:?completed Flatpak build archive}")
mode=${3:-all}
[[ $mode == all || $mode == native || $mode == ownership ]]
root=$(cd "$(dirname "$0")" && pwd)
version=$(tr -d '[:space:]' < "$root/VERSION")
out=${2:?evidence output path}
mkdir -p "$out"
mkdir -p "$out/historic/core"
git -C "$root" show v1.5.14:core/protocol.py > "$out/historic/core/protocol.py"
git -C "$root" show v1.5.14:core/link.py > "$out/historic/core/link.py"
sha256sum "$out/historic/core/protocol.py" "$out/historic/core/link.py" "$root/mac_app/bridge.py" > "$out/historic-fixtures.sha256"
name="prooflinux4-flatpak-$(date +%s)-$$"
created=false
cleanup() {
    if "$created"; then
        docker cp "$name:/home/smoke/evidence/." "$out/" || true
        docker rm -f "${name:?}"
    fi
}
trap cleanup EXIT
docker create --name "$name" --cap-add SYS_ADMIN --cap-add NET_ADMIN \
    --security-opt seccomp=unconfined --security-opt apparmor=unconfined ubuntu:24.04 sleep infinity
created=true
docker start "$name"
docker exec "$name" bash -ec '
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y --no-install-recommends flatpak dbus-x11 xvfb weston x11-utils ca-certificates appstream python3 librsvg2-common
    install -d /home/smoke/hook/fixtures/core /home/smoke/hook/fixtures/win_app /home/smoke/hook/fixtures/mac_app /home/smoke/evidence
    install -d -m 700 /run/user/0
    mkdir -p /run/dbus
    dbus-daemon --system --fork
'
if [[ $payload == *.flatpak ]]; then
    docker cp "$payload" "$name:/home/smoke/beamer.flatpak"
else
    docker cp "$payload" "$name:/home/smoke/build.tar.gz"
fi
docker cp "$root/docs/PROOFLINUX4-02-11-2026/sitecustomize.py" "$name:/home/smoke/hook/sitecustomize.py"
docker cp "$root/docs/PROOFLINUX4-02-11-2026/module.py" "$name:/home/smoke/hook/module.py"
docker cp "$root/tools/flatpak_metadata.py" "$name:/home/smoke/hook/flatpak_metadata.py"
docker cp "$root/flatpak/uk.co.kalkman.beamer.metainfo.xml" "$name:/home/smoke/hook/metainfo.xml"
docker cp "$root/VERSION" "$name:/home/smoke/hook/VERSION"
docker cp "$root/uk.co.kalkman.beamer.json" "$name:/home/smoke/hook/fixtures/uk.co.kalkman.beamer.json"
docker cp "$root/mac_app/bridge.py" "$name:/home/smoke/hook/fixtures/mac_app/bridge.py"
docker cp "$out/historic" "$name:/home/smoke/hook/fixtures/historic"
docker cp "$root/core/tests" "$name:/home/smoke/hook/fixtures/core/tests"
docker cp "$root/win_app/tests" "$name:/home/smoke/hook/fixtures/win_app/tests"
docker exec -e HOME=/home/smoke -e XDG_RUNTIME_DIR=/run/user/0 "$name" \
    dbus-run-session -- bash -ec '
        flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
        if [ -f /home/smoke/build.tar.gz ]; then
            mkdir -p /home/smoke/build
            tar -C /home/smoke/build -xzf /home/smoke/build.tar.gz
            flatpak build-export --arch=x86_64 /home/smoke/repo /home/smoke/build master
            flatpak build-bundle --arch=x86_64 --runtime-repo=https://flathub.org/repo/flathub.flatpakrepo \
                /home/smoke/repo /home/smoke/beamer.flatpak uk.co.kalkman.beamer master
        fi
        flatpak install --user -y --noninteractive /home/smoke/beamer.flatpak
        flatpak info --user uk.co.kalkman.beamer
        flatpak run --user --command=cat uk.co.kalkman.beamer \
            /app/share/metainfo/uk.co.kalkman.beamer.metainfo.xml > /home/smoke/evidence/metainfo.xml
        appstreamcli validate --no-net /home/smoke/evidence/metainfo.xml
        python3 /home/smoke/hook/flatpak_metadata.py /home/smoke/hook/metainfo.xml /home/smoke/hook/VERSION \
            /home/smoke/evidence/metainfo.xml --check
        flatpak run --user --command=python3 uk.co.kalkman.beamer \
            /app/share/beamer/tools/dependency_licences.py --platform linux \
            --requirements /app/share/beamer/flatpak/requirements.txt > /home/smoke/evidence/dependency-inventory.txt
        flatpak run --user --command=cat uk.co.kalkman.beamer \
            /app/share/licenses/uk.co.kalkman.beamer/python-dependency-inventory.txt > /home/smoke/evidence/packaged-dependency-inventory.txt
        cmp /home/smoke/evidence/dependency-inventory.txt /home/smoke/evidence/packaged-dependency-inventory.txt
        for session in x11 wayland; do
            flatpak run --user --command=python3 --env=XDG_SESSION_TYPE="$session" \
                --env=PYTHONPATH=/app/share/beamer/win_app:/app/share/beamer \
                uk.co.kalkman.beamer /app/share/beamer/tools/flatpak_import_probe.py
        done
    '
docker exec -e HOME=/home/smoke -e XDG_RUNTIME_DIR=/run/user/0 "$name" \
    dbus-run-session -- flatpak run --user --command=sh --filesystem=/home/smoke/hook \
    uk.co.kalkman.beamer -ec '
        for file in /app/share/beamer/win_app/*; do
            target=/home/smoke/hook/fixtures/win_app/$(basename "$file")
            if [ ! -e "$target" ]; then ln -s "$file" "$target"; fi
        done
    '
docker cp "$name:/home/smoke/beamer.flatpak" "$out/Beamer-$version-x86_64.flatpak"
sha256sum "$out/Beamer-$version-x86_64.flatpak" > "$out/SHA256SUMS"
docker network disconnect bridge "$name"
if [[ $mode == ownership ]]; then
    bash "$root/docs/PROOFLINUX4-02-11-2026/run-owner.sh" "$name"
    exit $?
fi
overall=0
for session in x11 wayland; do
    rc=0
    docker exec -e HOME=/home/smoke -e XDG_RUNTIME_DIR=/run/user/0 \
        "$name" dbus-run-session -- bash -ec '
        session=$1
        version=$2
        mode=$3
        if [ "$session" = x11 ]; then
            Xvfb :99 -screen 0 1280x1000x24 -nolisten tcp > /home/smoke/evidence/xvfb.log 2>&1 &
            display_pid=$!
            export DISPLAY=:99 QT_QPA_PLATFORM=xcb
            unset WAYLAND_DISPLAY
        else
            weston --backend=headless-backend.so --socket=wayland-prooflinux4 \
                --idle-time=0 --width=1280 --height=1000 > /home/smoke/evidence/weston.log 2>&1 &
            display_pid=$!
            export WAYLAND_DISPLAY=wayland-prooflinux4 QT_QPA_PLATFORM=wayland
            unset DISPLAY
        fi
        trap "kill $display_pid; wait $display_pid || true" EXIT
        for attempt in $(seq 1 100); do
            kill -0 "$display_pid"
            if [ "$session" = x11 ]; then
                xdpyinfo >/dev/null 2>&1 && break
            elif [ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]; then
                break
            fi
            sleep 0.1
        done
        overall=0
        for peers in 0 1 4; do
            for reuse in 0 1; do
                label="$session-$peers-$reuse"
                if [ "$reuse" = 0 ]; then
                    rm -rf /home/smoke/hook/profile
                fi
                rc=0
                timeout --foreground --kill-after=10s 240s flatpak run --user --filesystem=/home/smoke/hook \
                    --env=XDG_SESSION_TYPE="$session" --env=QT_QPA_PLATFORM="$QT_QPA_PLATFORM" \
                    --env=BEAMER_PROOF_VERSION="$version" --env=BEAMER_PROOF_PEERS="$peers" \
                    --env=BEAMER_PROOF_REUSE="$reuse" \
                    --env=PYTHONPATH=/home/smoke/hook:/app/share/beamer/win_app:/app/share/beamer \
                    uk.co.kalkman.beamer --config /home/smoke/hook/profile/settings.json \
                    > "/home/smoke/evidence/$label.log" 2>&1 || rc=$?
                printf "%s\n" "$rc" > "/home/smoke/evidence/$label.exit"
                grep "^PROOFLINUX4 " "/home/smoke/evidence/$label.log" || true
                if [ "$rc" != 0 ] || [ "$(grep -c "^PROOFLINUX4 " "/home/smoke/evidence/$label.log")" != 1 ]; then
                    overall=1
                fi
            done
        done
        for module in test_settings_ledger test_settings_layout_acceptance \
            core.tests.test_flatpak_libei_path core.tests.test_ghlinux_arrival core.tests.test_libei_loading \
            core.tests.test_arrival_grace core.tests.test_arrival_peer_identity core.tests.test_ghlinux_devices \
            test_wayland_sender core.tests.test_ghlinux_clipboard core.tests.test_mixed_clipboard_capabilities \
            test_sender_clipboard test_linux_desktop test_linux_permissions; do
            if [ "$mode" = native ]; then break; fi
            label="$session-$module"
            rc=0
            timeout --foreground --kill-after=10s 1200s flatpak run --user --filesystem=/home/smoke/hook \
                --command=python3 --env=XDG_SESSION_TYPE="$session" --env=QT_QPA_PLATFORM="$QT_QPA_PLATFORM" \
                --env=PYTHONDONTWRITEBYTECODE=1 \
                --env=PYTHONPATH=/app/share/beamer/win_app:/app/share/beamer \
                uk.co.kalkman.beamer /home/smoke/hook/module.py "$module" \
                > "/home/smoke/evidence/$label.log" 2>&1 || rc=$?
            printf "%s\n" "$rc" > "/home/smoke/evidence/$label.exit"
            grep "^PROOFLINUX4_MODULE " "/home/smoke/evidence/$label.log" || true
            if [ "$rc" != 0 ] || [ "$(grep -c "^PROOFLINUX4_MODULE " "/home/smoke/evidence/$label.log")" != 1 ]; then
                overall=1
            fi
        done
        exit "$overall"
    ' bash "$session" "$version" "$mode" || rc=$?
    printf '%s\n' "$rc" > "$out/$session.exit"
    if [[ $rc != 0 ]]; then overall=1; fi
done
exit "$overall"
