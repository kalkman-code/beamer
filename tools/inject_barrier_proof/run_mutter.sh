#!/bin/bash
# Nested headless mutter inside its own session bus; nothing reaches any real display.
set -u
here="$(cd "$(dirname "$0")" && pwd)"
export XDG_RUNTIME_DIR="$(mktemp -d /tmp/proof-rt.XXXXXX)"
chmod 700 "$XDG_RUNTIME_DIR"
dbus-run-session -- bash -c '
  mutter --headless --wayland --no-x11 --virtual-monitor 1600x900 --wayland-display proof-wl \
      > "'"$here"'/mutter.log" 2>&1 &
  pid=$!
  for i in $(seq 1 50); do
    gdbus introspect --session --dest org.gnome.Mutter.InputCapture \
        --object-path /org/gnome/Mutter/InputCapture >/dev/null 2>&1 && break
    sleep 0.2
  done
  cd "'"$here"'" && timeout 60 python3 mutter_proof.py
  kill $pid 2>/dev/null
  wait $pid 2>/dev/null
'
rm -rf "$XDG_RUNTIME_DIR"
