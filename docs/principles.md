# Design principles

- Let Skydive navigate from live video. Keep app-specific routes and fixed coordinates in test fixtures.
- Preserve gesture order, timing and precision. Never replay uncertain input.
- Enforce approval, Stop, lock, expiry and secure typing independently of model instructions.
- Verify outcomes separately from gesture acknowledgements. Report missing evidence and unconfirmed release.
- Before adding a workaround, reproduce the failure and compare correctness, speed and complexity.
