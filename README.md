# CallLedger

**Your calls. Your data. Your evidence.**

CallLedger is an early-stage open-source project for local voicemail archival and telecommunications abuse analysis on macOS. Its goal is to export your own synchronized voicemail, transcripts and metadata without iPhone backups or cloud processing, then help identify recurring unsolicited calling campaigns.

## Status

M1 single-record proof, one-device review, M2 bulk export, and M3 archive ingest are in place on one authorized Mac. Live rows are located by `ZRECORDUUID`, copied read-only, and decoded from both observed transcript archive shapes. On that device, live mailbox 2 matched Phone Deleted. After Phone retained only unsolicited messages, bulk export copied 82 live rows and archive ingest stored 177 events. Re-ingest of the same export left those events unchanged. A later export with one additional voicemail added one event. M4 analysis ran on that archive: 83 live transcripts, spoken callbacks kept separate from observed sender, and 8 unreviewed candidate script clusters. Call history may be incomplete.

## Getting started

Read [the development guide](docs/development.md), [roadmap](docs/roadmap.md) and [research findings](docs/research/feasibility-assessment.md). AI-assisted contributors should start with [AGENTS.md](AGENTS.md).

The optional read-only diagnostics in `scripts/` require authorized access to protected macOS data. Review [privacy and security](docs/privacy-and-security.md) first. An authorized agent session may inspect the private export. No runtime data belongs in this repository.

## Principles

Local-only operation, no telemetry, no accounts, no root privileges, no changes to Apple source records. Evidence integrity is not a guarantee of legal admissibility. Not affiliated with Apple.

Licensed under Apache-2.0. See [LICENSE](LICENSE).
