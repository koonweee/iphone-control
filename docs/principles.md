# Design principles

- Let Skydive navigate from live video. Keep app-specific routes and fixed coordinates in test fixtures.
- Preserve gesture order, timing and precision. Never replay uncertain input.
- Enforce approval, Stop, lock and expiry independently of model instructions. Allow 180 seconds of active execution. Each owner handoff pauses that budget for up to 30 seconds.
- Verify outcomes separately from gesture acknowledgements. Report missing evidence and unconfirmed release.
- Before adding a workaround, reproduce the failure and compare correctness, speed and complexity.
