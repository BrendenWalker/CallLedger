#!/bin/bash
# Run only in authorized standalone Terminal. No personal record contents.
set -eu
store="$HOME/Library/Group Containers/group.com.apple.FaceTime/com.apple.facetimemessagestored/Data Store"
sw_vers
uname -m
if ! ls "$store" >/dev/null; then
    echo 'Store unavailable; stop and review authorization.' >&2
    exit 1
fi
for name in FaceTimeMessageStore-local.sqlitedb FaceTimeMessageStore-local-properties.sqlitedb; do
    echo "=== $name ==="
    sqlite3 -readonly "$store/$name" '.tables'
done
find "$store/Assets" -type f | awk -F. 'NF>1 {print tolower($NF)}' | sort | uniq -c
