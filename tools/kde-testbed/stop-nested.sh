#!/bin/bash
# Stops only this test bed: everything whose parent chain is the nested dbus-run-session, plus its portals.
S=${BEAMER_KDE_TESTBED_ROOT:?Set BEAMER_KDE_TESTBED_ROOT to the testbed folder}
pkill -f "$S/venv/bin/python"
pkill -f "kwin_wayland --virtual --socket kde-test"
pkill -x plasmashell
for p in xdg-desktop-portal-kde xdg-desktop-portal-gtk xdg-desktop-portal xdg-document-portal xdg-permission-store; do
  for pid in $(pgrep -f "/usr/libexec/$p\$"); do [ "$(ps -o ppid= -p $pid | tr -d " ")" = 1 ] && kill $pid; done
done
pkill -f "dbus-run-session -- bash -c  S="
sleep 1; rm -f "$XDG_RUNTIME_DIR/kde-test" "$XDG_RUNTIME_DIR/kde-test.lock"
