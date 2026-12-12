#!/bin/bash
# Nested KWin on a virtual output inside its own session bus; nothing reaches any real display.
set -u
here="$(cd "$(dirname "$0")" && pwd)"
export XDG_RUNTIME_DIR="$(mktemp -d /tmp/proof-rt.XXXXXX)"
chmod 700 "$XDG_RUNTIME_DIR"
dbus-run-session -- bash -c '
  KWIN_WAYLAND_NO_PERMISSION_CHECKS=1 kwin_wayland --virtual --socket kwproof --width 1600 --height 900 \
      > "'"$here"'/kwin.log" 2>&1 &
  pid=$!
  for i in $(seq 1 50); do
    gdbus introspect --session --dest org.kde.KWin --object-path /org/kde/KWin/EIS/InputCapture >/dev/null 2>&1 && break
    sleep 0.2
  done
  cd "'"$here"'" && timeout 60 python3 kwin_proof.py
  kill $pid 2>/dev/null
  wait $pid 2>/dev/null
'
rm -rf "$XDG_RUNTIME_DIR"
