# Development and deployment

The physical path is a development setup. You supply the Apple signing identity, device, OAuth clients, MCP host, public HTTPS ingress and Skydive access. The repository does not provision accounts or infrastructure.

## Local checks

Run these from the repository root. Use a current Rust toolchain with edition 2024 support, Clippy, rustfmt, CMake and a native compiler. The Python worker image uses Python 3.12.

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
sh scripts/auth-test.sh

python3.12 -m venv .venv
.venv/bin/python -m pip install -r delegate/requirements.txt
.venv/bin/python -m unittest discover -s delegate
PYTHONPATH=delegate .venv/bin/python -m unittest discover -s tests -p 'test_*.py'
```

The relay smoke test is opt-in with `DELEGATE_SMOKE=1` after building the debug binary. Keep `DELEGATE_LIVE_MOCK` unset for offline work. The tunnel fixtures use a release build. Run `cargo build --release --locked` then `python3 tests/tunnel-lab.py`. The additional `tests/https-ingress.py` check expects cloudflared at `.refs/tunnel/cloudflared`.

## Configure an attended deployment

1. Copy [deployment.example.json](../deployment.example.json) to `secrets/deployment.json`. Use directory mode 0700 and file mode 0600. Use simple local names for the Application Support folder, Compose project and launchd label. Set the local image tag, canonical HTTPS issuer ending in a slash and MCP resource ending in `/mcp`. Use separate staging and production identities.
2. Configure Auth0 for the resource, scope `iphone:control` and one allowed owner. Put the lowercase hex SHA-256 digest of the exact OAuth subject, without hashing a trailing newline, in `secrets/owner.sha256`. OAuth for the caller is separate from the worker's Skydive grant.
3. Create `secrets/apns.env` with the unquoted APNs variables below. Store the provider key separately as `secrets/apns.p8`. Use an explicit App ID with development push and Communication Notifications. The runner's topic also supplies the bundle prefix for the widget, notification service, test bundle and optional Phone Lab. Register the corresponding App IDs under the same team.

```dotenv
APNS_ENV=sandbox
APNS_TEAM_ID=YOUR_TEAM_ID
APNS_KEY_ID=YOUR_KEY_ID
APNS_TOPIC=com.example.iphonecontrol.xctrunner
```

Replace the example topic with your own ID ending in `.xctrunner`. The generic [.env.example](../.env.example) defaults to the mock backend and is separate from this file.

## Build and pair the phone

Use a Mac with Xcode and the iOS 27 SDK, XcodeGen, development profiles covering the device and an Apple developer team with the required capabilities. Trust the Mac over USB, enable Developer Mode and prepare developer services in Xcode. This recipe builds a signed development app, including private test components from the local Xcode installation. Do not redistribute the resulting bundle.

```sh
XCODEGEN="$(command -v xcodegen)" bash tests/phone/build.sh --runner-only
```

The app is at `.refs/profile-runner/derived/Build/Products/Debug-iphoneos/Runner.app`. Check signing before installation. A development image or profile may need renewal after a reboot or OS update.

The included USB helpers expect exactly one trusted iPhone. The existing onboarding scripts also require the phone's private Tailscale IPv4 address in `secrets/runner-ip` without a newline. Import the private app list with `python3 scripts/import-apps.py`. Run `RUNNER_APP=.refs/profile-runner/derived/Build/Products/Debug-iphoneos/Runner.app python3 scripts/install-device.py` to install and transfer the shared key and private configuration. Grant notifications on the phone. Use Start Control for token registration and `python3 scripts/sync-apns-token.py --device` to retrieve the token. End the manual session. The delegated path uses outbound WSS after approval and does not use that inbound connection for tasks.

## Relay and client

- Build the image with `docker build -f Dockerfile.outbound -t iphone-skydive:local .` or use the configured tag. The final stage contains the relay and worker. The separate fixture stage is for synthetic testing.
- With the worker dependencies installed, run `.venv/bin/python delegate/oauth_login.py /absolute/new/private/directory` to create a dedicated grant. The path must not exist yet. The optional `--verify` runs a real synthetic session and uses account quota. Mount this private directory read-write at `/credentials` for refresh and rotation. Never copy a personal ChatGPT session into an image.
- [compose.mac.yaml](../compose.mac.yaml) expects a staged application directory with the above secrets, a separate data directory with the `credentials` subdirectory, and a non-root UID and GID. [mac-docker.py](../scripts/mac-docker.py) shows the mapping from the deployment file to Compose variables. The Mac management scripts assume an existing per-user service, private tunnel binaries and credentials. They do not create a new public endpoint. For changes to a staged deployment, update the staged config and Compose file together, recreate the container and reload the launcher when idle. A restart alone does not re-read all settings.
- Forward only `/mcp`, `/control-event`, `/control-ws` and the OAuth protected-resource discovery routes via TLS. Support WebSocket upgrades. Keep port 18775 on loopback. Verify discovery and a 401 challenge for anonymous MCP calls before connecting an agent.
- Use [plugin-skydive](../plugin-skydive/) with your own URL and OAuth registration. The optional `scripts/package.py --skydive` helper needs Python jsonschema and the pinned schemas. Supply `--url` and `--issuer` matching your deployment. Without them it builds an inert template. Register the client's exact OAuth callback. Keep build output private.

Start with a harmless Calculator task. Verify the approval tap, actual input, original task screenshot, report and confirmed release independently. Test Stop before allowing personal workflows.
