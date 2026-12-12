#!/bin/bash
# PR71's NaN capture proof against a private headless mutter: its own session bus, runtime
# folder, HOME and state, so nothing reaches any real display or the user's session.
# Usage: run_nan_capture.sh <beamer source tree> [log dir]
set -u
here="$(cd "$(dirname "$0")" && pwd)"
src="$(cd "${1:?beamer source tree}" && pwd)"
logs="${2:-$here}"
work="$(mktemp -d /tmp/pr71-proof.XXXXXX)"
mkdir -m 700 "$work/rt" "$work/home" "$work/state"
ulimit -c 0
env -u DISPLAY -u WAYLAND_DISPLAY -u DBUS_SESSION_BUS_ADDRESS \
    HOME="$work/home" XDG_RUNTIME_DIR="$work/rt" XDG_STATE_HOME="$work/state" \
    XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=GNOME \
    timeout 120 dbus-run-session -- bash -c '
  mutter --headless --wayland --no-x11 --virtual-monitor 1600x900 --wayland-display pr71-wl \
      > "$2/mutter.log" 2>&1 &
  pid=$!
  for i in $(seq 1 50); do
    gdbus introspect --session --dest org.gnome.Mutter.InputCapture \
        --object-path /org/gnome/Mutter/InputCapture >/dev/null 2>&1 && break
    sleep 0.2
  done
  timeout 90 python3 -B "$0/nan_capture_proof.py" "$1"
  status=$?
  kill $pid 2>/dev/null
  wait $pid 2>/dev/null
  exit $status
' "$here" "$src" "$logs" 2>&1 | grep -v '^dbus-daemon\['
status=${PIPESTATUS[0]}
rm -rf "${work:?}" 2>/dev/null
exit "$status"
