# Open questions

- What does the 64-byte `ZMESSAGEFILE` UUID identify? It is not the asset filename. Local files resolve from `ZRECORDUUID`.
- What does `ZTRANSCRIPTDATA` contain? `ZTRANSCRIPT` is an NSKeyedArchiver of `TUCaption` values.
- Which mailbox and message codes correspond to UI categories? Two compared live MOV messages were mailbox 2 / message 0. Are deletion-dated rows the Phone Deleted mailbox?
- Why do some record UUIDs name both MOV and AMR siblings, and why do seven record UUIDs belong to two referenced rows?
- Are all timestamp columns Core Data epoch, or only `ZDATECREATED` on the compared row? Record UUID byte order matched asset filenames; little-endian did not.
- What causes incomplete call history and low UUID correlation?
- What retention applies to cached and deleted messages?
- Which OS builds and schema variants can be supported safely?
- Can narrower authorized access replace Full Disk Access?
