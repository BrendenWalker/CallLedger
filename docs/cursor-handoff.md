# Cursor handoff

CallLedger is a public Apache-2.0 project. The initial repository contains research, plans and diagnostics, not an exporter. Read AGENTS.md and the research documents first. Do not restart iPhone backup research: macOS native acquisition is the chosen route.

## Current state: M1 single-record proof

Human-run tools, standard library only:

- `scripts/structural_probe.sh` writes aggregate counts outside the repository.
- `scripts/single_export.sh` selects one live row by Phone local time (`YYYY-MM-DD HH:MM`), copies original bytes to a new private directory, and writes `transcript.txt` when the archive decodes.
- `scripts/decode_transcript.sh` decodes one exported transcript archive. Decoded text stays on the human's machine.

Observed on one device, December 2026:

- Local files are named by `ZRECORDUUID` in RFC byte order: `Assets/<first-two-hex>/<ZRECORDUUID>.<suffix>`. The two-character directory is the first two hex digits.
- `ZMESSAGEFILE` is a fixed 64-byte record. Bytes 12–27 are a raw UUID and bytes 28–63 are the same UUID as uppercase hyphenated text. That UUID matched no asset basename, record UUID, call UUID, conversation id, reminder UUID, sidecar plist, or `assetFile.cache` entry.
- Every referenced row in the later snapshot had a record UUID that named an asset. Deletion-dated rows did not. Seven record UUIDs were shared by a mailbox 2 / message 0 row and a mailbox 2 / message 1 row, with different `ZMESSAGEFILE` values.
- `ZTRANSCRIPT` is an `NSKeyedArchiver` binary plist. The compared messages were an `NSArray` of `TUCaption` objects, each with `text`, `confidence`, `length`, `location`, and `utteranceDuration`. Joined caption text matched Phone.
- `ZTRANSCRIPTDATA` remained a non-plist blob.
- One selected Phone time matched `ZDATECREATED` as a Core Data epoch minute and did not match a Unix epoch minute. Two selected mailbox 2 / message 0 MOV messages matched Phone audio. SQLite reads use `mode=ro` and `PRAGMA query_only=ON`. `immutable=1` can skip the WAL.

## Next task: review before bulk export

Do not start M2 until the user asks. Remaining before a bulk exporter:

1. Confirm whether playable Deleted messages in Phone correspond to deletion-dated rows. Those rows still lack references and asset files. Do not attempt undelete.
2. Keep `ZMESSAGEFILE` unidentified. Do not invent a decoder for it.
3. Classify `ZTRANSCRIPTDATA` with sanitized structure only.
4. Treat the seven shared record UUIDs as one file set for two rows, and report that explicitly.
5. Keep human-run diagnostics outside the IDE. Agent-visible output stays aggregate or pass/fail.

No dependencies beyond the standard library unless justified. No automatic commits, pushes, permission changes, or external lookups involving personal data. Later phases are in roadmap.md.
