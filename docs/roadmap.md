# Roadmap

| Milestone | Acceptance gate |
|---|---|
| M0 research | Authorized read-only schema and asset inventory documented |
| M1 single export (met on one device) | One known message mapped to audio and decoded transcript; timestamp compared to UI; original bytes hashed and verified; no source changes |
| M2 bulk export | Supported message types exported with explicit missing-asset and decode statuses; synthetic regression tests |
| M3 incremental archive (met on one device) | Stable record identity, distinct events with identical audio, provenance, idempotence and interrupted-run recovery |
| M4 analysis (run on one device) | Callback extraction, repeated scripts, manual campaign review and uncertainty labels |
| M5 reporting | Redacted CSV/JSON and human-readable campaign packages; manual submission only |

M1's single-record gate and one-device review are complete. M2 bulk export is complete on one device: live referenced rows, including Phone Deleted, are copied in place; tombstones and missing assets are reported; `ZTRANSCRIPT` is decoded when present, including `VMVoicemailTranscript` AMR archives; each shared record UUID is one file set for two rows. After Phone retained only unsolicited messages, a fresh export copied 82 live Deleted rows and those 82 matched the Phone list. M3 archive ingest is complete on one device: identity is record UUID, message type, and raw created time; the post-cleanup export ingested as 177 events; re-ingest left those events unchanged; a later export with one additional voicemail added one event. Interrupted-run recovery and identical-audio identity are covered by synthetic tests. M4 analysis ran on one device: the 178-event archive produced 83 live transcript findings, 225 spoken-callback hits, and 8 unreviewed candidate clusters covering 40 events. Observed sender and spoken callbacks stayed separate. One candidate cluster chained scripts below the similarity threshold, so those groups remain review proposals. Human accept/reject/split review has not been applied on this device. M5 has not started. Release numbers and packaging channels are deferred.
