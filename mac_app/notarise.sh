#!/bin/bash
{ set +x; } 2>/dev/null
set -euo pipefail

case "$#:${1:-}" in
    1:history|2:submit) ;;
    *) echo 'Usage: notarise.sh history | submit <archive>' >&2; exit 2 ;;
esac

metadata="$HOME/.appstoreconnect"
key_id="${BEAMER_NOTARY_KEY_ID:-}"
issuer="${BEAMER_NOTARY_ISSUER_ID:-}"
if [ -z "$key_id" ]; then
    { key_id="$(<"$metadata/key_id")"; } 2>/dev/null || key_id=
fi
if [ -z "$issuer" ]; then
    { issuer="$(<"$metadata/issuer_id")"; } 2>/dev/null || issuer=
fi
if ! [[ "$key_id" =~ ^[A-Z0-9]{10}$ && "$issuer" =~ ^[[:xdigit:]]{8}(-[[:xdigit:]]{4}){3}-[[:xdigit:]]{12}$ ]]; then
    echo 'Set the notarisation Key ID and issuer in BEAMER_NOTARY_KEY_ID and BEAMER_NOTARY_ISSUER_ID or the App Store Connect metadata files.' >&2
    exit 1
fi

umask 077
key_file="$metadata/private_keys/AuthKey_$key_id.p8"
if [ ! -f "$key_file" ] || [ ! -r "$key_file" ]; then
    echo "The notarisation key file is missing or unreadable: $key_file" >&2
    exit 1
fi

auth=(--key "$key_file" --key-id "$key_id" --issuer "$issuer")
# Child diagnostics can contain credential data. Release logs get fixed messages only.
if [ "$1" = history ]; then
    if count="$(xcrun notarytool history "${auth[@]}" 2>/dev/null |
        python3 -c 'import re, sys
print(sum(1 for line in sys.stdin if re.match(r"^\s*id\s*:", line)))')"; then
        echo "Notarisation preflight passed ($count submissions)."
    else
        echo 'Notarisation preflight failed.' >&2
        exit 1
    fi
elif xcrun notarytool submit "$2" "${auth[@]}" --wait --output-format json 2>/dev/null |
    python3 -c 'import json, sys
try:
    accepted = json.load(sys.stdin).get("status") == "Accepted"
except (ValueError, AttributeError):
    accepted = False
sys.exit(0 if accepted else 1)' 2>/dev/null; then
    echo 'Notary service accepted the submission.'
else
    echo 'Notary service did not confirm an accepted submission.' >&2
    exit 1
fi
