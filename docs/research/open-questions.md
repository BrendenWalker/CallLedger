# Open questions

- What does the 64-byte `ZMESSAGEFILE` UUID identify? It is not the asset filename. Local files resolve from `ZRECORDUUID`.
- What does `ZTRANSCRIPTDATA` contain? It appears only with `ZTRANSCRIPT`, is not a plist or common compressed stream, and holds no same-row UUID. Compared MOV messages used `TUCaption` archives. AMR `transcript` rows used `VMVoicemailTranscript.transcriptionString`, and a local Phone comparison confirmed that text.
- Why do four shared record UUIDs keep an AMR sibling and a MOV filetype on the message 0 row, but no MOV file?
- Why do the two rows that share a record UUID have different durations and modified times?
- Are all timestamp columns Core Data epoch, or only `ZDATECREATED` on the compared row? `ZDATEDELETED` and `ZDATEMODIFIED` also fell in the Core Data epoch window on this device. Record UUID byte order matched asset filenames; little-endian did not.
- What causes incomplete call history and low UUID correlation?
- What retention applies to cached messages and deletion-dated tombstones?
- Which OS builds and schema variants can be supported safely?
- Can narrower authorized access replace Full Disk Access?

Resolved on this device, December 2026: live mailbox 1 matched Phone Spam; live mailbox 2 matched Phone Deleted; deletion-dated rows were hidden tombstones, not the Deleted list. Live AMR rows with no transcript type were messages with no recorded or transcribed speech.
