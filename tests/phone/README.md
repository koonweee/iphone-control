# Phone Lab

Run `bash tests/phone/build.sh` with the [signing setup](../../docs/setup.md). The optional fixture builds at `.refs/profile-lab/derived/Build/Products/Debug-iphoneos/PhoneLab.app`. It contains a counter, a text field with a live echo, a long list and synthetic orders.

For execution benchmarks, send the same objective through authenticated MCP request and wait calls in a fresh Skydive session per trial. Alternate matched builds, reset starting state and score the fixture independently. Include recovery, failures, request-to-terminal and active time, acknowledged and rejected input, final image and confirmed release.

For full agent tests only, use a fresh high-reasoning Codex thread per trial. Check that the agent actually received the final image and report and answered correctly. Archive only the test threads after scoring. Keep raw results private.

## Attended USB benchmarks

For synthetic trials with explicit owner permission, run `bash tests/phone/usb-build.sh`. This builds a disposable host from a temporary source copy under `.refs/`. Install the path printed on the last line with `RUNNER_APP="$path" python3 scripts/install-device.py`. Keep the paired iPhone unlocked and attended.

Generate a fresh tag per trial with `tag=$(openssl rand -hex 12)`. Request control once with the public agent label `Lab $tag`. Only after that request returns `awaiting_owner`, run `bash tests/phone/usb-approve.sh "$tag"` once and wait for the original request. The banner can be ignored. Never use an MCP request ID or credential as the tag. The tag correlates the launch with the signed pending notification. A tag alone cannot start control. The launch terminates an existing host, so wait for release before each trial.

Stop on uncertain input. Restore the standard signed app with `python3 scripts/install-device.py` after testing. Standard builds ignore the test environment variable and still require approval.
