# Roadmap

| Milestone | Acceptance gate |
|---|---|
| M0 research | Authorized read-only schema and asset inventory documented |
| M1 single export (met on one device) | One known message mapped to audio and decoded transcript; timestamp compared to UI; original bytes hashed and verified; no source changes |
| M2 bulk export | Supported message types exported with explicit missing-asset and decode statuses; synthetic regression tests |
| M3 incremental archive | Stable record identity, distinct events with identical audio, provenance, idempotence and interrupted-run recovery |
| M4 analysis | Callback extraction, repeated scripts, manual campaign review and uncertainty labels |
| M5 reporting | Redacted CSV/JSON and human-readable campaign packages; manual submission only |

M1's single-record gate and one-device review are complete. M2 has not started. When it starts, export live referenced rows, report tombstones and missing assets, decode `ZTRANSCRIPT` when present, and treat each shared record UUID as one file set for two rows. Release numbers and packaging channels are deferred.
