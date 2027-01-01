# iPhone Control

Give any MCP-compatible agent, including a Codex thread or Dot, control of your iPhone using Skydive through your ChatGPT subscription.

**Works over Wi-Fi or cellular.** After setup, Skydive sessions need no VPN, USB connection, or nearby Mac. Your self-hosted relay just needs to stay online.

<p align="center">
  <img src="docs/assets/demo.avif" width="340" alt="Dot requests approval, Skydive checks a Phone Lab order, and Dot confirms the total."><br>
  <sub>Recorded on a real iPhone at 1× speed. The wait before approval was shortened. (MCP roundtrip latency)</sub>
</p>

Your agent sets the goal. Skydive watches the live screen and decides where to tap, scroll, and type across apps. You approve each session on your iPhone and can stop it at any time.

## Requirements

- A ChatGPT subscription with Skydive access. This project uses an unofficial client.
- An iPhone running iOS 27 with Developer Mode and XCTest developer services. We tested installation with Xcode on a Mac.
- [Apple Developer Program membership](https://developer.apple.com/programs/enroll/) (US$99/year) for signing and push notifications.
- A self-hosted Docker relay with OAuth and a public HTTPS endpoint that supports WebSockets.

## Architecture

```mermaid
flowchart TD
    agent["Agent · Codex, Dot, or another MCP client<br/>Sets the goal and verifies the result"]
    relay["Self-hosted relay<br/>Authenticates the agent and manages the session"]
    phone["iPhone app<br/>Handles approval and Stop, captures the screen,<br/>and executes gestures with XCTest"]
    skydive["Skydive<br/>Interprets the screen and chooses actions"]

    agent <-->|Task and result via MCP| relay
    relay <-->|Screen and gestures via WSS| phone
    relay <-->|Video and actions via WebRTC| skydive
```

Live video goes to Skydive. The calling agent receives a report and, when available, a final screenshot.

## Acknowledgements

Built on OpenAI’s Skydive using [Kevin Jose Thomas’s unofficial Python SDK](https://github.com/kevinjosethomas/skydive).

Also inspired by: [Freefall](https://github.com/colonelpanic8/freefall), [Skydive iOS](https://github.com/JuanQuenga/skydive-ios), [iCTRL](https://github.com/OpenMinis/iCTRL), [WebDriverAgent](https://github.com/appium/WebDriverAgent) and [Trek](https://github.com/dokyit/Trek).

[Setup guide](docs/setup.md) · [Security and privacy](SECURITY.md) · [Design principles](docs/principles.md) · [0BSD license](LICENSE)
