# Pair an iPhone

Use a trusted relay. It holds your ChatGPT refresh grant and can see your screen during approved sessions. Pairing never starts control.

## Requirements

- [Apple Developer Program membership](https://developer.apple.com/programs/enroll/) (US$99/year), development signing and an APNs key for your team.
- An iPhone running iOS 27 with Developer Mode and working XCTest developer services.
- Skydive access through ChatGPT and a Docker host with a public HTTPS endpoint.

## Start the relay

Build the image from the repository root. The example uses [Compose](../compose.yaml) on a host with Docker and a non-root user. The Mac launch agent is optional.

1. Configure Auth0 with your HTTPS MCP resource, scope `iphone:control` and one owner. Export `AUTH0_ISSUER` (including the trailing slash), `MCP_URL` (ending in `/mcp`) and `OWNER_HASH` (SHA-256 hex of the exact OAuth subject without a newline).
2. Point an HTTPS reverse proxy at loopback port 18775. Expose only `/mcp`, `/control-event`, `/control-ws` and OAuth resource discovery. Support WebSocket upgrades, forward the loopback Host header and disable body logging and caching.
3. Prepare the signing settings below and put your APNs provider key at `secrets/apns.p8`. Restrict the directory to mode 700 and the files to 600. Keep these outside version control.

```sh
umask 077
export CONTROL_APP="$PWD" CONTROL_DATA="$PWD/.local"
export RELAY_UID="$(id -u)" RELAY_GID="$(id -g)"
export RELAY_PROJECT=iphone-skydive RELAY_IMAGE=iphone-skydive:local
mkdir -p "$CONTROL_DATA/credentials"
docker build -t "$RELAY_IMAGE" .
docker compose -f compose.yaml run --rm --entrypoint python relay delegate/oauth_login.py /credentials --device
docker compose -f compose.yaml run --rm --entrypoint python relay delegate/onboard.py init
docker compose -f compose.yaml up -d --wait
```

Complete [device sign-in](https://developers.openai.com/codex/auth/) in a browser on any trusted device. Keep the code private. You may need to enable device-code login in ChatGPT. The unofficial Skydive client uses a dedicated grant. Do not copy a personal Codex credential cache. The worker renews access on demand. Run init once per fresh phone pairing.

## Install and pair

Use a compatible development-signed iPhone Control build with its XCTest bundle and extensions intact. Enable Developer Mode and prepare developer services. A reboot can require preparing them again. The tested route uses Xcode and USB for installation. Pairing itself uses HTTPS and needs neither USB nor a VPN. Other installers are unverified.

For the supplied build, register the runner and its extensions, enable Push Notifications and Communication Notifications and set `secrets/apns.env` with your own values.

```dotenv
APNS_ENV=sandbox
APNS_TEAM_ID=YOUR_TEAM_ID
APNS_KEY_ID=YOUR_KEY_ID
APNS_TOPIC=com.example.iphonecontrol.xctrunner
```

```sh
XCODEGEN="$(command -v xcodegen)" bash tests/phone/build.sh --runner-only
RUNNER_APP=.refs/profile-runner/derived/Build/Products/Debug-iphoneos/Runner.app python3 scripts/install-device.py
```

From the relay host, in a private interactive terminal, run

```sh
docker compose -f compose.yaml exec relay python delegate/onboard.py pair
```

In iPhone Control, tap **Scan pairing code**, scan the QR, verify the host, tap **Pair** and allow notifications. The QR is single-use and expires in five minutes. The phone sends its APNs token directly to the relay. Do not share or record the QR. To replace a paired phone, stop the relay, retire its runner-device, paired, invite.json and push.json files in the credentials directory, run init again and restart before pairing. Keep skydive.json private.

## Connect your agent

Configure [the plugin](../plugin/) with the MCP URL and OAuth client. Try a Calculator task. Tap the notification or open iPhone Control, tap **Check for requests** and approve the pending request. Use Stop to end control. Skydive finds apps visually using Spotlight. No installed-app list is required.

## Offline checks

Install the test dependencies in a Python 3.12 virtual environment with `python -m pip install -r delegate/requirements.txt`. The WebRTC tests use local sockets.

```sh
cargo test --locked
sh scripts/auth-test.sh
python -m unittest discover -s delegate
PYTHONPATH=delegate python -m unittest discover -s tests -p 'test_*.py'
```
