# Roadmap

| Milestone | Acceptance gate |
|---|---|
| M0 research | Authorized read-only schema and asset inventory documented |
| M1 single export (met on one device) | One known message mapped to audio and decoded transcript; timestamp compared to UI; original bytes hashed and verified; no source changes |
| M2 bulk export | Supported message types exported with explicit missing-asset and decode statuses; synthetic regression tests |
| M3 incremental archive | Stable record identity, distinct events with identical audio, provenance, idempotence and interrupted-run recovery |
| M4 analysis | Callback extraction, repeated scripts, manual campaign review and uncertainty labels |
| M5 reporting | Redacted CSV/JSON and human-readable campaign packages; manual submission only |

M1's single-record gate was met on one device. Do not implement M2 until that review explicitly continues. Release numbers and packaging channels are deferred.
