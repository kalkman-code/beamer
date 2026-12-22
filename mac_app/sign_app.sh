#!/bin/bash

set -euo pipefail

PINNED_RESULT=""
if [ "$#" -eq 3 ] && [ "$1" = --sign-like ] && [ -n "$2" ]; then
    PINNED_RESULT="$2"
    shift 2
fi
if [ "$#" -ne 1 ] || [ "$1" = --sign-like ]; then
    echo "usage: $0 [--sign-like <signing-result>] <path-to-Beamer.app>" >&2
    exit 2
fi

APP="$1"
SCRIPT_DIR="$(dirname "${BASH_SOURCE[0]}")"
REQUESTED_IDENTITY="${BEAMER_SIGN_IDENTITY:-}"
MANAGED_IDENTITY="${BEAMER_SIGN_KEYCHAIN_IDENTITY:-}"
SIGNING_KEYCHAIN="${BEAMER_SIGN_KEYCHAIN:-}"
TIMESTAMP="${BEAMER_SIGN_TIMESTAMP:---timestamp=none}"
EXISTING_ONLY="${BEAMER_SIGN_EXISTING:-1}"
AUDIO_HELPER_REQUIRED="${BEAMER_SIGN_AUDIO_HELPER_REQUIRED:-0}"
RESULT_FILE="${BEAMER_SIGN_RESULT_FILE:-}"
DEV_SIGN=0
DEV_SELF_SIGNED=0

case "$EXISTING_ONLY" in
    0|1) ;;
    *) echo 'BEAMER_SIGN_EXISTING must be 0 or 1' >&2; exit 1 ;;
esac
case "$AUDIO_HELPER_REQUIRED" in
    0|1) ;;
    *) echo 'BEAMER_SIGN_AUDIO_HELPER_REQUIRED must be 0 or 1' >&2; exit 1 ;;
esac

# Use Developer ID unless a fresh signing caller explicitly selects ad hoc or a non-Developer-ID
# identity (which must use the dev bundle id uk.co.kalkman.beamer.dev and name "Beamer Dev").
# Lookup must succeed with no stderr and a valid, nonzero identity count. Any signing failure stops the build.
if [ "$MANAGED_IDENTITY" = - ]; then
    echo 'BEAMER_SIGN_KEYCHAIN_IDENTITY must name a Developer ID Application certificate' >&2
    exit 1
elif [ -n "$MANAGED_IDENTITY" ] && ! [[ "$MANAGED_IDENTITY" = 'Developer ID Application: '?* ]]; then
    echo "signing requires a Developer ID Application certificate: $MANAGED_IDENTITY" >&2
    exit 1
elif [ "$REQUESTED_IDENTITY" = - ]; then
    [ "$EXISTING_ONLY" = 0 ] || { echo 're-signing an existing app requires Developer ID' >&2; exit 1; }
    IDENTITY=-
    SIGNING_KEYCHAIN=""
    TIMESTAMP=--timestamp=none
    DEV_SIGN=1
elif [ -n "$REQUESTED_IDENTITY" ] && ! [[ "$REQUESTED_IDENTITY" = 'Developer ID Application: '?* ]]; then
    [ "$EXISTING_ONLY" = 0 ] || { echo 're-signing an existing app requires Developer ID' >&2; exit 1; }
    IDENTITY="$REQUESTED_IDENTITY"
    TIMESTAMP=--timestamp=none
    DEV_SIGN=1
    DEV_SELF_SIGNED=1
else
    IDENTITY="${MANAGED_IDENTITY:-${REQUESTED_IDENTITY:-Developer ID Application: Toby Kalkman (YNL35YT683)}}"
    if ! [[ "$IDENTITY" = 'Developer ID Application: '?* ]]; then
        echo "signing requires a Developer ID Application certificate: $IDENTITY" >&2
        exit 1
    fi
    if [ -n "$MANAGED_IDENTITY" ] && [ -z "$SIGNING_KEYCHAIN" ]; then
        echo 'managed identity requires BEAMER_SIGN_KEYCHAIN' >&2
        exit 1
    fi
    if [ "$EXISTING_ONLY" = 1 ] && { [ -z "$SIGNING_KEYCHAIN" ] || [ ! -r "$SIGNING_KEYCHAIN" ]; }; then
        echo 'BEAMER_SIGN_KEYCHAIN is required and must name a readable store' >&2
        exit 1
    fi
fi

if [ -n "$PINNED_RESULT" ]; then
    EXPECTED_BUNDLE_ID=uk.co.kalkman.beamer.rosetta-probe
elif [ "$DEV_SIGN" = 1 ]; then
    EXPECTED_BUNDLE_ID=uk.co.kalkman.beamer.dev
else
    EXPECTED_BUNDLE_ID=uk.co.kalkman.beamer
fi

SELECTOR=""
if [ -n "$PINNED_RESULT" ]; then
    if [ "$EXISTING_ONLY" != 0 ] || [ ! -f "$PINNED_RESULT" ] \
        || ! IFS= read -r SELECTOR < "$PINNED_RESULT" \
        || ! [[ "$SELECTOR" = - || "$SELECTOR" =~ ^[0-9A-F]{40}$ ]]; then
        echo 'unable to read the original signing result' >&2
        exit 1
    fi
    if { [ "$SELECTOR" = - ] && [ "$IDENTITY" != - ]; } || { [ "$SELECTOR" != - ] && [ "$IDENTITY" = - ]; }; then
        echo 'the original signing result does not match the requested signing mode' >&2
        exit 1
    fi
elif [ "$IDENTITY" = - ]; then
    SELECTOR=-
fi

[ -d "$APP" ] && [ "${APP##*.}" = app ] && [ -f "$APP/Contents/Info.plist" ] \
    || { echo "not a Beamer.app bundle: $APP" >&2; exit 1; }
[ -d "$APP/Contents/Frameworks/Python.framework/Versions" ] \
    && [ -d "$APP/Contents/MacOS/BeamerFinder.app" ] \
    || { echo "incomplete Beamer.app bundle: $APP" >&2; exit 1; }

framework_versions=("$APP/Contents/Frameworks/Python.framework/Versions/"[0-9]*)
for framework_version in "${framework_versions[@]}"; do
    framework_binary="$framework_version/Python"
    # A framework library is loaded, not run: py2app copies it without the executable bit.
    [ -d "$framework_version" ] && [ -f "$framework_binary" ] \
        || { echo "missing expected executable: $framework_binary" >&2; exit 1; }
done
helpers=(
    "$APP/Contents/MacOS/Beamer"
    "$APP/Contents/MacOS/python"
    "$APP/Contents/MacOS/BeamerFinder.app/Contents/MacOS/BeamerFinder"
)
if [ "$AUDIO_HELPER_REQUIRED" = 1 ]; then
    helpers+=("$APP/Contents/MacOS/beamer-audio")
fi
for helper in "${helpers[@]}"; do
    [ -f "$helper" ] && [ -x "$helper" ] \
        || { echo "missing expected executable: $helper" >&2; exit 1; }
done

if ! ARCHITECTURES="$(lipo -archs "$APP/Contents/MacOS/Beamer")" || [ -z "$ARCHITECTURES" ]; then
    echo "unable to read the Beamer launcher architectures: $APP" >&2
    exit 1
fi
if [ -n "$RESULT_FILE" ] || [ -n "$PINNED_RESULT" ]; then
    if [[ " $ARCHITECTURES " != *' arm64 '* || " $ARCHITECTURES " != *' x86_64 '* ]]; then
        echo "signing both architectures requires an arm64 and x86_64 launcher: $APP" >&2
        exit 1
    fi
fi
IFS=' ' read -r -a architectures <<< "$ARCHITECTURES"

TMPDIR="${TMPDIR:-/tmp}"
case "$TMPDIR" in /*) ;; *) TMPDIR="$PWD/$TMPDIR" ;; esac
TMPDIR="${TMPDIR%/}"
[ -n "$TMPDIR" ] || TMPDIR=/tmp
STAGING="$(mktemp -d "${TMPDIR:-/tmp}/beamer-sign.XXXXXX")"
cleanup() {
    rm -rf -- "${STAGING:?}"
}
trap cleanup EXIT

if [ -n "$SIGNING_KEYCHAIN" ] && [ -n "${BEAMER_SIGN_PREFLIGHT:-}" ]; then
    python3 -B "$BEAMER_SIGN_PREFLIGHT" keychains -- "$SIGNING_KEYCHAIN" "$HOME/Library/Keychains/login.keychain-db"
fi

if ! python3 -B "$SCRIPT_DIR/plist_check.py" equals \
    "$APP/Contents/Info.plist" CFBundleIdentifier "$EXPECTED_BUNDLE_ID"; then
    echo "unable to read the expected bundle identifier from the app plist ($EXPECTED_BUNDLE_ID): $APP" >&2
    exit 1
fi
if [ -z "$PINNED_RESULT" ] && [ "$DEV_SIGN" = 1 ]; then
    if ! python3 -B "$SCRIPT_DIR/plist_check.py" equals \
        "$APP/Contents/Info.plist" CFBundleDisplayName "Beamer Dev" \
        || ! python3 -B "$SCRIPT_DIR/plist_check.py" equals \
        "$APP/Contents/Info.plist" CFBundleName "Beamer Dev"; then
        echo "non-Developer-ID builds must carry CFBundleName and CFBundleDisplayName 'Beamer Dev': $APP" >&2
        exit 1
    fi
fi
BUNDLE_ID="$EXPECTED_BUNDLE_ID"

identity_selector() {
    local identities
    if ! identities="$(security find-identity -v -p codesigning ${SIGNING_KEYCHAIN:+"$SIGNING_KEYCHAIN"} \
        2>"$STAGING/lookup.stderr")" || [ -s "$STAGING/lookup.stderr" ]; then
        return 3
    fi
    # The certificate hash avoids both name ambiguity and private-key selection by preference.
    printf '%s\n' "$identities" | BEAMER_LOOKUP_NAME="$IDENTITY" LC_ALL=C awk '
        /^[[:space:]]*[0-9]+ valid identities found[[:space:]]*$/ {
            summaries++
            expected = $1 + 0
            next
        }
        match($0, /^[[:space:]]*[0-9]+\)[[:space:]]+[^[:space:]]+[[:space:]]+"/) && /"[[:space:]]*$/ {
            name = substr($0, RLENGTH + 1)
            sub(/"[[:space:]]*$/, "", name)
            hash = toupper($2)
            seen++
            if (length(hash) != 40 || hash !~ /^[0-9A-F]+$/) {
                invalid = 1
                next
            }
            if (name != ENVIRON["BEAMER_LOOKUP_NAME"]) next
            if (selector != "" && selector != hash) invalid = 1
            selector = hash
            next
        }
        /[^[:space:]]/ { unreadable = 1 }
        END {
            if (invalid) exit 2
            if (unreadable || summaries != 1 || seen != expected) exit 3
            if (selector == "") exit 1
            print selector
        }'
}

if [ -z "$SELECTOR" ]; then
    LOOKUP_STATUS=0
    SELECTOR="$(identity_selector)" || LOOKUP_STATUS=$?
    case "$LOOKUP_STATUS" in
        0) ;;
        1)
            echo "signing identity is unavailable in the selected keychain: $IDENTITY" >&2
            exit 1
            ;;
        2)
            echo "signing identity has an ambiguous or unreadable certificate fingerprint: $IDENTITY" >&2
            exit 1
            ;;
        *)
            echo "unable to read the signing identity lookup: $IDENTITY" >&2
            if [ -s "$STAGING/lookup.stderr" ]; then cat "$STAGING/lookup.stderr" >&2; fi
            exit 1
            ;;
    esac
fi

certificate_fingerprint() {
    local certificate="$1" digest
    [ -s "$certificate" ] && digest="$(shasum -a 1 < "$certificate")" || return 1
    digest="${digest%% *}"
    [[ "$digest" =~ ^[0-9a-f]{40}$ ]] || return 1
    printf '%s' "$digest" | tr 'a-f' 'A-F'
}

if [ "$EXISTING_ONLY" = 1 ]; then
    for architecture in "${architectures[@]}"; do
        if ! EXISTING_INFO="$(codesign -dv --verbose=4 --architecture "$architecture" "$APP" 2>&1)"; then
            if printf '%s\n' "$EXISTING_INFO" | grep -Eq '(^|: )code object is not signed at all$'; then
                continue
            fi
            echo "unable to inspect the existing signature for $APP ($architecture): $EXISTING_INFO" >&2
            exit 1
        fi
        if printf '%s\n' "$EXISTING_INFO" | grep -Fxq 'Signature=adhoc'; then
            continue
        fi
        authority="$(printf '%s\n' "$EXISTING_INFO" | awk '/^Authority=/ { print; exit }')"
        if [ "$authority" != "Authority=$IDENTITY" ]; then
            echo "refusing to replace a signature from a different identity ($architecture): $APP" >&2
            exit 1
        fi
        prefix="$STAGING/existing-$architecture-cert-"
        if ! EXISTING_INFO="$(codesign -dv --architecture "$architecture" --extract-certificates="$prefix" "$APP" 2>&1)" \
            || ! fingerprint="$(certificate_fingerprint "${prefix}0")"; then
            echo "unable to read the existing signing certificate fingerprint for $APP ($architecture)" >&2
            exit 1
        fi
        if [ "$fingerprint" != "$SELECTOR" ]; then
            echo "refusing to replace a signature with a different certificate fingerprint ($architecture): $APP" >&2
            exit 1
        fi
    done
fi

sign_app() {
    local identity="$1" entitlements="$SCRIPT_DIR/entitlements.plist" binary kind signed_binary=0
    local keychain=()
    [ -z "$SIGNING_KEYCHAIN" ] || keychain=(--keychain "$SIGNING_KEYCHAIN")
    if [ "$identity" = - ] || [ "${DEV_SELF_SIGNED:-0}" = 1 ]; then
        entitlements="$STAGING/entitlements-adhoc.plist"
        cp "$SCRIPT_DIR/entitlements.plist" "$entitlements" || return 1
        /usr/libexec/PlistBuddy -c 'Add :com.apple.security.cs.disable-library-validation bool true' "$entitlements" || return 1
        echo 'ad-hoc or dev signature: library validation is off in this build'
    fi
    # NUL fields keep the full path even when it contains colons or newlines.
    if ! find "$APP/Contents" -type f -print0 \
        | xargs -0 file -E -r -0 -0 -- > "$STAGING/file-types"; then
        echo "unable to inspect nested files for signing in $APP" >&2
        return 1
    fi
    while IFS= read -r -d '' binary && IFS= read -r -d '' kind; do
        [[ "$kind" = Mach-O* ]] && [ "$binary" != "$APP/Contents/MacOS/Beamer" ] || continue
        local entitle=()
        if [ "$binary" = "$APP/Contents/MacOS/python" ]; then
            entitle=(--entitlements "$entitlements")
        fi
        if [ "$binary" = "$APP/Contents/MacOS/beamer-audio" ]; then
            entitle=(--identifier "$BUNDLE_ID")
            if [ "$identity" = - ] || [ "${DEV_SELF_SIGNED:-0}" = 1 ]; then
                entitle+=(--entitlements "$SCRIPT_DIR/dmg/audio-adhoc.entitlements.plist")
            else
                entitle+=(--entitlements "$SCRIPT_DIR/dmg/audio.entitlements.plist")
            fi
        fi
        codesign ${keychain[@]+"${keychain[@]}"} --force --sign "$identity" --options runtime "$TIMESTAMP" \
            ${entitle[@]+"${entitle[@]}"} "$binary" || return 1
        signed_binary=1
    done < "$STAGING/file-types"
    [ "$signed_binary" = 1 ] || { echo "no nested Mach-O files to sign in $APP" >&2; return 1; }
    codesign ${keychain[@]+"${keychain[@]}"} --force --sign "$identity" --options runtime "$TIMESTAMP" \
        "$APP/Contents/Frameworks/Python.framework/Versions/"[0-9]* || return 1
    codesign ${keychain[@]+"${keychain[@]}"} --force --sign "$identity" --options runtime "$TIMESTAMP" \
        "$APP/Contents/MacOS/BeamerFinder.app" || return 1
    codesign ${keychain[@]+"${keychain[@]}"} --force --sign "$identity" --options runtime "$TIMESTAMP" \
        --entitlements "$entitlements" --identifier "$BUNDLE_ID" "$APP" || return 1
}

if ! sign_app "$SELECTOR"; then
    echo "signing failed for $APP" >&2
    exit 1
fi

embedded_chain_digest() {
    local cms="$1" leaf_certificate="$2" certificates leaf
    # Authority and --extract-certificates report the evaluated trust chain. Read CMS separately.
    certificates="$(openssl pkcs7 -inform DER -in "$cms" -print_certs | awk '
        /^-----BEGIN CERTIFICATE-----$/ { collecting = 1; certificate = ""; next }
        /^-----END CERTIFICATE-----$/ { print certificate; collecting = 0; next }
        collecting { certificate = certificate $0 }
    ')" || return 1
    leaf="$(base64 < "$leaf_certificate" | tr -d '\n')" || return 1
    [ -n "$leaf" ] && printf '%s\n' "$certificates" | grep -Fxq -- "$leaf" || return 1
    # Canonical PEM bodies represent the DER bytes. CMS certificate order is immaterial.
    printf '%s\n' "$certificates" | LC_ALL=C sort | shasum -a 256 | awk '{ print $1 }'
}

signature_result() {
    local architecture="$1" prefix="$STAGING/$1-cert-" details authority team flags identifier plist_identifier
    local cms="$STAGING/$1.cms" certificate digest index certificates
    local extract=()
    if [ "$SELECTOR" != - ]; then
        extract=("--extract-certificates=$prefix" "--dump-cms=$cms")
    fi
    if ! details="$(codesign -dvv --architecture "$architecture" ${extract[@]+"${extract[@]}"} "$APP" 2>&1)"; then
        echo "unable to read the signed identity for $APP ($architecture): $details" >&2
        return 1
    fi
    identifier="$(printf '%s\n' "$details" | sed -n 's/^Identifier=//p')"
    authority="$(printf '%s\n' "$details" | sed -n '/^Authority=/p')"
    team="$(printf '%s\n' "$details" | sed -n 's/^TeamIdentifier=//p')"
    flags="$(printf '%s\n' "$details" | sed -En 's/^CodeDirectory .* flags=(0x[0-9a-f]+\([^)]*\)) .*/\1/p')"
    if ! python3 -B "$SCRIPT_DIR/plist_check.py" equals \
        "$APP/Contents/Info.plist" CFBundleIdentifier "$EXPECTED_BUNDLE_ID"; then
        echo "signature verification found the wrong bundle identifier or missing hardened runtime for $APP ($architecture)" >&2
        return 1
    fi
    if [ "$identifier" != "$EXPECTED_BUNDLE_ID" ] || [[ "$flags" == *$'\n'* ]] \
        || ! [[ "$flags" =~ [(,]runtime[,)] ]]; then
        echo "signature verification found the wrong bundle identifier or missing hardened runtime for $APP ($architecture)" >&2
        return 1
    fi

    printf '%s\n' "$SELECTOR" "$team" "$flags"
    if [ "$SELECTOR" = - ]; then
        if ! printf '%s\n' "$details" | grep -Fxq 'Signature=adhoc' \
            || ! [[ "$flags" =~ [(,]adhoc[,)] ]] || [ "$team" != 'not set' ] || [ -n "$authority" ]; then
            echo "signature verification found the wrong identity for $APP ($architecture): expected ad hoc" >&2
            return 1
        fi
        return 0
    fi
    if [ "${authority%%$'\n'*}" != "Authority=$IDENTITY" ] || [ -z "$team" ] \
        || { [ "$DEV_SELF_SIGNED" = 0 ] && [ "$team" = 'not set' ]; } \
        || [[ "$team" == *$'\n'* || "$flags" =~ [(,]adhoc[,)] ]] \
        || printf '%s\n' "$details" | grep -Fxq 'Signature=adhoc'; then
        echo "signature verification found the wrong identity for $APP ($architecture)" >&2
        return 1
    fi
    printf '%s\n' "$authority"

    certificate="${prefix}0"
    if ! digest="$(certificate_fingerprint "$certificate")"; then
        echo "unable to read the signing certificate fingerprint for $APP ($architecture)" >&2
        return 1
    fi
    # codesign selects by SHA-1. Compare the actual leaf and ordered chain by SHA-256 as well.
    if [ "$digest" != "$SELECTOR" ]; then
        echo "signing certificate fingerprint changed for $APP ($architecture)" >&2
        return 1
    fi
    if [ ! -s "$cms" ] || ! digest="$(embedded_chain_digest "$cms" "$certificate")" \
        || ! [[ "$digest" =~ ^[0-9a-f]{64}$ ]]; then
        echo "unable to read the certificates embedded in the signature for $APP ($architecture)" >&2
        return 1
    fi
    printf 'Embedded certificates: %s\n' "$digest"
    certificates=("$prefix"*)
    if [ "${#certificates[@]}" -ne "$(printf '%s\n' "$authority" | awk 'END { print NR }')" ]; then
        echo "unable to read the complete signing certificate chain for $APP ($architecture)" >&2
        return 1
    fi
    for ((index=0; index<${#certificates[@]}; index++)); do
        certificate="$prefix$index"
        if [ ! -s "$certificate" ] || ! digest="$(shasum -a 256 < "$certificate")" \
            || ! [[ "${digest%% *}" =~ ^[0-9a-f]{64}$ ]]; then
            echo "unable to read the signing certificate chain for $APP ($architecture)" >&2
            return 1
        fi
        printf '%s\n' "${digest%% *}"
    done
}

if ! codesign --verify --deep --strict --all-architectures --verbose=2 "$APP"; then
    echo "signature verification failed for $APP" >&2
    exit 1
fi
verified_result="$PINNED_RESULT"
for architecture in "${architectures[@]}"; do
    result="$STAGING/$architecture-result"
    signature_result "$architecture" > "$result"
    if [ -z "$verified_result" ]; then
        verified_result="$result"
    elif ! cmp -s "$verified_result" "$result"; then
        echo "signing identity differs from the verified signature for $APP ($architecture)" >&2
        exit 1
    fi
done
if [ "$EXISTING_ONLY" = 1 ]; then
    echo "Signed existing Beamer.app with $IDENTITY: $APP"
fi
if [ -n "$RESULT_FILE" ]; then
    cp -- "$verified_result" "$RESULT_FILE"
fi
