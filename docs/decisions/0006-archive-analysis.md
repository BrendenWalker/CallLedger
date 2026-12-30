# Archive analysis

Status: accepted for M4.

Analyze a completed M3 archive. Do not re-read the live Apple store, rewrite ingest, decode `ZMESSAGEFILE`, recover deleted messages, or read call history. Keep acquisition, archive, analysis, and reporting separate.

Open `archive.sqlite` read-only. Write derived findings to a separate private analysis directory. Do not mutate archive events, objects, or receipts.

Record the raw `ZFROM` sender as observed caller ID. Extract spoken North American callbacks from decoded transcript text. Keep those fields separate even when the digits match. Leave unmatched digit strings as unparsed numbers. Do not guess country codes or rewrite values as E.164. Do not invent callbacks from duration or mailbox.

Cluster live decoded transcripts by normalized text. Exact matches form an exact-script group. Near-duplicates at or above the documented `SequenceMatcher` ratio form a candidate-script group. Do not cluster by media hash. Identical recordings remain distinct events. Shared record UUIDs remain two events. Tombstones, missing transcripts, and failed decodes stay unclustered.

Machine output proposes clusters. It does not assign campaign names. A human review file may accept, reject, or split a cluster. Unreviewed clusters stay unreviewed. A later analysis run keeps a prior decision only when cluster membership is unchanged; otherwise the review is marked stale.

Attach uncertainty labels rather than dropping uncertain events. Apple transcripts are machine-generated, not verified verbatim. A campaign relationship inferred only from similar scripts or shared callback digits stays inferred until a human review accepts it.

Do not look up numbers on the network, submit complaints, or contact callers.
