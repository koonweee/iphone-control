# Phone Lab

Run `bash tests/phone/build.sh` with the [signing setup](../../docs/setup.md). The optional fixture builds at `.refs/profile-lab/derived/Build/Products/Debug-iphoneos/PhoneLab.app`. It contains a counter, a text field with a live echo, a long list and synthetic orders.

For execution benchmarks, send the same objective through authenticated MCP request and wait calls in a fresh Skydive session per trial. Alternate matched builds, reset starting state and score the fixture independently. Include recovery, failures, request-to-terminal and active time, acknowledged and rejected input, final image and confirmed release.

For full agent tests only, use a fresh high-reasoning Codex thread per trial. Check that the agent actually received the final image and report and answered correctly. Archive only the test threads after scoring. Keep raw results private.
