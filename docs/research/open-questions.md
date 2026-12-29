# Open questions

- What is the 64-byte media reference format and how does it resolve to Assets?
- What plist structure represents the transcript and how does ZTRANSCRIPTDATA differ?
- Which message and mailbox codes correspond to UI categories? Are deletion-dated rows tombstones?
- Why do media file counts differ from references? Are assets evicted or fetched on demand?
- Are timestamps Core Data epoch for all fields? Is UUID byte order consistent?
- What causes incomplete call history and low UUID correlation?
- What retention applies to cached and deleted messages?
- Which OS builds and schema variants can be supported safely?
- Can narrower authorized access replace Full Disk Access?
