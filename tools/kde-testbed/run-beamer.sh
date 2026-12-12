#!/bin/bash
# Beamer from the rc20 source checkout, inside the nested Plasma session, with config and state of its own.
S=${BEAMER_KDE_TESTBED_ROOT:?Set BEAMER_KDE_TESTBED_ROOT to the testbed folder}
export DBUS_SESSION_BUS_ADDRESS="$(cat "$S/bus-address")"
export XDG_CURRENT_DESKTOP=KDE XDG_SESSION_TYPE=wayland WAYLAND_DISPLAY=kde-test QT_QPA_PLATFORM=wayland
export XDG_CONFIG_HOME="$S/xdg/config" XDG_STATE_HOME="$S/xdg/state"
export PYTHONPATH="$S/src/win_app:$S/src" BEAMER_DEBUG=1
mkdir -p "$XDG_CONFIG_HOME" "$XDG_STATE_HOME"
exec "$S/venv/bin/python" "$S/src/win_app/kvm_bridge_win.py" "$@"
