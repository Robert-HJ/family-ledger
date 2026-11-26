#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
result_path="${1:-/tmp/HouseholdLedger-ui.xcresult}"
if [[ -e "$result_path" ]]; then
    printf 'Choose a new result bundle path. %s already exists.\n' "$result_path" >&2
    exit 1
fi

simulator_id="$(
    xcrun simctl list devices available --json |
        python3 -c '
import json
import re
import sys

candidates = []
for runtime, devices in json.load(sys.stdin)["devices"].items():
    if not runtime.startswith("com.apple.CoreSimulator.SimRuntime.iOS-"):
        continue
    version = tuple(map(int, re.findall(r"\d+", runtime)))
    if version < (16,):
        continue
    for device in devices:
        device_type = device.get("deviceTypeIdentifier", "")
        is_phone = device_type.startswith("com.apple.CoreSimulator.SimDeviceType.iPhone-")
        if device.get("isAvailable", False) and (is_phone or device["name"].startswith("iPhone ")):
            candidates.append((version, device["state"] == "Booted", device["name"], device["udid"]))
if not candidates:
    sys.exit("No available iPhone simulator with iOS 16 or later. Install an iOS runtime in Xcode.")
print(max(candidates)[-1])
'
)"

python3 -c 'import socket
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 8194))
'
work_dir="$(mktemp -d)"
LEDGER_DB="$work_dir/ledger.sqlite3" LEDGER_INSECURE_DEV=1 LEDGER_PUBLIC_ORIGIN='' \
    python3 -m uvicorn ledger.server:app --host 127.0.0.1 --port 8194 --log-level warning &
ledger_pid=$!
cleanup() {
    kill "$ledger_pid" 2>/dev/null || true
    wait "$ledger_pid" 2>/dev/null || true
    rm -rf -- "$work_dir"
}
trap cleanup EXIT
curl --noproxy '*' --retry 20 --retry-connrefused --retry-delay 1 --fail --silent --show-error \
    --output /dev/null http://127.0.0.1:8194/
kill -0 "$ledger_pid"
python3 ios/UITests/seed.py

xcodebuild -project ios/HouseholdLedger.xcodeproj -scheme HouseholdLedger \
    -configuration Debug -destination "platform=iOS Simulator,id=$simulator_id" \
    -parallel-testing-enabled NO -resultBundlePath "$result_path" CODE_SIGNING_ALLOWED=NO test
