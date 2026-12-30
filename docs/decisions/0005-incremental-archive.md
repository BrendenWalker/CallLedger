# Incremental archive

Status: accepted for M3.

Ingest a completed M2 bulk export into a private archive. Do not re-read the live Apple store as the primary path. Keep acquisition, archive, analysis, and reporting separate.

Identify an event by `ZRECORDUUID`, `ZMESSAGETYPE`, and raw `ZDATECREATED`. Do not identify events by media hash, export index, or `rowid`. Identical recordings remain distinct events. A shared record UUID remains two events over one object set. Reject a row when that triple is missing or not unique inside one ingest.

Store original bytes once, named by SHA-256. The first write wins. A later hash change for the same identity and role is a conflict: keep the original object and record the observation. Keep derived transcripts separate from original blobs.

Persist raw timestamps. Convert `ZDATECREATED` to UTC with the compared Core Data epoch. Leave `ZDATEMODIFIED` and `ZDATEDELETED` raw until those columns are Phone-compared. Never infer missing values.

Recover an interrupted ingest from the staging marker. Roll back an uncommitted run. Finish receipts for a committed run. Re-ingest of the same export is a no-op for events and objects.

Do not decode `ZMESSAGEFILE`, recover deleted messages, or read call history as part of this archive.
