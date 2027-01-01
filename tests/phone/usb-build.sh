#!/bin/bash
# Test-only host. The signed request must match this specific developer launch.
set -euo pipefail
cd "$(dirname "$0")/../.."
export CONTROL_ROOT="$PWD"
mkdir -p "$PWD/.refs"
work=$(mktemp -d "$PWD/.refs/usb.XXXXXX")
cp -R runner scripts tests "$work/"
cd "$work"
python3 - <<'PY'
from pathlib import Path
p=Path('runner/Activity/Host.swift')
s=p.read_text()
marker='.onAppear { session.foreground() }'
assert s.count(marker)==1
p.write_text(s.replace(marker,marker+'''
      .task {
        guard let token = ProcessInfo.processInfo.environment["PHONE_LAB_TRIAL"],
          token.count == 24, token.allSatisfy({ $0.isHexDigit }),
          let relay = Pairing.current, let info = try? await relay.sync(token: ""),
          info["agent"] as? String == "Lab " + token,
          session.handoff == nil, !session.running, UIApplication.shared.isProtectedDataAvailable
        else { return }
        session.accept(info, received: ProcessInfo.processInfo.systemUptime)
      }'''))
PY
bash tests/phone/build.sh --runner-only
echo "$work/.refs/profile-runner/derived/Build/Products/Debug-iphoneos/Runner.app"
