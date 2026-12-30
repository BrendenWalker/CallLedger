#!/bin/bash
# Aggregate-only diagnostics. An authorized agent session may run this.
set -eu
store="$HOME/Library/Group Containers/group.com.apple.FaceTime/com.apple.facetimemessagestored/Data Store"
db="$store/FaceTimeMessageStore-local.sqlitedb"
call="$HOME/Library/Application Support/CallHistoryDB/CallHistory.storedata"
sqlite3 -readonly -header -column "$db" <<'SQL'
PRAGMA query_only=ON;
SELECT count(*) AS messages, sum(ZDATEDELETED IS NOT NULL) AS deletion_dates,
 sum(length(ZMESSAGEFILE)>0) AS media_refs, sum(length(ZTRANSCRIPT)>0) AS transcripts
 FROM ZSTOREDMESSAGE;
SELECT ZMAILBOXTYPE, ZMESSAGETYPE, ZDATEDELETED IS NOT NULL AS deletion_date,
 count(*) AS records, count(ZMESSAGEFILE) AS media_refs, count(ZTRANSCRIPT) AS transcripts
 FROM ZSTOREDMESSAGE GROUP BY 1,2,3;
SELECT typeof(ZMESSAGEFILE) AS storage, length(ZMESSAGEFILE) AS bytes, count(*) AS records
 FROM ZSTOREDMESSAGE GROUP BY 1,2;
SELECT count(*) AS binary_plist_transcripts FROM ZSTOREDMESSAGE
 WHERE hex(substr(ZTRANSCRIPT,1,8))='62706C6973743030';
SQL
sqlite3 -readonly -header -column "$call" <<'SQL'
PRAGMA query_only=ON;
SELECT count(*) AS calls, sum(ZHASMESSAGE=1) AS with_message FROM ZCALLRECORD;
SELECT ZJUNKCONFIDENCE, ZVERIFICATIONSTATUS, count(*) AS records FROM ZCALLRECORD GROUP BY 1,2;
SQL
