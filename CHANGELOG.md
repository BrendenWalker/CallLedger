# Changelog

## Unreleased

- Repository bootstrap and sanitized macOS storage research.
- Read-only structural diagnostics and development plan.
- Single-record export and `TUCaption` transcript decode.
- Bulk export of live referenced rows, with tombstone and missing-asset reporting.
- Decode `VMVoicemailTranscript` archives through `transcriptionString`.
- Allow an explicitly authorized agent session to inspect the private export.
- M2 bulk export verified on one device, including a fresh post-cleanup export.
- Incremental archive ingest from a completed M2 export, with synthetic identity, idempotence, and recovery tests.
- M3 archive ingest verified on one device, including same-export re-ingest and one incremental voicemail.
- No campaign analysis implementation yet.
