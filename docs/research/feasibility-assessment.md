# Sanitized feasibility assessment

Single-device observation, December 2026. Aggregate counts are a snapshot, not a representative dataset or completeness guarantee.

- 177 ZSTOREDMESSAGE rows; 44 have deletion dates and 133 do not.
- 133 non-null 64-byte ZMESSAGEFILE BLOBs; 44 null. 118 ZTRANSCRIPT BLOBs (415–2715 bytes), all binary plists; 118 ZTRANSCRIPTDATA BLOBs (40–4358 bytes), encoding unresolved. ZSUMMARYDATA null throughout.
- All 177 record and call UUIDs are 16-byte BLOBs.
- Asset directory approximately 56 MB: 93 MOV, 33 AMR, 99 plist, 12 transcript files. File inspection identified 111 binary plists, 93 QuickTime containers and 33 AMR files. Counts do not establish one-to-one mapping.
- Classification groups with deletion dates: mailbox 2/message 0: 25; mailbox 2/message 1: 19; both lack file and transcript type. Non-deletion groups: mailbox 2/message 0/MOV/plist: 95; 2/1/AMR/transcript: 12; 2/1/AMR/no transcript type: 11; 0/0/MOV/plist: 4; 1/1/AMR/no transcript type: 4; 2/1/AMR/plist: 4; 0/1/AMR/plist: 3. Enum meanings were unverified at this census.
- The deletion-dated groups and null references suggested tombstones. Deleted UI messages were playable, so deletion timestamp was not equated with UI mailbox state. Later review on this device mapped live mailboxes and tombstones; see below.
- Call history: 37 records, 19 incoming candidates and 18 outgoing candidates, zero ZHASMESSAGE=1. Only one of 177 message call UUIDs matched normalized call unique IDs. Junk confidence 0 and verification status 4 throughout; filtering reason null throughout; trust scores 0:27, 4:7, 8:3. Meanings unverified.
- One later Phone comparison matched `ZDATECREATED` when read as a Core Data epoch minute. The same minute did not match a Unix timestamp. A second selected message was exported by Phone time alone.

## M1 single-record result

Same device, later December 2026 snapshot. Counts moved after messages were removed in Phone, so they are not the census above.

- 177 rows remained. 133 referenced rows had a `ZRECORDUUID` that named an asset. 44 deletion-dated rows did not. 126 distinct asset UUID filenames were indexed, totaling 240 files.
- Sibling sets: `mov+plist` 92, `amr` 15, `amr+transcript` 12, `amr+plist` 4, `amr+mov+plist` 3.
- Seven record UUIDs were each shared by two referenced mailbox 2 rows, message types 0 and 1, with unequal `ZMESSAGEFILE` values. Their sibling sets were the three `amr+mov+plist` UUIDs and the four `amr+plist` UUIDs.
- Two mailbox 2 / message 0 MOV messages were copied read-only. Source and copy hashes matched. Phone playback matched both. Decoded `TUCaption` text matched Phone for both.
- `ZMESSAGEFILE` stayed unidentified. `ZTRANSCRIPTDATA` stayed non-plist. Deleted-message recovery was not tested.

## M1 review result

Same device, later December 2026 snapshot. Phone then listed 4 Spam items and 129 Deleted items, and no other voicemail category.

- 177 rows remained: 133 live referenced rows and 44 deletion-dated tombstones.
- Deletion-dated rows kept a duration: 41 longer than 3 seconds, 3 at most 3 seconds. File type and transcript type were empty. References, transcripts, `ZTRANSCRIPTDATA`, and assets were absent.
- Live rows with no transcript type were all AMR-only: 11 mailbox 2 rows, all at most 3 seconds, and 4 mailbox 1 rows. Those 15 rows had assets and references, and no transcript blobs.
- All 4 mailbox 1 rows matched the 4 Phone Spam items. Spot-checked mailbox 2 no-message rows matched Deleted items. The 129 live mailbox 2 rows match the 129 Deleted items. `ZDATEDELETED` is not the Phone Deleted mailbox.
- `ZTRANSCRIPT` and `ZTRANSCRIPTDATA` were present together on 118 rows and absent together on 59 rows. The 118 data blobs were opaque, uncompressed by gzip/zlib/bz2/lzma, medium entropy, and free of same-row or asset UUIDs. One blob was valid UTF-8. Encoding remains unidentified.
- Each of the seven shared record UUIDs joined one call UUID and one created time to a mailbox 2 message 0 / MOV row and a message 1 / AMR row. Both rows had transcripts. Durations, modified times, and `ZMESSAGEFILE` values differed. Three pairs kept `amr+mov+plist`. Four pairs kept only `amr+plist`.

## M2 fresh export after Phone retained only unsolicited messages

Same device, later December 2026 snapshot. Counts moved after messages were removed in Phone, so they are not the earlier censuses.

- 177 rows remained, all mailbox 2: 82 live referenced rows and 95 deletion-dated tombstones.
- Live rows were 75 message 0 / MOV / `plist` and 7 message 1 / AMR / `transcript`. All 82 had assets and decoded transcripts. No live row was missing an asset. No record UUID was shared.
- The export copied 82 file sets and 164 files. Source and copy hashes matched.
- Phone then listed 82 Deleted items and no other voicemail category.

## M3 archive ingest on this device

Same device, later December 2026. Counts are a snapshot, not a completeness guarantee.

- A fresh bulk export matched the post-cleanup M2 census: 177 rows, all mailbox 2; 82 live referenced rows and 95 tombstones; 82 file sets and 164 files; matching hashes; 82 transcripts decoded.
- Archive ingest of that export created 177 events: 82 live and 95 tombstones. Identity was unique for every row. 82 derived transcripts were written. Original objects were stored by SHA-256. Result JSON stayed aggregate-only.
- Re-ingest of the same export left 177 events unchanged, added 0 objects, and wrote a second receipt.
- After one additional voicemail, a new export had 178 rows: the previous 177 mailbox 2 rows plus 1 live mailbox 0 / message 0 / MOV row with a decoded transcript. Ingest into the same archive added 1 event and left 177 unchanged. Archive totals were 178 events, 83 live, 95 tombstones, and 83 derived transcripts.
- Interrupted-run recovery was checked with synthetic tests, not by killing a live ingest on this device.

## M4 archive analysis on this device

Same device, later December 2026. Counts are a snapshot, not a completeness guarantee.

- Analysis of the 178-event archive finished `ok`. Result JSON stayed aggregate-only. Archive event count remained 178.
- 83 live events had decoded transcripts and an observed sender. 95 tombstones had no sender, no transcript, and `tombstone_no_media`.
- 74 live transcripts contained one distinct spoken callback number, mentioned one to four times, totaling 225 spoken-callback hits. 9 live transcripts contained no spoken callback. One leftover 9-digit span was labeled unparsed.
- Observed sender digits did not match the spoken callback on any of the 74 live events that had a spoken callback. The two fields stayed separate.
- Repeated-script clustering proposed 8 candidate clusters covering 40 live events. 43 live decoded events stayed unclustered. Exact-cluster count was 0. All 8 clusters remained unreviewed.
- One 18-event candidate cluster chained scripts whose pairwise similarity fell below the 0.92 threshold. Candidate clusters are review proposals, not confirmed campaigns.
- Manual accept/reject/split review was not applied on this device. Call history was not used.

Conclusion: one authorized message can be resolved to audio and a decoded transcript without modifying Apple data. Live Phone Spam and Deleted items map to mailbox codes on this device. Tombstones, missing MOV siblings, and unidentified `ZMESSAGEFILE` / `ZTRANSCRIPTDATA` must be reported rather than guessed. Bulk export, incremental archive ingest, and a first archive analysis pass are complete on this device. Candidate clusters still need human review. Call history must be optional. No raw records or personal identifiers are retained in this repository.
