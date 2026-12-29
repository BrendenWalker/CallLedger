# Cursor handoff

CallLedger is a public Apache-2.0 project. The initial repository contains research, plans and diagnostics, not an exporter. Read AGENTS.md and the research documents first. Do not restart iPhone backup research: macOS native acquisition is the chosen route.

## Next task: M1 feasibility proof

1. Review observed schema and design a minimal synthetic fixture for message records, 16-byte UUIDs, 64-byte asset references and binary plist transcripts. Do not fabricate an Apple reference layout and label it real.
2. Prepare a human-run structural probe for reference encoding (lengths, format markers, candidate UUID positions and aggregate matches against asset basenames). Do not print raw BLOBs, identifiers, paths containing personal identifiers or transcript text. Determine whether the reference is an archive, fixed structure or other encoding before implementing a decoder.
3. Inspect transcript plist structure via sanitized key/type summaries only; handle keyed archives as inert data. Compare decoded output locally with one user-selected message in Phone. Validate timestamp epoch and message/mailbox codes against UI rather than guessing.
4. Design a read-only single-record export with explicit user selection, private output outside the workspace, path containment, hash verification and a manifest. Keep original bytes. Handle missing media and transcript failures explicitly. Human runs it in authorized standalone Terminal; agent sees only pass/fail and sanitized results.
5. Investigate why deleted UI messages are playable while deletion-dated rows lack references; do not assume tombstones correspond to UI Deleted Messages. Compare UI counts and locally selected records; no recovery promises. Do not scan unrelated data or attempt forensic undelete.
6. Test with synthetic fixtures, document observed mappings, unresolved questions and limitations. Stop for review before bulk export.

Deliver a minimal implementation plan and structural probe first. No dependencies beyond standard library unless justified. No automatic commits, pushes, permission changes or external lookups involving personal data. Later phases are in roadmap.md.
