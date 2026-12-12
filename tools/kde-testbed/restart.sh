#!/bin/bash
S=${BEAMER_KDE_TESTBED_ROOT:?Set BEAMER_KDE_TESTBED_ROOT to the testbed folder}; cd "$S"
./stop-nested.sh; sleep 2
nohup setsid ./nested-plasma.sh >logs-launch.txt 2>&1 </dev/null &
sleep 14
