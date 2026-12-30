# macOS message store

Observed service: facetimemessagestored. Root: `~/Library/Group Containers/group.com.apple.FaceTime/com.apple.facetimemessagestored/Data Store/`. Primary SQLite database `FaceTimeMessageStore-local.sqlitedb`, companion `FaceTimeMessageStore-local-properties.sqlitedb`, WAL/SHM files, `Assets/`, `assetFile.cache`, support directories and temporary store. A live asset is `Assets/<first two hex digits of ZRECORDUUID>/<ZRECORDUUID>.<suffix>`. `ZMESSAGEFILE` is a separate 64-byte reference and is not the filename. On this device, bytes 12–27 of that record were a raw UUID and bytes 28–63 were the same UUID as uppercase hyphenated text. That UUID matched no asset basename, record UUID, call UUID, conversation id, reminder UUID, sidecar plist, or `assetFile.cache` entry. SQLite reads use `mode=ro` and `PRAGMA query_only=ON`. `immutable=1` can skip the WAL.

Relevant observed columns in ZSTOREDMESSAGE:

- INTEGER: Z_PK, Z_ENT, Z_OPT, ZISRTT, ZISREAD, ZISSENSITIVE, ZMAILBOXTYPE, ZMESSAGETYPE, ZTRANSCRIPTIONSTATUS
- TIMESTAMP: ZDATECREATED, ZDATEDELETED, ZDATEMODIFIED
- FLOAT: ZDURATION
- VARCHAR: ZFILETYPE, ZFROM, ZPROVIDER, ZQUALITY, ZRECIPIENT, ZSIMID, ZTHUMBNAILTYPE, ZTRANSCRIPTTYPE
- BLOB: ZCALLUUID, ZCONVERSATIONID, ZRECORDUUID, ZREMINDERUUID, ZMESSAGEFILE, ZMESSAGETHUMBNAIL, ZSUMMARYDATA, ZTRANSCRIPT, ZTRANSCRIPTDATA

ZLOCALMESSAGEPROPERTIES includes Z_PK, Z_ENT, Z_OPT, ZVOICEMAILID and ZRECORDUUID; zero rows in primary store at observation. Other tables include Core Data metadata, transactions and CloudKit mirroring metadata. Do not extract unrelated cloud metadata. Observed schema only, not an Apple API contract.

`ZTRANSCRIPT` is an NSKeyedArchiver binary plist. Compared mailbox 2 / message 0 MOV messages used an `NSArray` of `TUCaption` objects. On the same device, mailbox 2 / message 1 AMR transcripts used root class `VMVoicemailTranscript` with `transcriptionString`, `segments`, `confidence`, and `confidenceRating`. `ZTRANSCRIPTDATA` was present exactly when `ZTRANSCRIPT` was present. It was not a plist or a gzip/zlib/bz2/lzma stream, and it contained no same-row UUID or asset UUID. `assetFile.cache` contained asset UUID strings and did not contain the UUID stored in `ZMESSAGEFILE`.

On this device, live `ZMAILBOXTYPE` 1 matched Phone Spam and live `ZMAILBOXTYPE` 2 matched Phone Deleted. `ZDATEDELETED` marked tombstones that Phone did not list. Message type 0 rows used MOV filetypes. Message type 1 rows used AMR filetypes. Seven record UUIDs named both a message 0 row and a message 1 row for the same call UUID.
