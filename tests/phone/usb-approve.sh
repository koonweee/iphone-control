#!/bin/bash
# Launch only the test host on one paired, unlocked USB device.
set -euo pipefail
cd "$(dirname "$0")/../.."
export DEVELOPER_DIR=${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}
[[ "${1:-}" =~ ^[0-9a-f]{24}$ ]] || exit 2
phone=$(xcrun devicectl list devices -j - -q | python3 -c '
import json,sys
devices=[d for d in json.load(sys.stdin)["result"]["devices"]
         if d["hardwareProperties"]["deviceType"]=="iPhone"
         and d["connectionProperties"].get("transportType")=="wired"
         and d["connectionProperties"].get("pairingState")=="paired"]
if len(devices)!=1: sys.exit("Expected one paired USB iPhone")
print(devices[0]["identifier"])')
bid=$(sed -n 's/^APNS_TOPIC=//p' secrets/apns.env)
[[ "$bid" == *.xctrunner ]] || exit 2
xcrun devicectl device info lockState --device "$phone" | grep 'passcodeRequired: false' >/dev/null
DEVICECTL_CHILD_PHONE_LAB_TRIAL="$1" xcrun devicectl device process launch \
  --device "$phone" --terminate-existing -q "$bid"
