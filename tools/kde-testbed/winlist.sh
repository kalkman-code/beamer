#!/bin/bash
S=${BEAMER_KDE_TESTBED_ROOT:?Set BEAMER_KDE_TESTBED_ROOT to the testbed folder}
export DBUS_SESSION_BUS_ADDRESS="$(cat "$S/bus-address")"
: > "$S/logs/kwin.mark"; n=$(wc -l < "$S/logs/kwin.log")
id=$(qdbus-qt6 org.kde.KWin /Scripting org.kde.kwin.Scripting.loadScript "$S/dumpwin.js" "dump$RANDOM")
qdbus-qt6 org.kde.KWin /Scripting/Script$id org.kde.kwin.Script.run >/dev/null
sleep 1
tail -n +$((n+1)) "$S/logs/kwin.log" | grep -a "WIN|" | sed 's/.*WIN|//'
qdbus-qt6 org.kde.KWin /Scripting/Script$id org.kde.kwin.Script.stop >/dev/null 2>&1
