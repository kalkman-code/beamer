#!/usr/bin/env bash
set -euo pipefail
bundle=$(realpath "${1:?usage: smoke_linux_package.sh bundle.flatpak expected-version}")
version=${2:?expected version}
root=$(cd "$(dirname "$0")/.." && pwd)
test -f "$bundle"
name="linuxpkg-flatpak-$(date +%s)-$$"
created=false
cleanup() {
    if "$created"; then
        docker rm -f "${name:?}"
    fi
}
trap cleanup EXIT
# Nested Flatpak needs SYS_ADMIN for namespaces and NET_ADMIN for its private loopback.
# No host mounts, host namespaces, devices or published ports enter this container.
docker create --name "$name" --cap-add SYS_ADMIN --cap-add NET_ADMIN --security-opt seccomp=unconfined \
    --security-opt apparmor=unconfined ubuntu:24.04 sleep infinity
created=true
docker start "$name"
docker exec "$name" bash -ec '
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y --no-install-recommends flatpak dbus-x11 xvfb weston x11-utils ca-certificates
    install -d /home/smoke/hook
    install -d -m 700 /run/user/0
    mkdir -p /run/dbus
    dbus-daemon --system --fork
'
docker cp "$bundle" "$name:/home/smoke/beamer.flatpak"
docker cp "$root/tools/linux_package_smoke.py" "$name:/home/smoke/hook/sitecustomize.py"
docker exec -e HOME=/home/smoke -e XDG_RUNTIME_DIR=/run/user/0 "$name" \
    dbus-run-session -- bash -ec '
        flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
        flatpak install --user -y --noninteractive /home/smoke/beamer.flatpak
        flatpak info --user uk.co.kalkman.beamer
    '
docker network disconnect bridge "$name"
for session in x11 wayland; do
    docker exec -e HOME=/home/smoke -e XDG_RUNTIME_DIR=/run/user/0 \
        "$name" dbus-run-session -- bash -ec '
        session=$1
        version=$2
        if [ "$session" = x11 ]; then
            Xvfb :99 -screen 0 1280x900x24 -nolisten tcp > /home/smoke/xvfb.log 2>&1 &
            display_pid=$!
            export DISPLAY=:99 QT_QPA_PLATFORM=xcb
            unset WAYLAND_DISPLAY
        else
            weston --backend=headless-backend.so --socket=wayland-linuxpkg \
                --idle-time=0 --width=1280 --height=900 > /home/smoke/weston.log 2>&1 &
            display_pid=$!
            export WAYLAND_DISPLAY=wayland-linuxpkg QT_QPA_PLATFORM=wayland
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
        flatpak run --user --filesystem=/home/smoke/hook:ro \
            --env=XDG_SESSION_TYPE="$session" --env=QT_QPA_PLATFORM="$QT_QPA_PLATFORM" \
            --env=BEAMER_SMOKE_EXPECTED_VERSION="$version" \
            --env=PYTHONPATH=/home/smoke/hook:/app/share/beamer/win_app:/app/share/beamer \
            uk.co.kalkman.beamer > "/home/smoke/$session.log" 2>&1 &
        app_pid=$!
        (sleep 60; kill "$app_pid" 2>/dev/null || true) &
        watchdog=$!
        rc=0
        wait "$app_pid" || rc=$?
        kill "$watchdog" 2>/dev/null || true
        wait "$watchdog" 2>/dev/null || true
        cat "/home/smoke/$session.log"
        test "$(grep -c "^LINUXPKG " "/home/smoke/$session.log")" = 1
        grep -q "^LINUXPKG {\"passed\": true," "/home/smoke/$session.log"
        exit "$rc"
    ' bash "$session" "$version"
done
