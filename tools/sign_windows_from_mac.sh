#!/usr/bin/env bash
set -euo pipefail

if (( $# == 0 )); then
    printf 'Usage: %s EXE [EXE ...]\n' "$0" >&2
    exit 2
fi

for exe in "$@"; do
    if [[ ! -f "$exe" || -L "$exe" || ! -w "$exe" ]]; then
        printf 'Expected a writable regular EXE, not a symlink: %s\n' "$exe" >&2
        exit 2
    fi
done

brew_prefix=$(brew --prefix)
provider="$brew_prefix/opt/libp11/lib/ossl-modules/pkcs11prov.dylib"
module='/Applications/SimplySign Desktop.app/Contents/Resources/SimplySignPKCS-MS-1.1.24.dylib'
chain="$(cd "$(dirname "$0")" && pwd)/certum-codesign-chain.pem"
signer='EA6F2A81A84E49D31FF7965A50D7DE771601DA0A'
cert='pkcs11:token=Code%20Signing;object=72FD765B66E1F892A1DD3C9CBAD26866;type=cert'
key='pkcs11:token=Code%20Signing;id=%54%C2%10%8C%B3%A6%67%53%62%2E%6B%79%59%AE%22%B2%03%7A%04%A4;type=private'

command -v osslsigncode >/dev/null
[[ -f "$provider" && -f "$module" && -f "$chain" ]] || {
    printf 'Install osslsigncode, libp11 and SimplySign Desktop; retain the bundled CA chain.\n' >&2
    exit 1
}

work=''
trap 'if [[ -n "$work" ]]; then rm -rf "${work:?}"; fi' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

for exe in "$@"; do
    exe="$(cd "$(dirname "$exe")" && pwd)/$(basename "$exe")"
    work=$(mktemp -d "$(dirname "$exe")/.beamer-sign.XXXXXX")
    # No PIN is supplied: SimplySign Desktop must already hold an authenticated session.
    osslsigncode sign -provider "$provider" -pkcs11module "$module" \
        -pkcs11cert "$cert" -key "$key" -ac "$chain" \
        -h sha256 -ts http://time.certum.pl \
        -in "$exe" -out "$work/signed.exe" </dev/null
    osslsigncode verify -require-leaf-hash "sha1:$signer" -in "$work/signed.exe"
    chmod "$(stat -f '%Lp' "$exe")" "$work/signed.exe"
    # Keep the original until signing, timestamping and trust verification all succeed.
    mv -f "$work/signed.exe" "$exe"
    rmdir "$work"
    work=''
    printf 'Signed and verified: %s\n' "$exe"
done
