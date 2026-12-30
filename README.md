# CallLedger

**Your calls. Your data. Your evidence.**

CallLedger is an early-stage open-source project for local voicemail archival and telecommunications abuse analysis on macOS. Its goal is to export your own synchronized voicemail, transcripts and metadata without iPhone backups or cloud processing, then help identify recurring unsolicited calling campaigns.

## Status

M1 single-record proof and one-device review are in place on one authorized Mac. A live row can be selected by Phone time, its files located by `ZRECORDUUID`, and the original audio plus decoded transcript checked against Phone. On that device, live mailbox 1 matched Spam and live mailbox 2 matched Deleted. Bulk export copies those live rows in place and reports deletion-dated tombstones without undelete. On that device, bulk export and both observed transcript archive shapes were checked locally. Call history may be incomplete.

## Getting started

Read [the development guide](docs/development.md), [roadmap](docs/roadmap.md) and [research findings](docs/research/feasibility-assessment.md). AI-assisted contributors should start with [AGENTS.md](AGENTS.md) and [the handoff](docs/cursor-handoff.md).

The optional read-only diagnostics in `scripts/` require authorized access to protected macOS data. Review [privacy and security](docs/privacy-and-security.md) first. An authorized agent session may inspect the private export. No runtime data belongs in this repository.

## Principles

Local-only operation, no telemetry, no accounts, no root privileges, no changes to Apple source records. Evidence integrity is not a guarantee of legal admissibility. Not affiliated with Apple.

Licensed under Apache-2.0. See [LICENSE](LICENSE).
