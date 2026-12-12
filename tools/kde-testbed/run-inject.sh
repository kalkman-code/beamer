#!/bin/bash
S=${BEAMER_KDE_TESTBED_ROOT:?Set BEAMER_KDE_TESTBED_ROOT to the testbed folder}
export DBUS_SESSION_BUS_ADDRESS="$(cat "$S/bus-address")" XDG_CURRENT_DESKTOP=KDE XDG_SESSION_TYPE=wayland WAYLAND_DISPLAY=kde-test
export XDG_CONFIG_HOME="$S/xdg-i/config" XDG_STATE_HOME="$S/xdg-i/state" B_SRC="$S/src"
mkdir -p "$XDG_CONFIG_HOME" "$XDG_STATE_HOME"
exec "$S/venv/bin/python" -u "$S/inject-harness.py" "$@"
