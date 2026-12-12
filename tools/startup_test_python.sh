#!/bin/sh
set -eu
: "${BEAMER_TEST_BUNDLE:?Set to a retained, verified Beamer.app}"
resources="$BEAMER_TEST_BUNDLE/Contents/Resources"
stdlib=/opt/homebrew/opt/python@3.12/Frameworks/Python.framework/Versions/3.12/lib/python3.12
export PYTHONHOME="$resources"
export PYTHONPATH="${PYTHONPATH:+$PYTHONPATH:}$resources/lib/python312.zip:$resources/lib/python3.12:$resources/lib/python3.12/lib-dynload:$resources:$stdlib:$stdlib/lib-dynload"
exec "$BEAMER_TEST_BUNDLE/Contents/MacOS/python" "$@"
