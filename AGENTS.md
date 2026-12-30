# Agent instructions

Read docs/cursor-handoff.md, docs/research/feasibility-assessment.md and docs/privacy-and-security.md before changing code.

- Work only on source and synthetic fixtures. Never inspect real message stores, backups, transcripts, recordings, call records or evidence directories through an AI agent, terminal integration or hosted model.
- Ask the human to run reviewed diagnostics separately and return sanitized structural results only. Never request raw personal records.
- No network access in runtime code; no telemetry, automatic complaints or calls to suspected scammers.
- Never modify Apple databases, disable security controls, use sudo or request broad IDE permissions.
- Treat undocumented schemas and enum values as version-specific observations. Fail closed on unsupported schemas.
- Keep acquisition separate from archive, analysis and reporting. Avoid speculative dependencies and features.
- Use synthetic tests, run pytest and ruff, document decisions and report blockers. Do not commit or push without user instruction.
- The single-record proof and one-device review are done. Do not start bulk export, deleted-message recovery, or a `ZMESSAGEFILE` decoder until the user asks.
