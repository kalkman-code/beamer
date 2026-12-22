#!/usr/bin/env bash
# The X11 back ends against a real X server (tools/x11_proof.py says what is proved).
# By default, starts Xorg with the dummy + inputtest drivers (or falls back to Xvfb) on a free
# display (:90..:120), so it runs headless and never touches the desktop it is started from.
#
# Usage:
#   bash tools/x11_proof.sh [x11_proof.py args...]          # headless Xorg dummy or Xvfb
#   bash tools/x11_proof.sh key-routes                      # headless selected-key routing proof
#   bash tools/x11_proof.sh --existing-display [args...]    # attended run on current $DISPLAY
#
# Environment:
#   PYTHON                  Python 3 interpreter with win_app/requirements-linux.txt (default: python3)
#   BEAMER_X11_SERVER       auto (default), xorg, or xvfb
#   BEAMER_X11_USE_EXISTING 1 to use existing $DISPLAY (same as --existing-display)
#
# Exit status: 0 when every check passes.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
python="${PYTHON:-python3}"
server_mode="${BEAMER_X11_SERVER:-auto}"
use_existing="${BEAMER_X11_USE_EXISTING:-0}"

if [ "${1:-}" = "--existing-display" ]; then
    use_existing=1
    shift
fi

case "$server_mode" in
    auto|xorg|xvfb) ;;
    *) echo "Unknown BEAMER_X11_SERVER: $server_mode (expected auto, xorg, or xvfb)" >&2; exit 2 ;;
esac

if [ "$use_existing" = "1" ]; then
    if [ -z "${DISPLAY:-}" ]; then
        echo "--existing-display requires DISPLAY to be set on an active X11 desktop" >&2
        exit 2
    fi
    if [ "${XDG_SESSION_TYPE:-}" = "wayland" ]; then
        echo "Refusing --existing-display on a Wayland session (XDG_SESSION_TYPE=wayland); switch to an X11 session" >&2
        exit 2
    fi
    unset WAYLAND_DISPLAY
    XDG_SESSION_TYPE=x11 QT_QPA_PLATFORM=xcb "$python" -B "$here/x11_proof.py" "$@"
    exit $?
fi

number=""
for candidate in $(seq 90 120); do
    if [ ! -e "/tmp/.X11-unix/X$candidate" ] && [ ! -e "/tmp/.X$candidate-lock" ]; then
        number="$candidate"
        break
    fi
done
if [ -z "$number" ]; then
    echo "No free X11 display found in :90..:120" >&2
    exit 2
fi

server=""
work_dir=""
cleanup() {
    if [ -n "$server" ]; then
        kill "$server" 2>/dev/null || true
        wait "$server" 2>/dev/null || true
        server=""
    fi
    if [ -n "$work_dir" ]; then
        rm -rf "$work_dir" 2>/dev/null || true
        work_dir=""
    fi
}
trap cleanup EXIT INT TERM

find_xorg_module() {
    local subpath="$1"
    local base
    for base in /usr/lib64/xorg/modules /usr/lib/xorg/modules /usr/lib/*/xorg/modules; do
        if [ -f "$base/$subpath" ]; then
            return 0
        fi
    done
    return 1
}

wait_for_display() {
    local pid="$1"
    local disp="$2"
    local _i
    for _i in $(seq 50); do
        if ! kill -0 "$pid" 2>/dev/null; then
            return 1
        fi
        if [ -e "/tmp/.X11-unix/X$disp" ]; then
            if command -v xrandr >/dev/null 2>&1; then
                if DISPLAY=":$disp" xrandr --query >/dev/null 2>&1; then
                    return 0
                fi
            else
                return 0
            fi
        fi
        sleep 0.1
    done
    return 1
}

start_xorg_dummy() {
    local xorg_bin=""
    local candidate
    for candidate in /usr/libexec/Xorg /usr/bin/Xorg Xorg; do
        if command -v "$candidate" >/dev/null 2>&1; then
            xorg_bin="$candidate"
            break
        fi
    done
    if [ -z "$xorg_bin" ]; then
        return 1
    fi
    if ! find_xorg_module "drivers/dummy_drv.so" || ! find_xorg_module "input/inputtest_drv.so"; then
        return 1
    fi

    work_dir="$(mktemp -d "${TMPDIR:-/tmp}/beamer-x11-proof.XXXXXX")"
    local conf="$work_dir/xorg-dummy.conf"
    local log="$work_dir/xorg-dummy.log"
    cat << "EOF" > "$conf"
Section "ServerFlags"
    Option "AutoAddDevices" "false"
    Option "AutoEnableDevices" "false"
EndSection

Section "Device"
    Identifier "DummyDevice"
    Driver "dummy"
    VideoRam 256000
EndSection

Section "Monitor"
    Identifier "DummyMonitor0"
    HorizSync 30.0-130.0
    VertRefresh 50.0-150.0
EndSection

Section "Screen"
    Identifier "DummyScreen"
    Device "DummyDevice"
    Monitor "DummyMonitor0"
    DefaultDepth 24
    SubSection "Display"
        Viewport 0 0
        Depth 24
        Modes "1920x1080"
    EndSubSection
EndSection

Section "InputDevice"
    Identifier "DummyPointer"
    Driver "inputtest"
EndSection

Section "InputDevice"
    Identifier "DummyKeyboard"
    Driver "inputtest"
EndSection

Section "ServerLayout"
    Identifier "DummyLayout"
    Screen 0 "DummyScreen"
    InputDevice "DummyPointer" "CorePointer"
    InputDevice "DummyKeyboard" "CoreKeyboard"
EndSection
EOF
    "$xorg_bin" ":$number" -config "$conf" -logfile "$log" -nolisten tcp -noreset >/dev/null 2>&1 &
    server=$!
    if ! wait_for_display "$server" "$number"; then
        if [ "$server_mode" = "xorg" ] && [ -f "$log" ]; then
            tail -n 30 "$log" >&2 || true
        fi
        cleanup
        return 1
    fi
    if command -v xrandr >/dev/null 2>&1; then
        # Two RandR outputs with 960x1080 resolution side by side.
        DISPLAY=":$number" xrandr --newmode "960x1080" 86.94 960 1024 1128 1296 1080 1081 1084 1118 -HSync +Vsync >/dev/null 2>&1 || true
        DISPLAY=":$number" xrandr --addmode DUMMY0 960x1080 >/dev/null 2>&1 || true
        DISPLAY=":$number" xrandr --addmode DUMMY1 960x1080 >/dev/null 2>&1 || true
        DISPLAY=":$number" xrandr --output DUMMY0 --mode 960x1080 --pos 0x0 --output DUMMY1 --mode 960x1080 --pos 960x0 >/dev/null 2>&1 || true
    fi
    return 0
}

start_xvfb() {
    command -v Xvfb >/dev/null 2>&1 || return 1
    Xvfb ":$number" -screen 0 1920x1080x24 -nolisten tcp -noreset >/dev/null 2>&1 &
    server=$!
    if ! wait_for_display "$server" "$number"; then
        cleanup
        return 1
    fi
    if command -v xrandr >/dev/null 2>&1; then
        # Attach monitor A to Xvfb's sole RandR output (normally "screen") so RandR 1.5
        # exposes exactly two 960x1080 logical monitors (A and B) instead of leaving the
        # original 1920x1080 output beside them.
        local primary_output
        primary_output="$(DISPLAY=":$number" xrandr --query 2>/dev/null | awk '/ connected/{print $1; exit}')"
        primary_output="${primary_output:-screen}"
        DISPLAY=":$number" xrandr --setmonitor A 960/254x1080/286+0+0 "$primary_output" >/dev/null 2>&1 \
            || DISPLAY=":$number" xrandr --setmonitor A 960/254x1080/286+0+0 none >/dev/null 2>&1 || true
        DISPLAY=":$number" xrandr --setmonitor B 960/254x1080/286+960+0 none >/dev/null 2>&1 || true
    fi
    return 0
}

started=0
if [ "$server_mode" != "xvfb" ]; then
    if start_xorg_dummy; then
        started=1
    elif [ "$server_mode" = "xorg" ]; then
        echo "Failed to start Xorg with dummy + inputtest drivers on :$number" >&2
        exit 2
    else
        echo "NOTE Xorg dummy driver unavailable or refused to start; falling back to Xvfb" >&2
    fi
fi

if [ "$started" -eq 0 ]; then
    if ! start_xvfb; then
        echo "Neither Xorg (dummy + inputtest drivers) nor Xvfb could be started" >&2
        exit 2
    fi
fi

unset WAYLAND_DISPLAY
DISPLAY=":$number" XDG_SESSION_TYPE=x11 QT_QPA_PLATFORM=xcb BEAMER_TEST_XVFB=1 \
    "$python" -B "$here/x11_proof.py" "$@"
