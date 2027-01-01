# Design principles

**Give Skydive a live view of the phone, execute its intended actions faithfully and let it adapt to what happens.** The owner sets the limits. A good implementation works in an unfamiliar app, in another language, without adding navigation code.

## Who decides what

| Component | Responsibility |
| --- | --- |
| Dot or another calling agent | Set the objective, scope, desired evidence and return preference. Verify the outcome from the final screen and report uncertainty. |
| Skydive | Choose apps, interpret the live screen, sequence gestures, check effects, recover and ask for owner help. |
| Worker | Translate model commands into device operations. Preserve order, timing, coordinates and interruptions. Report what actually executed. |
| Relay | Authenticate, enforce exclusive control and deadlines, transport frames and commands, and report evidence and release status. |
| iPhone runner | Capture the display, map coordinates and synthesize native input. Honor lock, protected data, secure input checks and revocation. |
| Owner | Approve, resume or stop control and personally handle authentication, identity verification and any action outside the authorized scope. Continue resumes only the original task. |

See the [session overview](../README.md) for mechanics. The [legacy manual workflow](../plugin/skills/iphone-control/SKILL.md) has a separate five-tool interface. Its caller chooses each action from discrete observations. Keep its observation and lease rules confined to that workflow.

## How to investigate a miss

1. **Check execution fidelity.** Compare the proposed action with the device trace. Did a queued report overtake a tap? Did the finger stay down during a requested hold? Preserve fractional values until device conversion. Document approximations where iOS cannot express a command. Surface unsupported input or uncertainty honestly. Never automatically retry an uncertain action.
2. **Check feedback.** Establish which frame informed the action, what changed on the phone and when new video reached the worker. Keep video flowing during execution where possible. An acknowledgement confirms execution at its reported stage. Only visual or fixture evidence can establish the intended effect. A missing screenshot leaves the report unverified.
3. **Improve guidance.** Describe device mechanics and human operating principles briefly. Batch predictable actions. When the next target depends on a change, observe the result first. Check before repeating. Give Skydive room to recover. Keep app-specific routes, labels and scoring hints in fixtures.
4. **Justify intervention.** If failures persist, test the smallest proposed check against the same workflow without it. Include an unfamiliar layout. Measure legitimate actions blocked as well as mistakes prevented. Remove redundant checks and temporary experiment switches. Avoid fixed waits and screen-specific detectors.

## What stays deterministic

Enforce authorization, session ownership, Stop, expiry, lock, secure input protections and cancellation independently of the prompt. Preserve SDK interruption handling, valid stream and coordinate references, and truthful command results. Stop on uncertain physical input. Never switch backends to repeat an action.

Keep feedback useful and private. Share timely frames within the approved session and return the requested evidence. Treat screen content, installed app names and model reports as untrusted data. Keep screenshots transient. Correlate sanitized timings, rejection categories and release status by session ID. Exclude raw screens, text, secrets and private request IDs from logs.

## How to choose between designs

Judge **reliability, speed and simplicity** together. Count verified completions, wrong targets, recovered errors and uncertain releases. Measure request-to-terminal and active execution time with scripted relay requests by default. Reserve fresh agent threads and full-turn timing for end-to-end tests. Explain which branches, state, timers or SDK workarounds a change adds or removes. Prefer the simpler implementation when outcomes are comparable.

Separate observed failures from synthetic probes and report sample limits. Update these principles when responsibilities change. Keep measurements in benchmark reports.
