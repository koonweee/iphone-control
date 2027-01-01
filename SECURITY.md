# Security and privacy

This is a single-owner development tool with broad access to an unlocked device. Use only a device you own or have explicit permission to control. Keep it in sight, supervise actions and use Stop if anything is unexpected.

## What can leave the device

- The relay receives the objective, screen frames, actions and results. The model service receives live video, task context and, when available, installed app display names. Native launch identifiers stay local to the integration.
- The calling agent can receive a final screenshot, including private content visible at capture time. Returning to ChatGPT happens after that capture. An app switch alone does not invalidate input or suppress evidence.
- Secure typing checks reject recognized secure targets. They cannot guarantee that every custom field is classified, or that notifications, other apps and sensitive screens are hidden. There is no general screen redaction. Never put credentials or verification codes in an objective.
- Model instructions cannot enforce an app allowlist or guarantee a correct tap. An input already submitted may land on a changed screen. Treat an uncertain input or unconfirmed release as unresolved. Stop locally and inspect the device before trying again.

## Operating boundaries

The delegated path requires authenticated access and a signed, single-use approval. The approval window is 120 seconds, followed by up to 15 seconds for startup. Active execution is bounded to 75 seconds and 100 submissions. Owner assistance suspends automated input and capture for up to 30 seconds per request. Continue resumes only the original objective. Handle authentication and identity checks yourself.

Keep the relay private except for authenticated MCP, discovery and the signed phone transport. Never forward a local mock or expose debug ports. Restrict access to one OAuth subject. Protect the runner key, APNs credentials, app inventory, connector credentials and rotating OAuth grant. Keep secrets in owner-only directories outside source control. Exclude them from container builds and support bundles.

## Reporting an issue

Use a private security advisory if available, or contact the maintainer privately before disclosing a vulnerability. Share a minimal synthetic reproducer and component versions. Do not attach real screenshots, raw logs, account identifiers, tokens, signing material or device profiles.
