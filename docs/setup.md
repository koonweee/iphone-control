# Setup checklist

This is a development build. You supply signing, hosting, OAuth and Skydive access.

## iPhone

1. Connect one trusted iPhone by USB. Enable Developer Mode and prepare it in Xcode. Install XcodeGen.
2. Register the runner and its extensions. Enable Push Notifications and Communication Notifications. Put the provider key in `secrets/apns.p8` and these settings in `secrets/apns.env`. Replace the example values.

```dotenv
APNS_ENV=sandbox
APNS_TEAM_ID=YOUR_TEAM_ID
APNS_KEY_ID=YOUR_KEY_ID
APNS_TOPIC=com.example.iphonecontrol.xctrunner
```

The pairing helpers need the phone’s Tailscale IPv4 address in `secrets/runner-ip` without a trailing newline. Delegated sessions use outbound WSS.

```sh
XCODEGEN="$(command -v xcodegen)" bash tests/phone/build.sh --runner-only
python3 scripts/import-apps.py
RUNNER_APP=.refs/profile-runner/derived/Build/Products/Debug-iphoneos/Runner.app python3 scripts/install-device.py
```

Allow notifications, tap **Start Control**, run `python3 scripts/sync-apns-token.py --device`, then stop control.

## Relay and agent

- Copy [deployment.example.json](../deployment.example.json) to `secrets/deployment.json`. Keep directories owner-only. Configure Auth0 for the HTTPS MCP resource, scope `iphone:control` and one owner. Save the SHA-256 hex digest of the exact OAuth subject in `secrets/owner.sha256`.
- Install [worker dependencies](../delegate/requirements.txt) in a Python 3.12 environment. Run `python delegate/oauth_login.py /new/private/directory` and mount that directory read-write at `/credentials`.
- Build with `docker build -f Dockerfile.outbound -t iphone-skydive:local .`. Adapt [Compose](../compose.mac.yaml) and [its environment mapping](../scripts/mac-docker.py) to your host. Keep port 18775 on loopback.
- Publish only `/mcp`, `/control-event`, `/control-ws` and OAuth discovery over TLS. Enable WebSocket upgrades. Configure [the plugin](../plugin-skydive/) with your MCP URL and OAuth client.

Test approval, Stop and release with Calculator first.

## Offline checks

```sh
cargo test --locked
sh scripts/auth-test.sh
python -m unittest discover -s delegate
PYTHONPATH=delegate python -m unittest discover -s tests -p 'test_*.py'
```
