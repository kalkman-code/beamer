#!/bin/bash
# Metadata and audio errors only; no settings, capture, permission requests or app control.
set -u
bundle=/Applications/Beamer.app
/usr/bin/plutil -extract CFBundleVersion raw "$bundle/Contents/Info.plist"
/usr/bin/codesign -dv "$bundle" 2>&1
/usr/bin/codesign -dr - "$bundle" 2>&1
if [[ -r "$bundle/Contents/Resources/SOURCE_SHA" ]]; then
    /bin/cat "$bundle/Contents/Resources/SOURCE_SHA"
fi
for component in "$bundle/Contents/MacOS/beamer-audio" "$bundle/Contents/Frameworks/libopus.0.dylib"; do
    /usr/bin/file "$component"
    /usr/bin/codesign -dv "$component" 2>&1
    /usr/bin/codesign --verify --strict "$component" 2>&1
done
/bin/ps -ww -axo pid=,ppid=,lstart=,comm= | /usr/bin/grep -i '[b]eamer'
log="$HOME/Library/Logs/Beamer/Beamer.log"
if [[ -r "$log" ]]; then
    /usr/bin/stat -f 'audio_log_modified=%Sm bytes=%z' -t '%d-%m-%Y %H:%M:%S %Z' "$log"
    tail -n 10000 "$log" | /usr/bin/grep -E 'Audio (sender transport|capture authorisation|stream failed|starvation)|audio_drop_trace|Native audio sender|System audio permission|Process tap creation|Aggregate device creation|Tap start' | tail -n 70
else
    echo 'Beamer audio log is not readable'
fi
database="$HOME/Library/Application Support/com.apple.TCC/TCC.db"
if [[ -r "$database" ]]; then
    /usr/bin/sqlite3 -readonly "$database" "SELECT service,client,client_type,auth_value,auth_reason,last_modified FROM access WHERE lower(client) LIKE '%beamer%' AND service IN ('kTCCServiceAudioCapture','kTCCServiceScreenCapture');"
else
    echo 'TCC database is not readable; no access change attempted'
fi
/usr/bin/log show --last 90m --style compact --predicate '(process == "amfid" OR process == "kernel" OR process == "syspolicyd") AND eventMessage CONTAINS[c] "beamer-audio"' 2>&1 | tail -n 35
