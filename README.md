# iPhone Control

An experimental, self-hosted bridge that lets an agent operate an iPhone while its owner is present. Ask for a task in ChatGPT, approve it on the phone, and watch Skydive navigate across apps. The caller receives a report and, when available, an image of the final screen.

The relay runs on your infrastructure. Skydive processes live screen video remotely. **Use a test device and synthetic data first.** Approval covers a task, and the model can make mistakes in any visible app. Read the [security notes](SECURITY.md) before connecting a phone.

## How a task runs

1. An MCP client calls `iphone_request_control` with an objective. The relay sends one APNs alert. The objective stays off the notification.
2. The owner taps the notification and unlocks the phone. The development-signed app opens an authenticated outbound WebSocket to the relay.
3. The Python worker streams frames to Skydive over WebRTC. The phone runs inputs serially through XCTest and reports their outcomes. The owner can stop control or take over when asked for help.
4. The relay captures the task screen before optionally requesting a return to ChatGPT. The client retrieves the result with `iphone_wait_for_control`. It can cancel with `iphone_cancel_control`.

The Rust relay coordinates one owner and one active session. A warm worker process serves fresh model sessions. The phone initiates the connection, so the relay does not need an inbound route to the phone during delegated control.

## Try the relay without a phone

Use Rust with Cargo, Python 3 and a POSIX shell. These checks use synthetic inputs and a local OAuth challenge. They require no account, signing key or physical device.

```sh
cargo test --locked
sh scripts/auth-test.sh
```

The challenge test starts a temporary loopback server on port 18768. For the worker tests and physical build requirements, see [development and deployment](docs/setup.md).

## Repository map

| Path | Purpose |
| --- | --- |
| [src](src/) | Rust MCP server, authorization, approval, device transport and handback |
| [delegate](delegate/) | Python WebRTC worker, action adapter, OAuth and offline tests |
| [runner](runner/) | iOS host, Live Activity, notification extension and XCTest runner |
| [plugin-skydive](plugin-skydive/) | Objective-based MCP plugin and calling instructions |
| [plugin](plugin/) | Separate legacy manual interface for clients that choose individual actions |
| [tests](tests/) | Synthetic fixtures, transport and worker regressions, device build recipe |

Install only the interface you intend to use. The legacy workflow has a different authorization and control model. See [design principles](docs/principles.md).

## Status and license

This is developer source. It uses private XCTest behavior, development signing and an unofficial Skydive client. iOS, Xcode, service availability and account permissions can all affect compatibility. No signed build, hosted relay, login, Apple frameworks or account access is distributed here.

Original project code is available under [0BSD](LICENSE). Dependencies, SDKs, platform tools and services retain their own terms. This is an independent project.
