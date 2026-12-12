#!/bin/bash
S=${BEAMER_KDE_TESTBED_ROOT:?Set BEAMER_KDE_TESTBED_ROOT to the testbed folder}
export DBUS_SESSION_BUS_ADDRESS="$(cat "$S/bus-address")"
export XDG_CURRENT_DESKTOP=KDE XDG_SESSION_TYPE=wayland WAYLAND_DISPLAY=kde-test QT_QPA_PLATFORM=wayland
export XDG_CONFIG_HOME="$S/xdg-h/config" XDG_STATE_HOME="$S/xdg-h/state" B_SRC="$S/src"
mkdir -p "$XDG_CONFIG_HOME" "$XDG_STATE_HOME"
exec "$S/venv/bin/python" -u "$S/harness.py" "$@"
