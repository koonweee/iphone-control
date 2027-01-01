#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
export DEVELOPER_DIR=${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}
home="${CONTROL_ROOT:-$PWD}"
gen="${XCODEGEN:-$home/.refs/xcodegen/bin/xcodegen}"
topic=$(sed -n 's/^APNS_TOPIC=//p' "$home/secrets/apns.env")
[[ "$topic" =~ ^[A-Za-z0-9-]+([.][A-Za-z0-9-]+)+[.]xctrunner$ ]] || { echo 'Invalid APNS_TOPIC' >&2; exit 1; }
team=$(sed -n 's/^APNS_TEAM_ID=//p' "$home/secrets/apns.env")
[[ "$team" =~ ^[A-Z0-9]{10}$ ]]
mkdir -p .refs/{profile-lab,profile-runner}
cp scripts/{Lab,OrderLab}.swift tests/phone/Display.swift .refs/profile-lab/
cp runner/Activity/*.swift .refs/profile-runner/
for spec in runner/Activity/project.yml tests/phone/project.yml; do
  out=.refs/profile-runner/base.yml
  if [[ "$spec" == tests/* ]]; then out=.refs/profile-lab/project.yml; fi
  sed "s/com[.]example[.]iphonecontrol/${topic%.xctrunner}/g" "$spec" > "$out"
done
cp tests/phone/native.yml .refs/profile-runner/project.yml
cp runner/Push.entitlements .refs/profile-runner/Lab.entitlements
ditto runner/Assets.xcassets .refs/profile-runner/Assets.xcassets
build() (
  cd ".refs/profile-$1"
  "$gen" generate
  xcodebuild -jobs 2 -project "$2.xcodeproj" -scheme "$3" -configuration Debug -destination generic/platform=iOS -derivedDataPath derived DEVELOPMENT_TEAM="$team" ATTENDED_PROFILE=YES SWIFT_ACTIVE_COMPILATION_CONDITIONS="DEBUG ATTENDED_PROFILE NATIVE_CAPTURE OUTBOUND" CURRENT_PROJECT_VERSION="$4" build >build.log 2>&1 || { grep -E 'error:|undefined symbol' build.log | head -10; exit 1; }
  codesign --verify --deep --strict "derived/Build/Products/Debug-iphoneos/$3.app"
)
build runner ControlActivity Runner 51
if [[ "${1:-}" != --runner-only ]]; then build lab PhoneLab PhoneLab 1.3.1; fi
