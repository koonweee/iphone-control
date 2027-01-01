# Design principles

- Let Skydive navigate from live video. Keep app-specific routes and fixed coordinates in test fixtures.
- Preserve gesture order, timing and precision. Never replay uncertain input.
- Enforce approval, Stop, lock and expiry independently of model instructions. Allow 180 seconds of active execution. Each owner handoff pauses that budget for up to 30 seconds.
- Steer the same request with a complete replacement objective. Keep the existing scope, deadlines and return preference. A queued correction cannot undo input already dispatched.
- Verify outcomes separately from gesture acknowledgements. Report missing evidence and unconfirmed release.
- Before adding a workaround, reproduce the failure and compare correctness, speed and complexity.
- Let Skydive choose direct typing (24 characters per second) or clipboard preparation around 120 characters. Preparation returns to the foreground app. Skydive handles Paste and visual verification.
