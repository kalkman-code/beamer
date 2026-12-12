#!/bin/bash
# Full-screen GNOME Connections against Beamer's Wayland capture on a private headless
# mutter. Own session bus, runtime folder, HOME and state; a private Xvnc on localhost only is the
# remote desktop Connections shows. Nothing reaches a real display or the user's session.
# Usage: run_fullscreen_capture.sh <beamer source tree> <log dir> [cases]
# COMPOSITOR=gnome-shell runs the real shell (headless) instead of plain mutter. SOURCE_SHA names the
# commit the source tree was exported from, for the log.
set -u
here="$(cd "$(dirname "$0")" && pwd)"
src="$(cd "${1:?beamer source tree}" && pwd)"
logs="$(mkdir -p "${2:?log dir}" && cd "$2" && pwd)"
cases="${3:-ABCD}"
compositor="${COMPOSITOR:-mutter}"
extra=""
# Unsafe mode only in this private shell: the proof reads window state and takes screenshots with it.
[ "$compositor" = gnome-shell ] && extra="--unsafe-mode"
work="$(mktemp -d /tmp/linux160-proof.XXXXXX)"
mkdir -m 700 "$work/rt" "$work/home" "$work/state"
mkdir -p "$work/home/.config/glib-2.0/settings"
# Connections' and the shell's first-run welcomes are modal and would sit over the remote desktop.
printf '[org/gnome/Connections]\nfirst-run=false\n\n[org/gnome/shell]\nwelcome-dialog-last-shown-version='"'"'99'"'"'\n' \
    > "$work/home/.config/glib-2.0/settings/keyfile"
ulimit -c 0
# The proof paints and reads display :57's root window: refuse to run if anything else holds it.
if [ -e /tmp/.X11-unix/X57 ] || [ -e /tmp/.X57-lock ] || ss -ltn 2>/dev/null | grep -q ':5957 '; then
    echo "VERDICT INCONCLUSIVE: display :57 or port 5957 is already in use" | tee "$logs/proof.log"
    rm -rf "${work:?}"
    exit 2
fi
Xvnc :57 -rfbport 5957 -localhost -SecurityTypes None -geometry 1280x720 -nolisten tcp \
    > "$logs/xvnc.log" 2>&1 &
xvnc=$!
for i in $(seq 1 25); do [ -S /tmp/.X11-unix/X57 ] && break; sleep 0.2; done
if ! kill -0 "$xvnc" 2>/dev/null || [ ! -S /tmp/.X11-unix/X57 ]; then
    echo "VERDICT INCONCLUSIVE: this run's Xvnc did not start" | tee "$logs/proof.log"
    kill "$xvnc" 2>/dev/null
    rm -rf "${work:?}"
    exit 2
fi
env -u DISPLAY -u WAYLAND_DISPLAY -u DBUS_SESSION_BUS_ADDRESS \
    HOME="$work/home" XDG_RUNTIME_DIR="$work/rt" XDG_STATE_HOME="$work/state" \
    XDG_CONFIG_HOME="$work/home/.config" XDG_DATA_HOME="$work/home/.local/share" \
    XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=GNOME GSETTINGS_BACKEND=keyfile \
    PROOF_WAYLAND=linux160-wl PROOF_VNC_URI=vnc://127.0.0.1:5957 PROOF_LOGS="$logs" PROOF_COMPOSITOR="$compositor" \
    PROOF_SOURCE_SHA="${SOURCE_SHA:-}" \
    timeout 150 dbus-run-session -- bash -c '
  pipewire > "$2/pipewire.log" 2>&1 &
  pw=$!
  sleep 0.5
  "$4" $5 --headless --wayland --no-x11 --virtual-monitor 1600x900 --wayland-display linux160-wl \
      > "$2/compositor.log" 2>&1 &
  pid=$!
  for i in $(seq 1 50); do
    gdbus introspect --session --dest org.gnome.Mutter.InputCapture \
        --object-path /org/gnome/Mutter/InputCapture >/dev/null 2>&1 && break
    sleep 0.2
  done
  if [ "$4" = gnome-shell ]; then
    for i in $(seq 1 150); do grep -q "GNOME Shell started" "$2/compositor.log" && break; sleep 0.2; done
  fi
  timeout 120 python3 -B "$0/fullscreen_capture_proof.py" "$1" "$3"
  status=$?
  kill $pid $pw 2>/dev/null
  wait $pid $pw 2>/dev/null
  exit $status
' "$here" "$src" "$logs" "$cases" "$compositor" "$extra" 2>&1 | grep -v '^dbus-daemon\[' | tee "$logs/proof.log"
status=${PIPESTATUS[0]}
kill "$xvnc" 2>/dev/null
wait "$xvnc" 2>/dev/null
rm -rf "${work:?}" 2>/dev/null
exit "$status"
