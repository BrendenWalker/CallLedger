import json
import plistlib
import sqlite3
import stat
import uuid
import zlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from callledger.structural_probe import (
    ProbeReadError,
    UnsupportedReference,
    UnsupportedSchema,
    basename_hit_offsets,
    classify_magic,
    connect_readonly,
    decode_reference,
    epoch_bucket,
    inspect_plist,
    main,
    summarize,
)

LEAK = "purple-otter-transcript-should-not-appear"
MARKER = b"LEAKMARKER"


def test_decode_reference_rejects_without_echoing_bytes():
    blob = b"\x01" * 64
    with pytest.raises(UnsupportedReference) as caught:
        decode_reference(blob)
    assert blob.hex() not in str(caught.value)


def test_classify_magic_uses_headers_only():
    assert classify_magic(b"bplist00" + b"\x00" * 8) == "bplist"
    assert classify_magic(b"PK\x03\x04" + b"\x00" * 8) == "zip"
    assert classify_magic(b"\x00\x00\x00\x14ftypqt  ") == "quicktime"
    assert classify_magic(b"#!AMR\n" + b"\x00" * 8) == "amr"
    assert classify_magic(b"<?xml version='1.0'?>") == "xml"
    assert classify_magic(b"\x01" * 64) == "opaque"


def test_nil_uuid_and_short_names_do_not_match():
    names = {"00000000000000000000000000000000", "abcd"}
    assert basename_hit_offsets(b"\x00" * 64, names) == {
        "raw_be": set(),
        "raw_le": set(),
        "hex": set(),
    }


def test_raw_and_hex_basename_hits_report_offsets_only():
    planted = uuid.uuid4()
    names = {planted.hex, str(planted)}
    raw = bytearray(b"\x02" * 64)
    raw[16:32] = planted.bytes
    assert basename_hit_offsets(bytes(raw), names)["raw_be"] == {16}

    unaligned = bytearray(b"\x04" * 64)
    unaligned[4:20] = planted.bytes
    assert basename_hit_offsets(bytes(unaligned), names)["raw_be"] == {4}

    swapped = bytearray(b"\x02" * 64)
    swapped[0:16] = planted.bytes_le
    assert basename_hit_offsets(bytes(swapped), names)["raw_le"] == {0}

    text = bytearray(b"\x03" * 64)
    text[:32] = planted.hex.encode("ascii")
    assert basename_hit_offsets(bytes(text), names)["hex"] == {0}
    assert planted.hex not in str(basename_hit_offsets(bytes(text), names))


def test_keyed_archive_stays_inert_and_plain_dict_hides_text():
    archive = plistlib.dumps(
        {
            "$archiver": "NSKeyedArchiver",
            "$objects": [LEAK],
            "$top": {"root": 1},
            "$version": 100000,
        },
        fmt=plistlib.FMT_BINARY,
    )
    inert = inspect_plist(archive)
    assert inert["kind"] == "keyed_archive_inert"
    assert inert["key_types"]["$objects"] == "array"
    assert inert["key_types"]["$archiver"] == "string"
    assert inert["key_types"]["$top"] == "dict"
    assert LEAK not in str(inert)
    assert "NSKeyedArchiver" not in str(inert)

    plain = plistlib.dumps(
        {"text": LEAK, "confidence": 1, "clip": MARKER},
        fmt=plistlib.FMT_BINARY,
    )
    shape = inspect_plist(plain)
    rendered = str(shape)
    assert shape["kind"] == "plain_dict"
    assert "text" in shape["keys"]
    assert LEAK not in rendered
    assert MARKER.decode() not in rendered

    oversized = b"bplist00" + (b"x" * (1_048_576))
    assert inspect_plist(oversized)["kind"] == "oversize"
    assert inspect_plist(b"not-a-plist")["kind"] == "non_plist"


def test_epoch_buckets_cover_core_data_and_unix():
    core_data = datetime(2024, 6, 15, tzinfo=UTC).timestamp() - 978_307_200
    unix = datetime(2024, 6, 15, tzinfo=UTC).timestamp()
    assert epoch_bucket(core_data) == "core_data"
    assert epoch_bucket(unix) == "unix"
    assert epoch_bucket(None) == "null"
    assert epoch_bucket("2024-06-15") == "unreadable"


def test_summary_hides_planted_text_and_counts_structure(tmp_path: Path):
    planted = uuid.uuid4()
    assets = tmp_path / "Assets" / "ab"
    assets.mkdir(parents=True)
    (assets / f"{planted}.mov").write_bytes(b"not-audio")
    (assets / f"{LEAK}.mov").write_bytes(b"ignored-name")
    (assets / f"{planted}.txt").write_bytes(b"ignored-suffix")
    outside = tmp_path / "outside.mov"
    outside.write_bytes(b"linked")
    link = assets / f"{uuid.uuid4()}.mov"
    link.symlink_to(outside)

    media = bytearray(b"\x11" * 64)
    media[16:32] = planted.bytes
    media[40:50] = MARKER
    transcript = plistlib.dumps({"text": LEAK, "confidence": 1}, fmt=plistlib.FMT_BINARY)
    archive = plistlib.dumps(
        {"$archiver": "NSKeyedArchiver", "$objects": [LEAK], "$top": {"root": 1}},
        fmt=plistlib.FMT_BINARY,
    )
    created = datetime(2024, 6, 15, tzinfo=UTC).timestamp() - 978_307_200
    db_path = tmp_path / "store.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZFROM TEXT,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    record_uuid = uuid.uuid4().bytes
    call_uuid = uuid.uuid4().bytes
    connection.execute(
        """
        INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            2,
            0,
            created,
            None,
            created,
            bytes(media),
            transcript,
            b"raw-transcript-bytes",
            LEAK,
            record_uuid,
            call_uuid,
            None,
            None,
        ),
    )
    connection.execute(
        """
        INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            2,
            1,
            created,
            created,
            created,
            None,
            archive,
            None,
            LEAK,
            record_uuid,
            call_uuid,
            None,
            None,
        ),
    )
    connection.execute(
        """
        INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (LEAK, 0, created, None, created, None, None, None, LEAK, None, None, None, None),
    )
    connection.commit()
    connection.close()

    summary = summarize(db_path, tmp_path / "Assets")
    rendered = json.dumps(summary, sort_keys=True)
    assert LEAK not in rendered
    assert planted.hex not in rendered
    assert str(planted) not in rendered
    assert MARKER.decode() not in rendered
    assert "raw-transcript-bytes" not in rendered
    assert summary["reference_encoding"] == "unidentified"
    assert summary["records"] == 3
    assert summary["assets_indexed"] == 1
    assert summary["message_file"]["by_length"] == {"64": 1, "null": 2}
    assert summary["message_file"]["magic"] == {"opaque": 1}
    assert summary["basename_hits"]["raw_be"]["16"] == 1
    assert summary["transcript"]["kinds"]["plain_dict"] == 1
    assert summary["transcript"]["kinds"]["keyed_archive_inert"] == 1
    assert summary["transcript"]["keyed_archive_key_types"]["$objects"] == {"array": 1}
    assert summary["transcript_data"]["kinds"]["non_plist"] == 1
    assert summary["transcript_data"]["magic"] == {"opaque": 1}
    assert "NSKeyedArchiver" not in rendered
    assert record_uuid.hex() not in rendered
    assert call_uuid.hex() not in rendered
    assert summary["epoch_in_2020_2030"]["ZDATECREATED"]["core_data"] == 3
    assert summary["deletion_cross"] == [
        {
            "mailbox": 2,
            "message": 0,
            "deletion_date": False,
            "has_reference": True,
            "records": 1,
        },
        {
            "mailbox": 2,
            "message": 1,
            "deletion_date": True,
            "has_reference": False,
            "records": 1,
        },
        {
            "mailbox": "other",
            "message": 0,
            "deletion_date": False,
            "has_reference": False,
            "records": 1,
        },
    ]

    assert main(["--db", str(db_path), "--assets", str(tmp_path / "Assets")]) == 0


def test_readonly_connection_sees_wal_and_refuses_writes(tmp_path: Path):
    db_path = tmp_path / "wal.sqlite"
    writer = sqlite3.connect(db_path)
    writer.execute("CREATE TABLE ZSTOREDMESSAGE (id INTEGER)")
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("INSERT INTO ZSTOREDMESSAGE VALUES (1)")
    writer.commit()
    writer.execute("INSERT INTO ZSTOREDMESSAGE VALUES (2)")
    writer.commit()
    reader = connect_readonly(db_path)
    try:
        assert list(reader.execute("SELECT id FROM ZSTOREDMESSAGE")) == [(1,), (2,)]
        with pytest.raises(sqlite3.Error):
            reader.execute("INSERT INTO ZSTOREDMESSAGE VALUES (3)")
    finally:
        reader.close()
        writer.close()


def test_missing_column_fails_closed(tmp_path: Path):
    db_path = tmp_path / "partial.sqlite"
    assets = tmp_path / "Assets"
    assets.mkdir()
    connection = sqlite3.connect(db_path)
    connection.execute("CREATE TABLE ZSTOREDMESSAGE (ZMAILBOXTYPE INTEGER)")
    connection.commit()
    connection.close()
    with pytest.raises(UnsupportedSchema):
        summarize(db_path, assets)


def test_cli_errors_do_not_echo_paths(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    secret = tmp_path / "SECRET_PATH_MARKER"
    code = main(["--db", str(secret / "store.sqlite"), "--assets", str(secret / "Assets")])
    captured = capsys.readouterr()
    assert code == 1
    assert "SECRET_PATH_MARKER" not in captured.out + captured.err
    assert "Probe failed" in captured.err

    db_path = tmp_path / "empty.sqlite"
    sqlite3.connect(db_path).close()
    code = main(["--db", str(db_path), "--assets", str(secret / "Assets")])
    captured = capsys.readouterr()
    assert code == 1
    assert "SECRET_PATH_MARKER" not in captured.out + captured.err


def test_asset_symlink_is_not_indexed(tmp_path: Path):
    planted = uuid.uuid4()
    assets = tmp_path / "Assets"
    assets.mkdir()
    outside = tmp_path / f"{planted}.mov"
    outside.write_bytes(b"x")
    (assets / f"{planted}.mov").symlink_to(outside)
    outside.chmod(stat.S_IRUSR)
    db_path = tmp_path / "store.sqlite"
    media = bytearray(b"\x22" * 64)
    media[0:16] = planted.bytes
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    connection.execute(
        "INSERT INTO ZSTOREDMESSAGE VALUES (0, 0, NULL, NULL, NULL, ?, NULL, NULL, NULL, NULL, NULL, NULL)",
        (bytes(media),),
    )
    connection.commit()
    connection.close()
    summary = summarize(db_path, assets)
    assert summary["assets_indexed"] == 0
    assert summary["basename_hits"]["raw_be"]["0"] == 0


def test_second_pass_counts_row_uuids_and_shared_references(tmp_path: Path):
    planted = uuid.uuid4()
    record = uuid.uuid4()
    call = uuid.uuid4()
    assets = tmp_path / "Assets"
    assets.mkdir()
    (assets / f"{planted}.mov").write_bytes(b"x")

    media = bytearray(b"\x33" * 64)
    media[4:20] = planted.bytes
    media[24:40] = record.bytes
    media[44:60] = call.bytes_le
    shared = bytes(media)

    db_path = tmp_path / "store.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    connection.execute(
        "INSERT INTO ZSTOREDMESSAGE VALUES (2, 0, NULL, NULL, NULL, ?, NULL, ?, ?, ?, NULL, NULL)",
        (shared, b"<?xml not-a-real-transcript", record.bytes, call.bytes),
    )
    connection.execute(
        "INSERT INTO ZSTOREDMESSAGE VALUES (2, 0, NULL, NULL, NULL, ?, NULL, NULL, ?, ?, NULL, NULL)",
        (shared, record.bytes, call.bytes),
    )
    connection.commit()
    connection.close()

    summary = summarize(db_path, assets)
    rendered = json.dumps(summary, sort_keys=True)
    assert planted.hex not in rendered
    assert record.hex not in rendered
    assert call.hex not in rendered
    assert "not-a-real-transcript" not in rendered
    assert summary["basename_hits"]["raw_be"]["4"] == 2
    assert summary["row_uuid_hits"]["record_exact"]["24"] == 2
    assert summary["row_uuid_hits"]["call_bytes_le"]["44"] == 2
    assert summary["row_uuid_hits"]["rows_with_record_match"] == 2
    assert summary["row_uuid_hits"]["rows_with_call_match"] == 2
    assert summary["reference_shape"]["blobs_measured"] == 2
    assert summary["reference_shape"]["distinct_references"] == 1
    assert summary["reference_shape"]["rows_with_shared_reference"] == 2
    assert len(summary["reference_shape"]["distinct_values_per_offset"]) == 64
    assert summary["reference_shape"]["distinct_values_per_offset"][0] == 1
    assert summary["transcript_data"]["magic"] == {"xml": 1}


def test_reference_pattern_counts_uuid_tail_without_printing_it(tmp_path: Path):
    planted = uuid.uuid4()
    record = uuid.uuid4()
    call = uuid.uuid4()
    assets = tmp_path / "Assets"
    assets.mkdir()
    (assets / f"{planted}.mov").write_bytes(b"x")

    matched = bytearray(b"\x00" * 64)
    matched[12:28] = planted.bytes
    matched[28:] = str(planted).upper().encode("ascii")

    unmatched_id = uuid.uuid4()
    unmatched = bytearray(b"\x00" * 64)
    unmatched[12:28] = uuid.uuid4().bytes
    unmatched[28:] = str(unmatched_id).encode("ascii")
    unmatched[36] = ord("_")

    db_path = tmp_path / "store.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    connection.execute(
        "INSERT INTO ZSTOREDMESSAGE VALUES (2, 0, NULL, NULL, NULL, ?, NULL, NULL, ?, ?, ?, ?)",
        (bytes(matched), record.bytes, call.bytes, planted.bytes, uuid.uuid4().bytes),
    )
    connection.execute(
        "INSERT INTO ZSTOREDMESSAGE VALUES (2, 0, NULL, NULL, NULL, ?, NULL, NULL, ?, ?, NULL, NULL)",
        (bytes(unmatched), record.bytes, call.bytes),
    )
    connection.commit()
    connection.close()

    summary = summarize(db_path, assets)
    rendered = json.dumps(summary, sort_keys=True)
    pattern = summary["reference_pattern"]
    assert planted.hex not in rendered
    assert str(planted) not in rendered
    assert str(unmatched_id) not in rendered
    assert record.hex not in rendered
    assert pattern["measured"] == 2
    assert pattern["separators_hyphen"] == 1
    assert pattern["text_uuid_shape"] == 1
    assert pattern["text_uuid_rfc"] == 1
    assert pattern["text_upper"] == 1
    assert pattern["text_matches_asset"] == 1
    assert pattern["text_matches_record"] == 0
    assert pattern["text_matches_call"] == 0
    assert pattern["text_matches_conversation"] == 1
    assert pattern["text_matches_reminder"] == 0
    assert pattern["raw_uuid_rfc"] == 2
    assert pattern["raw_equals_tail"] == 1
    if planted.bytes != planted.bytes_le:
        assert pattern["raw_equals_tail_le"] == 0
    assert pattern["raw_matches_conversation"] == 1
    assert pattern["raw_matches_reminder"] == 0
    assert str(planted).upper() not in rendered


def test_sidecar_scan_counts_uuid_hits_without_printing_values(tmp_path: Path):
    planted = uuid.uuid4()
    assets = tmp_path / "Assets"
    assets.mkdir()
    sidecar = {
        "asset": str(planted).upper(),
        "note": LEAK,
    }
    (assets / "mapping.plist").write_bytes(plistlib.dumps(sidecar, fmt=plistlib.FMT_BINARY))
    (assets / f"{uuid.uuid4()}.plist").symlink_to(assets / "mapping.plist")

    media = bytearray(b"\x00" * 64)
    media[12:28] = planted.bytes
    media[28:] = str(planted).upper().encode("ascii")
    db_path = tmp_path / "store.sqlite"
    (tmp_path / "assetFile.cache").write_bytes(b"cache-prefix" + planted.bytes + LEAK.encode())

    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    connection.execute(
        "INSERT INTO ZSTOREDMESSAGE VALUES (2, 0, NULL, NULL, NULL, ?, NULL, NULL, NULL, NULL, NULL, NULL)",
        (bytes(media),),
    )
    connection.commit()
    connection.close()

    summary = summarize(db_path, assets)
    rendered = json.dumps(summary, sort_keys=True)
    sidecars = summary["sidecars"]
    assert str(planted) not in rendered
    assert str(planted).upper() not in rendered
    assert planted.hex not in rendered
    assert LEAK not in rendered
    assert "mapping.plist" not in rendered
    assert sidecars["asset_plists"]["files"] == 1
    assert sidecars["asset_plists"]["files_with_reference_uuid"] == 1
    assert sidecars["asset_plists"]["references_found"] == 1
    assert sidecars["asset_plists"]["key_types"]["asset"] == {"string": 1}
    assert sidecars["asset_plists"]["key_types"]["note"] == {"string": 1}
    assert sidecars["asset_file_cache"]["present"] is True
    assert sidecars["asset_file_cache"]["references_found"] == 1
    assert sidecars["asset_file_cache"]["magic"] == "opaque"


def test_sidecar_scan_finds_utf16_uuid_without_printing_it(tmp_path: Path):
    planted = uuid.uuid4()
    assets = tmp_path / "Assets"
    assets.mkdir()
    (assets / "empty.plist").write_bytes(plistlib.dumps({"note": LEAK}, fmt=plistlib.FMT_BINARY))
    media = bytearray(b"\x00" * 64)
    media[12:28] = planted.bytes
    media[28:] = str(planted).upper().encode("ascii")
    db_path = tmp_path / "store.sqlite"
    utf16 = str(planted).upper().encode("utf-16-be")
    (tmp_path / "assetFile.cache").write_bytes(b"cache-prefix" + utf16)

    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    connection.execute(
        "INSERT INTO ZSTOREDMESSAGE VALUES (2, 0, NULL, NULL, NULL, ?, NULL, NULL, NULL, NULL, NULL, NULL)",
        (bytes(media),),
    )
    connection.commit()
    connection.close()

    summary = summarize(db_path, assets)
    rendered = json.dumps(summary, sort_keys=True)
    assert str(planted) not in rendered
    assert str(planted).upper() not in rendered
    assert planted.hex not in rendered
    assert LEAK not in rendered
    assert summary["sidecars"]["asset_plists"]["references_found"] == 0
    assert summary["sidecars"]["asset_file_cache"]["references_found"] == 1


def test_sidecar_scan_counts_asset_uuid_hits_without_printing_names(tmp_path: Path):
    asset_id = uuid.uuid4()
    reference_id = uuid.uuid4()
    assets = tmp_path / "Assets"
    assets.mkdir()
    (assets / f"{asset_id}.mov").write_bytes(b"x")
    (assets / "mapping.plist").write_bytes(
        plistlib.dumps({"file": str(asset_id).upper()}, fmt=plistlib.FMT_BINARY)
    )
    media = bytearray(b"\x00" * 64)
    media[12:28] = reference_id.bytes
    media[28:] = str(reference_id).upper().encode("ascii")
    db_path = tmp_path / "store.sqlite"
    (tmp_path / "assetFile.cache").write_bytes(str(asset_id).encode("utf-16-le"))

    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    connection.execute(
        "INSERT INTO ZSTOREDMESSAGE VALUES (2, 0, NULL, NULL, NULL, ?, NULL, NULL, NULL, NULL, NULL, NULL)",
        (bytes(media),),
    )
    connection.commit()
    connection.close()

    summary = summarize(db_path, assets)
    rendered = json.dumps(summary, sort_keys=True)
    assert str(asset_id) not in rendered
    assert str(asset_id).upper() not in rendered
    assert str(reference_id) not in rendered
    assert summary["sidecars"]["asset_plists"]["asset_uuids_found"] == 1
    assert summary["sidecars"]["asset_plists"]["references_found"] == 0
    assert summary["sidecars"]["asset_file_cache"]["asset_uuids_found"] == 1
    assert summary["sidecars"]["asset_file_cache"]["references_found"] == 0
    assert summary["sidecars"]["asset_file_cache"]["asset_uuid_hits_by_suffix"] == {"mov": 1}
    assert summary["sidecars"]["asset_file_cache"]["uuid_strings"]["utf16_unique"] == 1


def test_cache_uuid_spacing_reports_gaps_without_strings(tmp_path: Path):
    asset_id = uuid.uuid4()
    assets = tmp_path / "Assets"
    assets.mkdir()
    (assets / f"{asset_id}.mov").write_bytes(b"x")
    db_path = tmp_path / "store.sqlite"
    record = str(asset_id).upper().encode("ascii")
    (tmp_path / "assetFile.cache").write_bytes(b"HEAD" + record + b"AB" + MARKER + record + b"TAIL")

    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    connection.commit()
    connection.close()

    summary = summarize(db_path, assets)
    rendered = json.dumps(summary, sort_keys=True)
    spacing = summary["sidecars"]["asset_file_cache"]["uuid_spacing"]
    assert str(asset_id) not in rendered
    assert str(asset_id).upper() not in rendered
    assert spacing["occurrences"] == 2
    assert spacing["prefix_bytes"] == 4
    assert spacing["suffix_bytes"] == 4
    assert spacing["start_gap_histogram"] == {"48": 1}
    assert spacing["between_distinct"] == {"48": [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1]}
    assert MARKER.decode() not in rendered


def test_output_file_stays_outside_repository(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assets = tmp_path / "Assets"
    assets.mkdir()
    db_path = tmp_path / "store.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    connection.commit()
    connection.close()

    output = tmp_path / "summary.json"
    code = main(["--db", str(db_path), "--assets", str(assets), "--output", str(output)])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "Wrote summary.\n"
    assert output.is_file()
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    written = output.read_text(encoding="utf-8")
    assert '"schema": "ok"' in written
    assert str(tmp_path) not in captured.out + captured.err

    repo_output = Path(__file__).resolve().parents[1] / "output.json"
    code = main(["--db", str(db_path), "--assets", str(assets), "--output", str(repo_output)])
    captured = capsys.readouterr()
    assert code == 1
    assert not repo_output.exists()
    assert "output.json" not in captured.out + captured.err
    assert "outside the repository" in captured.err


def _write_selected_store(tmp_path: Path) -> tuple[Path, Path, Path, uuid.UUID]:
    planted = uuid.uuid4()
    prefix = planted.hex[:2]
    assets = tmp_path / "Assets" / prefix
    assets.mkdir(parents=True)
    media_path = assets / f"{str(planted).upper()}.MOV"
    media_path.write_bytes(b"\x00\x00\x00\x14ftypqt  " + MARKER)
    archive = plistlib.dumps(
        {"$archiver": "NSKeyedArchiver", "$objects": [LEAK], "$top": {"root": 1}},
        fmt=plistlib.FMT_BINARY,
    )
    (assets / f"{str(planted).upper()}.plist").write_bytes(archive)
    (tmp_path / "assetFile.cache").write_bytes(
        b"HEAD" + str(planted).upper().encode("ascii") + b"TAIL"
    )
    created = datetime(2026, 7, 29, 10, 8, 30).timestamp() - 978_307_200
    other = datetime(2026, 7, 28, 9, 0, 0).timestamp() - 978_307_200
    reference = bytearray(b"\x11" * 64)
    db_path = tmp_path / "store.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZDURATION REAL,
            ZFILETYPE TEXT,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZFROM TEXT,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    connection.execute(
        """
        INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            2,
            0,
            created,
            None,
            created,
            15.2,
            "MOV",
            bytes(reference),
            archive,
            b"raw-transcript-bytes",
            LEAK,
            planted.bytes,
            uuid.uuid4().bytes,
            None,
            None,
        ),
    )
    connection.execute(
        """
        INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            2,
            1,
            other,
            None,
            other,
            40.0,
            "AMR",
            None,
            None,
            None,
            LEAK,
            uuid.uuid4().bytes,
            uuid.uuid4().bytes,
            None,
            None,
        ),
    )
    connection.commit()
    connection.close()
    return db_path, tmp_path / "Assets", media_path, planted


def test_selected_asset_check_hides_identifiers(tmp_path: Path):
    db_path, assets, media_path, planted = _write_selected_store(tmp_path)
    summary = summarize(
        db_path,
        assets,
        media_path,
        "2026-07-29 10:08",
        15.0,
    )
    rendered = json.dumps(summary, sort_keys=True)
    selected = summary["selected"]
    assert LEAK not in rendered
    assert planted.hex not in rendered
    assert str(planted) not in rendered
    assert str(planted).upper() not in rendered
    assert str(media_path) not in rendered
    assert MARKER.decode() not in rendered
    assert "raw-transcript-bytes" not in rendered
    assert selected["suffix"] == "mov"
    assert selected["magic"] == "quicktime"
    assert selected["prefix_matches"] is True
    assert selected["siblings"] == {
        "amr": False,
        "mov": True,
        "plist": True,
        "transcript": False,
    }
    assert selected["sibling_plist"]["kind"] == "keyed_archive_inert"
    assert selected["in_cache"] is True
    assert selected["reference_hits"] == 0
    assert selected["row_uuid_hits"] == {
        "call": 0,
        "conversation": 0,
        "record": 1,
        "reminder": 0,
    }
    assert selected["core_data_minute_matches"] == 1
    assert selected["unix_minute_matches"] == 0
    assert selected["core_data_minute_and_duration_matches"] == 1
    assert selected["matched"]["mailbox"] == {"2": 1}
    assert selected["matched"]["message"] == {"0": 1}
    assert selected["matched"]["has_reference"] == 1
    assert selected["matched"]["filetype_matches_suffix"] == 1
    assert selected["matched"]["record_uuid_equals_asset"] == 1
    assert selected["matched"]["record_uuid_equals_asset_le"] == 0
    assert selected["matched"]["rows_sharing_record_uuid"] == 1
    assert selected["matched"]["transcript_kinds"] == {"keyed_archive_inert": 1}
    assert summary["record_uuid_assets"]["asset_uuids"] == 1
    assert summary["record_uuid_assets"]["rows_matching_asset_be"] == 1
    assert summary["record_uuid_assets"]["rows_matching_asset_le"] == 0
    assert summary["record_uuid_assets"]["referenced_rows_matching_asset_be"] == 1
    assert summary["record_uuid_assets"]["asset_uuids_matching_record_be"] == 1
    assert summary["record_uuid_assets"]["distinct_record_uuids"] == 2
    assert summary["record_uuid_assets"]["matching_uuid_row_counts"] == {"1": 1}
    assert summary["record_uuid_assets"]["suffix_sets"] == {"mov+plist": 1}
    assert summary["record_uuid_assets"]["repeated_record_uuids"]["count"] == 0


def test_selected_asset_outside_root_fails_closed(tmp_path: Path):
    db_path, assets, _media_path, planted = _write_selected_store(tmp_path)
    outside = tmp_path / f"{planted}.MOV"
    outside.write_bytes(b"outside")
    with pytest.raises(ProbeReadError) as caught:
        summarize(db_path, assets, outside, "2026-07-29 10:08", 15.0)
    assert str(outside) not in str(caught.value)
    assert planted.hex not in str(caught.value)


def test_selected_cli_requires_all_fields(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    db_path, assets, media_path, planted = _write_selected_store(tmp_path)
    code = main(["--db", str(db_path), "--assets", str(assets), "--asset", str(media_path)])
    captured = capsys.readouterr()
    assert code == 1
    assert planted.hex not in captured.out + captured.err
    assert str(media_path) not in captured.out + captured.err
    assert "incomplete" in captured.err


def test_repeated_record_uuid_counts_hide_identifiers(tmp_path: Path):
    planted = uuid.uuid4()
    assets = tmp_path / "Assets" / planted.hex[:2]
    assets.mkdir(parents=True)
    (assets / f"{planted}.mov").write_bytes(b"not-audio")
    created = datetime(2024, 6, 15, tzinfo=UTC).timestamp() - 978_307_200
    first = bytearray(b"\x11" * 64)
    second = bytearray(b"\x22" * 64)
    db_path = tmp_path / "store.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    for mailbox, message, media in ((2, 0, bytes(first)), (2, 1, bytes(second))):
        connection.execute(
            """
            INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mailbox,
                message,
                created,
                None,
                created,
                media,
                None,
                None,
                planted.bytes,
                uuid.uuid4().bytes,
                None,
                None,
            ),
        )
    connection.commit()
    connection.close()

    summary = summarize(db_path, tmp_path / "Assets")
    rendered = json.dumps(summary, sort_keys=True)
    repeated = summary["record_uuid_assets"]["repeated_record_uuids"]
    assert planted.hex not in rendered
    assert str(planted) not in rendered
    assert repeated == {
        "all_equal_message_file": 0,
        "all_equal_reference_uuid": 0,
        "all_have_reference": 1,
        "all_have_transcript": 0,
        "all_have_transcript_data": 0,
        "all_same_call_uuid": 0,
        "all_same_created": 1,
        "all_same_duration": 1,
        "all_same_filetype": 1,
        "all_same_mailbox": 1,
        "all_same_message": 0,
        "all_same_modified": 1,
        "count": 1,
        "filetype_sets": {"absent": 1},
        "mailbox_sets": {"2": 1},
        "message_sets": {"0+1": 1},
        "rows": 2,
        "suffix_sets": {"mov": 1},
    }


def test_media_presence_buckets_duration_and_hides_identifiers(tmp_path: Path):
    live = uuid.uuid4()
    empty = uuid.uuid4()
    assets = tmp_path / "Assets"
    (assets / live.hex[:2]).mkdir(parents=True)
    (assets / empty.hex[:2]).mkdir(parents=True)
    (assets / live.hex[:2] / f"{live}.mov").write_bytes(b"not-audio")
    (assets / empty.hex[:2] / f"{empty}.amr").write_bytes(b"#!AMR\n")
    created = datetime(2024, 6, 15, tzinfo=UTC).timestamp() - 978_307_200
    transcript = plistlib.dumps({"text": LEAK, "confidence": 1}, fmt=plistlib.FMT_BINARY)
    db_path = tmp_path / "store.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZDURATION REAL,
            ZFILETYPE TEXT,
            ZTRANSCRIPTTYPE TEXT,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZFROM TEXT,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    rows = (
        (2, 0, None, 18.4, "MOV", "plist", b"\x11" * 64, transcript, live.bytes, LEAK),
        (2, 1, None, 1.2, "AMR", None, b"\x22" * 64, None, empty.bytes, LEAK),
        (2, 0, created, 22.0, None, None, None, None, uuid.uuid4().bytes, LEAK),
        (2, 1, created, 0.0, None, None, None, None, uuid.uuid4().bytes, LEAK),
    )
    for (
        mailbox,
        message,
        deleted,
        duration,
        filetype,
        transcript_type,
        media,
        blob,
        record,
        sender,
    ) in rows:
        connection.execute(
            """
            INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mailbox,
                message,
                created,
                deleted,
                created,
                duration,
                filetype,
                transcript_type,
                media,
                blob,
                None,
                sender,
                record,
                uuid.uuid4().bytes,
                None,
                None,
            ),
        )
    connection.commit()
    connection.close()

    summary = summarize(db_path, assets)
    rendered = json.dumps(summary, sort_keys=True)
    presence = summary["media_presence"]
    assert LEAK not in rendered
    assert live.hex not in rendered
    assert empty.hex not in rendered
    assert str(live) not in rendered
    assert "18.4" not in rendered
    assert "22.0" not in rendered
    assert presence["columns"] == {
        "ZDURATION": True,
        "ZFILETYPE": True,
        "ZTRANSCRIPTTYPE": True,
    }
    assert presence["focus"]["deletion_dated"]["records"] == 2
    assert presence["focus"]["deletion_dated"]["has_asset"] == 0
    assert presence["focus"]["deletion_dated"]["has_transcript"] == 0
    assert presence["focus"]["deletion_dated"]["duration"] == {"longer": 1, "zero": 1}
    assert presence["focus"]["live_amr_without_transcript_type"] == {
        "duration": {"short_le_3": 1},
        "filetype": {"amr": 1},
        "has_asset": 1,
        "has_reference": 1,
        "has_transcript": 0,
        "has_transcript_data": 0,
        "mailbox": {"2": 1},
        "message": {"1": 1},
        "records": 1,
        "suffix_set": {"amr": 1},
        "transcript_type": {"None": 1},
    }
    assert presence["focus"]["live_without_transcript_type"]["records"] == 1


def test_transcript_data_shape_hides_bytes_and_counts_structure(tmp_path: Path):
    planted = uuid.uuid4()
    assets = tmp_path / "Assets" / planted.hex[:2]
    assets.mkdir(parents=True)
    (assets / f"{planted}.mov").write_bytes(b"not-audio")
    payload = zlib.compress(b"bplist00" + LEAK.encode())
    opaque = b"opaque-bytes" + planted.bytes
    created = datetime(2024, 6, 15, tzinfo=UTC).timestamp() - 978_307_200
    db_path = tmp_path / "store.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    connection.execute(
        "INSERT INTO ZSTOREDMESSAGE VALUES (2, 0, ?, NULL, ?, ?, ?, ?, ?, ?, NULL, NULL)",
        (
            created,
            created,
            b"\x11" * 64,
            b"bplist00-transcript",
            opaque,
            planted.bytes,
            uuid.uuid4().bytes,
        ),
    )
    connection.commit()
    connection.close()

    summary = summarize(db_path, tmp_path / "Assets")
    rendered = json.dumps(summary, sort_keys=True)
    shape = summary["transcript_data_shape"]
    assert LEAK not in rendered
    assert planted.hex not in rendered
    assert payload.hex() not in rendered
    assert "opaque-bytes" not in rendered
    assert "bplist00" not in rendered
    assert shape["rows"] == 1
    assert shape["compression"] == {"none": 1}
    assert shape["record_uuid_hits"] == 1
    assert shape["presence"]["both_present"] == 1
    assert shape["distinct_prefix4"] == 1

    connection = sqlite3.connect(db_path)
    connection.execute(
        "UPDATE ZSTOREDMESSAGE SET ZTRANSCRIPTDATA = ?",
        (payload,),
    )
    connection.commit()
    connection.close()
    compressed = summarize(db_path, tmp_path / "Assets")["transcript_data_shape"]
    compressed_rendered = json.dumps(compressed, sort_keys=True)
    assert LEAK not in compressed_rendered
    assert compressed["compression"] == {"zlib": 1}
    assert compressed["inner_magic"] == {"bplist": 1}


def test_shared_record_pair_stats_hide_identifiers(tmp_path: Path):
    planted = uuid.uuid4()
    call = uuid.uuid4()
    assets = tmp_path / "Assets" / planted.hex[:2]
    assets.mkdir(parents=True)
    (assets / f"{planted}.mov").write_bytes(b"not-audio")
    (assets / f"{planted}.amr").write_bytes(b"#!AMR\n")
    (assets / f"{planted}.plist").write_bytes(b"bplist00")
    created = datetime(2024, 6, 15, tzinfo=UTC).timestamp() - 978_307_200
    transcript = plistlib.dumps({"text": LEAK}, fmt=plistlib.FMT_BINARY)
    db_path = tmp_path / "store.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE ZSTOREDMESSAGE (
            ZMAILBOXTYPE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZDATECREATED REAL,
            ZDATEDELETED REAL,
            ZDATEMODIFIED REAL,
            ZDURATION REAL,
            ZFILETYPE TEXT,
            ZTRANSCRIPTTYPE TEXT,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB,
            ZCALLUUID BLOB,
            ZCONVERSATIONID BLOB,
            ZREMINDERUUID BLOB
        )
        """
    )
    for message, filetype, media in ((0, "MOV", b"\x11" * 64), (1, "AMR", b"\x22" * 64)):
        connection.execute(
            """
            INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                2,
                message,
                created,
                None,
                created,
                12.5,
                filetype,
                "plist",
                media,
                transcript,
                b"opaque-data",
                planted.bytes,
                call.bytes,
                None,
                None,
            ),
        )
    connection.commit()
    connection.close()

    summary = summarize(db_path, tmp_path / "Assets")
    rendered = json.dumps(summary, sort_keys=True)
    repeated = summary["record_uuid_assets"]["repeated_record_uuids"]
    assert LEAK not in rendered
    assert planted.hex not in rendered
    assert call.hex not in rendered
    assert "12.5" not in rendered
    assert "opaque-data" not in rendered
    assert repeated["count"] == 1
    assert repeated["all_same_call_uuid"] == 1
    assert repeated["all_same_created"] == 1
    assert repeated["all_same_duration"] == 1
    assert repeated["all_same_filetype"] == 0
    assert repeated["all_have_transcript"] == 1
    assert repeated["all_have_transcript_data"] == 1
    assert repeated["filetype_sets"] == {"amr+mov": 1}
    assert repeated["suffix_sets"] == {"amr+mov+plist": 1}
