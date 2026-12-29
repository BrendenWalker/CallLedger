# macOS message store

Observed service: facetimemessagestored. Root: `~/Library/Group Containers/group.com.apple.FaceTime/com.apple.facetimemessagestored/Data Store/`. Primary SQLite database `FaceTimeMessageStore-local.sqlitedb`, companion `FaceTimeMessageStore-local-properties.sqlitedb`, WAL/SHM files, `Assets/`, `assetFile.cache`, support directories and temporary store. Phone process opened a UUID-named MOV in a two-character Assets subdirectory. Reference mapping unverified.

Relevant observed columns in ZSTOREDMESSAGE:

- INTEGER: Z_PK, Z_ENT, Z_OPT, ZISRTT, ZISREAD, ZISSENSITIVE, ZMAILBOXTYPE, ZMESSAGETYPE, ZTRANSCRIPTIONSTATUS
- TIMESTAMP: ZDATECREATED, ZDATEDELETED, ZDATEMODIFIED
- FLOAT: ZDURATION
- VARCHAR: ZFILETYPE, ZFROM, ZPROVIDER, ZQUALITY, ZRECIPIENT, ZSIMID, ZTHUMBNAILTYPE, ZTRANSCRIPTTYPE
- BLOB: ZCALLUUID, ZCONVERSATIONID, ZRECORDUUID, ZREMINDERUUID, ZMESSAGEFILE, ZMESSAGETHUMBNAIL, ZSUMMARYDATA, ZTRANSCRIPT, ZTRANSCRIPTDATA

ZLOCALMESSAGEPROPERTIES includes Z_PK, Z_ENT, Z_OPT, ZVOICEMAILID and ZRECORDUUID; zero rows in primary store at observation. Other tables include Core Data metadata, transactions and CloudKit mirroring metadata. Do not extract unrelated cloud metadata. Observed schema only, not an Apple API contract.
