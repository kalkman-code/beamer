#!/bin/bash
# Runs inside a private session bus: a virtual KWin Wayland, plasmashell and the KDE portal, none of it touching GNOME's session.
# Usage (on the Fedora laptop): nested-plasma.sh  -- stays in the foreground; Ctrl-C or kill stops the lot.
S=${BEAMER_KDE_TESTBED_ROOT:?Set BEAMER_KDE_TESTBED_ROOT to the testbed folder}
export BEAMER_KDE_TESTBED_ROOT=$S
mkdir -p "$S/logs"
export XDG_CURRENT_DESKTOP=KDE XDG_SESSION_DESKTOP=KDE XDG_SESSION_TYPE=wayland KDE_FULL_SESSION=true
export QT_QPA_PLATFORM=wayland WAYLAND_DISPLAY=kde-test QT_FORCE_STDERR_LOGGING=1 QT_LOGGING_RULES="js.debug=true;kwin_scripting.debug=true;kwin_scripting.info=true"
exec dbus-run-session -- bash -c '
S=${BEAMER_KDE_TESTBED_ROOT:?Set BEAMER_KDE_TESTBED_ROOT to the testbed folder}
dbus-update-activation-environment XDG_CURRENT_DESKTOP XDG_SESSION_TYPE KDE_FULL_SESSION WAYLAND_DISPLAY QT_QPA_PLATFORM 2>/dev/null || true
echo "$DBUS_SESSION_BUS_ADDRESS" >"$S/bus-address"
KWIN_WAYLAND_NO_PERMISSION_CHECKS=1 kwin_wayland --virtual --socket kde-test --width 1920 --height 1080 --output-count ${OUTPUTS:-1} --xwayland >"$S/logs/kwin.log" 2>&1 &
for i in $(seq 1 50); do [ -S "$XDG_RUNTIME_DIR/kde-test" ] && break; sleep 0.2; done
plasmashell >"$S/logs/plasmashell.log" 2>&1 &
wait
'
