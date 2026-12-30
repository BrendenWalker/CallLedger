# Cursor handoff

CallLedger is a public Apache-2.0 project. Read AGENTS.md and the research documents first. Do not restart iPhone backup research: macOS native acquisition is the chosen route.

## Current state: M2 bulk export verified on one device

Human-run tools, standard library only:

- `scripts/structural_probe.sh` writes aggregate counts outside the repository.
- `scripts/single_export.sh` selects one live row by Phone local time (`YYYY-MM-DD HH:MM`), copies original bytes to a new private directory, and writes `transcript.txt` when the archive decodes.
- `scripts/bulk_export.sh` copies every live referenced row to a new private directory, inventories deletion-dated tombstones as missing-asset rows, and writes a sanitized aggregate result. Phone Deleted items are live mailbox rows and are copied in place. Nothing is moved or undeleted.
- `scripts/decode_transcript.sh` decodes one exported transcript archive. Decoded text stays on the human's machine.
- `scripts/list_match.sh` writes a private local-time list for Phone matching. Keep that file out of Git.

Observed on one device, December 2026:

- Local files are named by `ZRECORDUUID` in RFC byte order: `Assets/<first-two-hex>/<ZRECORDUUID>.<suffix>`. The two-character directory is the first two hex digits.
- `ZMESSAGEFILE` is a fixed 64-byte record. Bytes 12–27 are a raw UUID and bytes 28–63 are the same UUID as uppercase hyphenated text. That UUID matched no asset basename, record UUID, call UUID, conversation id, reminder UUID, sidecar plist, or `assetFile.cache` entry.
- Every referenced row had a record UUID that named an asset. Deletion-dated rows did not.
- `ZTRANSCRIPT` is an `NSKeyedArchiver` binary plist. Compared mailbox 2 / message 0 MOV messages were an `NSArray` of `TUCaption` objects, each with `text`, `confidence`, `length`, `location`, and `utteranceDuration`. Joined caption text matched Phone. On the same device, 12 mailbox 2 / message 1 AMR rows used root class `VMVoicemailTranscript` with `transcriptionString`, `segments`, `confidence`, and `confidenceRating`. After decoder support for that class, those 12 archives decoded, and a local Phone comparison confirmed the text.
- `ZTRANSCRIPTDATA` is present exactly when `ZTRANSCRIPT` is present. It is not a plist or a gzip/zlib/bz2/lzma stream, contains no same-row UUID or asset UUID, and remains an unidentified variable-length binary blob. Export can use `ZTRANSCRIPT` alone.
- One selected Phone time matched `ZDATECREATED` as a Core Data epoch minute and did not match a Unix epoch minute. Two selected mailbox 2 / message 0 MOV messages matched Phone audio. SQLite reads use `mode=ro` and `PRAGMA query_only=ON`. `immutable=1` can skip the WAL.
- On this device, live mailbox 1 matched Phone Spam, and live mailbox 2 matched Phone Deleted. `ZDATEDELETED` marks hidden tombstones: duration remains, file type and transcript type are empty, and references, transcripts, and assets are gone. Those tombstones are not shown in Phone.
- Live AMR rows with no transcript type are short or empty recordings. Eleven mailbox 2 rows of that kind matched Deleted items with no recorded or transcribed message. Four mailbox 1 rows of that kind matched Spam.
- Seven record UUIDs are each shared by one call: same call UUID and created time, mailbox 2, message 0 / MOV plus message 1 / AMR, different `ZMESSAGEFILE`, duration, and modified time. Both rows have transcripts. Three pairs still have `amr+mov+plist`. Four pairs have only `amr+plist` even though the message 0 row still says MOV.

## M2 bulk export

Verified on one device. Do not start deleted-message recovery or a `ZMESSAGEFILE` decoder.

The human-run export copied 133 live referenced rows into 126 file sets and 240 files, with matching hashes. It reported 44 tombstones and the 4 shared UUIDs whose MOV sibling is absent. After `VMVoicemailTranscript` support, the 12 AMR transcript archives decoded. A fresh bulk export with that decoder was not re-run; the recheck used the already exported archives.

Later phases are in roadmap.md. No dependencies beyond the standard library unless justified. No automatic commits, pushes, permission changes, or external lookups involving personal data.
