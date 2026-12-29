# Sanitized feasibility assessment

Single-device observation, December 2026. Aggregate counts are a snapshot, not a representative dataset or completeness guarantee.

- 177 ZSTOREDMESSAGE rows; 44 have deletion dates and 133 do not.
- 133 non-null 64-byte ZMESSAGEFILE BLOBs; 44 null. 118 ZTRANSCRIPT BLOBs (415–2715 bytes), all binary plists; 118 ZTRANSCRIPTDATA BLOBs (40–4358 bytes), encoding unresolved. ZSUMMARYDATA null throughout.
- All 177 record and call UUIDs are 16-byte BLOBs.
- Asset directory approximately 56 MB: 93 MOV, 33 AMR, 99 plist, 12 transcript files. File inspection identified 111 binary plists, 93 QuickTime containers and 33 AMR files. Counts do not establish one-to-one mapping.
- Classification groups with deletion dates: mailbox 2/message 0: 25; mailbox 2/message 1: 19; both lack file and transcript type. Non-deletion groups: mailbox 2/message 0/MOV/plist: 95; 2/1/AMR/transcript: 12; 2/1/AMR/no transcript type: 11; 0/0/MOV/plist: 4; 1/1/AMR/no transcript type: 4; 2/1/AMR/plist: 4; 0/1/AMR/plist: 3. Enum meanings unverified.
- The deletion-dated groups and null references suggest tombstones; direct row-level confirmation and UI mapping remain necessary. Deleted UI messages were playable, so do not equate deletion timestamp with UI mailbox state.
- Call history: 37 records, 19 incoming candidates and 18 outgoing candidates, zero ZHASMESSAGE=1. Only one of 177 message call UUIDs matched normalized call unique IDs. Junk confidence 0 and verification status 4 throughout; filtering reason null throughout; trust scores 0:27, 4:7, 8:3. Meanings unverified.
- Assuming Core Data epoch, both stores span portions of 2025–2026; timestamp conversion requires UI validation.

Conclusion: authorized database and asset access demonstrated; bulk extraction, transcript decoding, asset mapping and deleted recovery not yet demonstrated. Call history must be optional. No raw records or personal identifiers retained in this repository.
