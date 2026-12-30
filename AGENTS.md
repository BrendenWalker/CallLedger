# Agent instructions

Read docs/research/feasibility-assessment.md, docs/privacy-and-security.md, docs/architecture.md and docs/roadmap.md before changing code.

- After the user explicitly authorizes the current session, the agent may inspect the local message store read-only and the private export, including transcripts, recordings, inventory, and match lists, as needed for the work.
- Without that authorization, work only on source and synthetic fixtures, and use sanitized structural results.
- Never put real records in Git, CI, public issues, commits, or the repository workspace.
- Never modify Apple databases, disable security controls, use sudo or bypass TCC, SIP or endpoint controls.
- Prefer the private export over the live Apple store. Do not grant Cursor Full Disk Access unless the user explicitly chooses that.
- No network access in runtime code; no telemetry, automatic complaints or calls to suspected scammers.
- Treat undocumented schemas and enum values as version-specific observations. Fail closed on unsupported schemas.
- Keep acquisition separate from archive, analysis and reporting. Avoid speculative dependencies and features.
- Use synthetic tests, run pytest and ruff, document decisions and report blockers. Do not commit or push without user instruction.
- The single-record proof, one-device review, M2 bulk export, M3 archive ingest, and a one-device M4 analysis pass are done. Candidate clusters from that pass remain unreviewed. Do not start deleted-message recovery or a `ZMESSAGEFILE` decoder until the user asks.
