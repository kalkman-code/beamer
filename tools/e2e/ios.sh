#!/usr/bin/env bash
set -euo pipefail

: "${E2E_PHONE_ROOT:?Set E2E_PHONE_ROOT to the isolated iOS worktree}"
: "${E2E_SIMULATOR:?Set E2E_SIMULATOR to the job-owned simulator UUID}"
: "${E2E_PYTHON:?Set E2E_PYTHON to a Python with desktop dependencies}"
: "${E2E_OUTPUT:?Set E2E_OUTPUT to the job scratch directory}"
desktop_root=$(cd "$(dirname "$0")/../.." && pwd)
derived="$E2E_OUTPUT/DerivedData"
phone_head=$(git -C "$E2E_PHONE_ROOT" rev-parse HEAD)
[[ -z $(git -C "$E2E_PHONE_ROOT" status --porcelain) ]]
[[ -z $(git -C "$desktop_root" status --porcelain -- core tools/e2e) ]]
xcrun simctl list devices -j | jq -er --arg id "$E2E_SIMULATOR" \
    '.devices[][] | select(.udid == $id and (.name | test("^E2E1(-|$)"))) | .udid' >/dev/null
mkdir -p "$E2E_OUTPUT"
server_pid=
cleanup() {
    if [[ -n "$server_pid" ]]; then
        kill "$server_pid" 2>/dev/null || true
        wait "$server_pid" 2>/dev/null || true
    fi
    xcrun simctl shutdown "$E2E_SIMULATOR" 2>/dev/null || true
}
trap cleanup EXIT

if [[ ${E2E_SKIP_BUILD:-0} != 1 ]]; then
    xcodegen generate --spec "$E2E_PHONE_ROOT/project.yml"
    xcodebuild -project "$E2E_PHONE_ROOT/BeamerTrackpad.xcodeproj" -scheme BeamerTrackpad \
        -destination "platform=iOS Simulator,id=$E2E_SIMULATOR" -derivedDataPath "$derived" \
        -parallel-testing-enabled NO build-for-testing CODE_SIGNING_ALLOWED=NO
    printf '%s\n' "$phone_head" >"$derived/e2e-phone-head"
fi
[[ $(<"$derived/e2e-phone-head") == "$phone_head" ]]
printf 'E2E1 phone=%s desktop=%s simulator=%s\n' "$phone_head" "$(git -C "$desktop_root" rev-parse HEAD)" "$E2E_SIMULATOR"
runfiles=("$derived"/Build/Products/BeamerTrackpad_*.xctestrun)
if [[ ${#runfiles[@]} != 1 || ! -f ${runfiles[0]} ]]; then
    echo 'Expected exactly one E2E1 xctestrun file' >&2
    exit 1
fi
control_url=${E2E_CONTROL_URL:-http://127.0.0.1:47861}
plist="$derived/Build/Products/E2E1-$(date +%d-%m-%Y-%H%M%S).xctestrun"
cp "${runfiles[0]}" "$plist"
/usr/libexec/PlistBuddy -c "Add :BeamerTrackpadTests:EnvironmentVariables:E2E_CONTROL_URL string $control_url" "$plist"
if [[ ${E2E_EXTERNAL_SERVER:-0} != 1 ]]; then
    server_args=(--desktop-root "$desktop_root" --platform "${E2E_DESKTOP_PLATFORM:-windows}")
    if [[ -n ${E2E_LEGACY_ROOT:-} ]]; then
        : "${E2E_LEGACY_HEAD:?Pin the exact legacy source commit}"
        [[ $(git -C "$E2E_LEGACY_ROOT" rev-parse HEAD) == "$E2E_LEGACY_HEAD" ]]
        [[ -z $(git -C "$E2E_LEGACY_ROOT" status --porcelain) ]]
        server_args+=(--legacy --desktop-root "$E2E_LEGACY_ROOT")
    fi
    "$E2E_PYTHON" "$desktop_root/tools/e2e/desktop.py" "${server_args[@]}" >"$E2E_OUTPUT/desktop.log" 2>&1 &
    server_pid=$!
    for _ in {1..50}; do
        kill -0 "$server_pid"
        state=$(curl -fsS "$control_url/state" 2>/dev/null || true)
        if [[ $state == *"\"pid\": $server_pid,"* ]]; then break; fi
        sleep 0.1
    done
    [[ $state == *"\"pid\": $server_pid,"* ]]
fi
xcodebuild test-without-building -xctestrun "$plist" \
    -destination "platform=iOS Simulator,id=$E2E_SIMULATOR" -parallel-testing-enabled NO \
    -collect-test-diagnostics never \
    -only-testing:"${E2E_TEST_FILTER:-BeamerTrackpadTests/LiveDesktopE2ETests}" \
    -resultBundlePath "$E2E_OUTPUT/results-$(date +%d-%m-%Y-%H%M%S).xcresult" \
    "$@" CODE_SIGNING_ALLOWED=NO
