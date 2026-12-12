#!/bin/bash
# Runs Beamer's XWayland effect helper in the nested session and feeds it one effect.
S=${BEAMER_KDE_TESTBED_ROOT:?Set BEAMER_KDE_TESTBED_ROOT to the testbed folder}
export DBUS_SESSION_BUS_ADDRESS="$(cat "$S/bus-address")" XDG_CURRENT_DESKTOP=KDE XDG_SESSION_TYPE=wayland WAYLAND_DISPLAY=kde-test
export DISPLAY="${1:-:1}" QT_QPA_PLATFORM=xcb PYTHONPATH="$S/src/win_app:$S/src"
{ echo '{"op":"effect_configure","style":"ripple","colour":"#ff8800","length":"long","size":"large"}'
  echo '{"op":"push","edge":"right","pressure":0.9,"crossed":false}'
  sleep "${2:-8}"
  echo '{"op":"stop"}'; } | "$S/venv/bin/python" -c "import effect_overlay_x11 as e; raise SystemExit(e.run_helper())" > "$S/logs/overlay.out" 2>&1
