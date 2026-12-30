import hashlib
import json
import plistlib
import sqlite3
import stat
import uuid
from pathlib import Path

import pytest

from callledger.analyze import (
    AnalyzeReviewError,
    AnalyzeWriteError,
    analyze_archive,
    extract_numbers,
    main,
    normalize_script,
)
from callledger.archive import ingest_export
from callledger.bulk_export import export_all

LEAK = "purple-otter-transcript-should-not-appear"
SENDER = "sender-should-not-appear"
CALLBACK = "877-578-3381"
CALLBACK_DIGITS = "8775783381"
OTHER_SENDER = "212-555-0100"


def _archive_bytes(text: str = LEAK) -> bytes:
    return plistlib.dumps(
        {
            "$archiver": "NSKeyedArchiver",
            "$objects": ["$null", text],
            "$top": {"root": plistlib.UID(1)},
            "$version": 100000,
        },
        fmt=plistlib.FMT_BINARY,
    )


def _mov_bytes(tag: bytes = b"synthetic-audio") -> bytes:
    return b"\x00\x00\x00\x14ftypqt  " + tag


def _amr_bytes() -> bytes:
    return b"#!AMR\n" + b"synthetic-amr"


def _write_asset(assets: Path, record: uuid.UUID, suffix: str, payload: bytes) -> Path:
    folder = assets / record.hex[:2].upper()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{str(record).upper()}.{suffix}"
    path.write_bytes(payload)
    return path


def _connect(db_path: Path) -> sqlite3.Connection:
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
            ZFROM TEXT,
            ZCALLUUID BLOB,
            ZMESSAGEFILE BLOB,
            ZTRANSCRIPT BLOB,
            ZTRANSCRIPTDATA BLOB,
            ZRECORDUUID BLOB
        )
        """
    )
    return connection


def _insert(
    connection: sqlite3.Connection,
    *,
    mailbox: int,
    message: int,
    deleted: float | None,
    duration: float,
    filetype: str | None,
    transcript_type: str | None,
    media: bytes | None,
    transcript: bytes | None,
    transcript_data: bytes | None,
    record: uuid.UUID,
    sender: str | None,
    created: float = 1000.0,
    call: uuid.UUID | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO ZSTOREDMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mailbox,
            message,
            created,
            deleted,
            1001.0,
            duration,
            filetype,
            transcript_type,
            sender,
            None if call is None else call.bytes,
            media,
            transcript,
            transcript_data,
            record.bytes,
        ),
    )


def _export_archive(tmp_path: Path, rows: list[dict[str, object]], name: str = "run") -> Path:
    assets = tmp_path / f"{name}-assets"
    db_path = tmp_path / f"{name}.sqlite"
    connection = _connect(db_path)
    for row in rows:
        record = row["record"]
        assert isinstance(record, uuid.UUID)
        deleted = None if row.get("deleted") is None else float(row["deleted"])
        suffix = row.get("suffix")
        payload = row.get("payload")
        transcript_text = row.get("transcript_text", LEAK)
        transcript_blob: bytes | None
        if row.get("transcript") is False or deleted is not None:
            transcript_blob = None
        elif row.get("transcript_blob") is not None:
            blob = row["transcript_blob"]
            assert isinstance(blob, bytes)
            transcript_blob = blob
        else:
            assert isinstance(transcript_text, str)
            transcript_blob = _archive_bytes(transcript_text)
        if deleted is None and isinstance(suffix, str) and isinstance(payload, bytes):
            _write_asset(assets, record, suffix, payload)
            if suffix == "MOV" and transcript_blob is not None:
                _write_asset(assets, record, "plist", transcript_blob)
            extra = row.get("extra_suffix")
            extra_payload = row.get("extra_payload")
            if isinstance(extra, str) and isinstance(extra_payload, bytes):
                _write_asset(assets, record, extra, extra_payload)
        _insert(
            connection,
            mailbox=int(row["mailbox"]),
            message=int(row["message"]),
            deleted=deleted,
            duration=float(row.get("duration", 12.0)),
            filetype=None if row.get("filetype") is None else str(row["filetype"]),
            transcript_type=(
                None if row.get("transcript_type") is None else str(row["transcript_type"])
            ),
            media=None if row.get("media") is None else bytes(row["media"]),
            transcript=transcript_blob,
            transcript_data=None if transcript_blob is None else b"opaque",
            record=record,
            sender=(
                SENDER
                if "sender" not in row
                else None
                if row["sender"] is None
                else str(row["sender"])
            ),
            created=float(row.get("created", 1000.0)),
            call=row.get("call") if isinstance(row.get("call"), uuid.UUID) else None,
        )
    connection.commit()
    connection.close()
    export_dir = tmp_path / f"{name}-export"
    export_all(db_path, assets, export_dir)
    archive_dir = tmp_path / f"{name}-archive"
    ingest_export(export_dir, archive_dir)
    return archive_dir


def _live_mov(
    record: uuid.UUID,
    *,
    text: str,
    sender: str | None = SENDER,
    payload: bytes | None = None,
    created: float = 1000.0,
    message: int = 0,
    call: uuid.UUID | None = None,
) -> dict[str, object]:
    audio = _mov_bytes() if payload is None else payload
    return {
        "record": record,
        "suffix": "MOV",
        "payload": audio,
        "mailbox": 2,
        "message": message,
        "filetype": "MOV",
        "transcript_type": "plist",
        "media": b"\x11" * 64,
        "transcript_text": text,
        "sender": sender,
        "created": created,
        "call": call,
    }


def _finding(analysis_dir: Path) -> list[dict[str, object]]:
    rows = []
    for path in sorted((analysis_dir / "events").glob("*.json")):
        rows.append(json.loads(path.read_text(encoding="utf-8")))
    return rows


def _archive_fingerprint(archive_dir: Path) -> tuple[str, frozenset[str], int]:
    digest = hashlib.sha256((archive_dir / "archive.sqlite").read_bytes()).hexdigest()
    objects = frozenset(path.name for path in (archive_dir / "objects").iterdir() if path.is_file())
    connection = sqlite3.connect(archive_dir / "archive.sqlite")
    try:
        count = int(connection.execute("SELECT COUNT(*) FROM events").fetchone()[0])
    finally:
        connection.close()
    return digest, objects, count


def test_extract_numbers_keeps_spoken_and_unparsed_apart():
    spoken, unparsed = extract_numbers(f"Call me at {CALLBACK} or 555-1212.")
    assert spoken == [{"digits": CALLBACK_DIGITS, "kind": "spoken_callback", "raw": CALLBACK}]
    assert unparsed[0]["kind"] == "unparsed_number"
    assert unparsed[0]["digits"] == "5551212"
    assert normalize_script("  Hello, World.  ") == "hello, world"


def test_spoken_callback_stays_distinct_from_observed_sender(tmp_path: Path):
    archive_dir = _export_archive(
        tmp_path,
        [
            _live_mov(
                uuid.uuid4(),
                text=f"Please call {CALLBACK} today.",
                sender=OTHER_SENDER,
            )
        ],
    )
    analysis_dir = tmp_path / "analysis"
    result = analyze_archive(archive_dir, analysis_dir)
    finding = _finding(analysis_dir)[0]
    assert result["spoken_callbacks"] == 1
    assert finding["observed_sender"] == OTHER_SENDER
    assert finding["observed_sender_digits"] == "2125550100"
    assert finding["callbacks"] == [
        {"digits": CALLBACK_DIGITS, "kind": "spoken_callback", "raw": CALLBACK}
    ]
    assert "apple_transcript_machine_generated" in finding["labels"]
    assert "call_history_not_used" in finding["labels"]


def test_matching_sender_and_spoken_digits_remain_two_fields(tmp_path: Path):
    archive_dir = _export_archive(
        tmp_path,
        [_live_mov(uuid.uuid4(), text=f"Call {CALLBACK} now.", sender=CALLBACK)],
    )
    analysis_dir = tmp_path / "analysis"
    analyze_archive(archive_dir, analysis_dir)
    finding = _finding(analysis_dir)[0]
    assert finding["observed_sender"] == CALLBACK
    assert finding["observed_sender_digits"] == CALLBACK_DIGITS
    assert finding["callbacks"][0]["kind"] == "spoken_callback"
    assert finding["callbacks"][0]["digits"] == CALLBACK_DIGITS


def test_unparsed_digit_string_is_labeled_not_rewritten(tmp_path: Path):
    archive_dir = _export_archive(
        tmp_path,
        [_live_mov(uuid.uuid4(), text="Reference 555-1212 only.")],
    )
    analysis_dir = tmp_path / "analysis"
    result = analyze_archive(archive_dir, analysis_dir)
    finding = _finding(analysis_dir)[0]
    assert result["spoken_callbacks"] == 0
    assert result["unparsed_numbers"] == 1
    assert finding["unparsed"][0]["raw"] == "555-1212"
    assert finding["unparsed"][0]["digits"] == "5551212"
    assert "callback_unparsed" in finding["labels"]


def test_identical_scripts_form_exact_cluster(tmp_path: Path):
    text = "This is the same recorded script."
    archive_dir = _export_archive(
        tmp_path,
        [
            _live_mov(uuid.uuid4(), text=text, created=1000.0),
            _live_mov(uuid.uuid4(), text=text, created=1001.0, payload=_mov_bytes(b"other")),
        ],
    )
    analysis_dir = tmp_path / "analysis"
    result = analyze_archive(archive_dir, analysis_dir)
    clusters = json.loads((analysis_dir / "clusters.json").read_text(encoding="utf-8"))
    assert result["exact_clusters"] == 1
    assert clusters["clusters"][0]["kind"] == "exact_script"
    assert clusters["clusters"][0]["member_count"] == 2
    assert all("cluster_unreviewed" in item["labels"] for item in _finding(analysis_dir))


def test_near_duplicate_scripts_form_candidate_cluster(tmp_path: Path):
    archive_dir = _export_archive(
        tmp_path,
        [
            _live_mov(
                uuid.uuid4(),
                text="Please call today for tax relief options.",
                created=1000.0,
            ),
            _live_mov(
                uuid.uuid4(),
                text="Please call today for tax relief option.",
                created=1001.0,
                payload=_mov_bytes(b"near"),
            ),
        ],
    )
    analysis_dir = tmp_path / "analysis"
    result = analyze_archive(archive_dir, analysis_dir)
    clusters = json.loads((analysis_dir / "clusters.json").read_text(encoding="utf-8"))
    assert result["candidate_clusters"] == 1
    assert clusters["clusters"][0]["kind"] == "candidate_script"
    assert all("cluster_candidate" in item["labels"] for item in _finding(analysis_dir))


def test_identical_audio_does_not_force_one_cluster(tmp_path: Path):
    payload = _mov_bytes()
    archive_dir = _export_archive(
        tmp_path,
        [
            _live_mov(uuid.uuid4(), text="First unique script.", payload=payload, created=1000.0),
            _live_mov(uuid.uuid4(), text="Second unique script.", payload=payload, created=1001.0),
        ],
    )
    analysis_dir = tmp_path / "analysis"
    result = analyze_archive(archive_dir, analysis_dir)
    findings = _finding(analysis_dir)
    assert result["exact_clusters"] == 0
    assert result["candidate_clusters"] == 0
    assert all(item["cluster_id"] is None for item in findings)
    assert all("identical_audio_distinct_events" in item["labels"] for item in findings)


def test_shared_record_uuid_stays_two_events(tmp_path: Path):
    record = uuid.uuid4()
    call = uuid.uuid4()
    archive_dir = _export_archive(
        tmp_path,
        [
            {
                **_live_mov(record, text="Shared uuid first.", call=call),
                "extra_suffix": "AMR",
                "extra_payload": _amr_bytes(),
            },
            {
                "record": record,
                "suffix": "AMR",
                "payload": _amr_bytes(),
                "mailbox": 2,
                "message": 1,
                "filetype": "AMR",
                "transcript_type": "plist",
                "media": b"\x22" * 64,
                "transcript_text": "Shared uuid second.",
                "sender": SENDER,
                "call": call,
            },
        ],
    )
    analysis_dir = tmp_path / "analysis"
    result = analyze_archive(archive_dir, analysis_dir)
    findings = _finding(analysis_dir)
    assert result["events_seen"] == 2
    assert {item["message"] for item in findings} == {0, 1}
    assert {item["record_uuid"] for item in findings} == {str(record)}


def test_missing_transcript_failed_decode_and_tombstone_are_labeled(tmp_path: Path):
    archive_dir = _export_archive(
        tmp_path,
        [
            {
                "record": uuid.uuid4(),
                "suffix": "AMR",
                "payload": _amr_bytes(),
                "mailbox": 2,
                "message": 1,
                "filetype": "AMR",
                "transcript_type": None,
                "media": b"\x11" * 64,
                "transcript": False,
                "sender": SENDER,
            },
            {
                **_live_mov(uuid.uuid4(), text="unused", created=1001.0),
                "transcript_blob": plistlib.dumps({"not": "keyed"}, fmt=plistlib.FMT_BINARY),
            },
            {
                "record": uuid.uuid4(),
                "mailbox": 2,
                "message": 0,
                "filetype": None,
                "transcript_type": None,
                "media": None,
                "deleted": 2000.0,
                "transcript": False,
                "sender": None,
                "created": 1002.0,
            },
        ],
    )
    analysis_dir = tmp_path / "analysis"
    analyze_archive(archive_dir, analysis_dir)
    findings = _finding(analysis_dir)
    labels = [set(item["labels"]) for item in findings]
    assert any(
        "transcript_absent" in item_labels and finding["callbacks"] == []
        for item_labels, finding in zip(labels, findings, strict=True)
    )
    assert any("transcript_failed" in item for item in labels)
    tombstone = next(item for item in findings if item["kind"] == "tombstone")
    assert "tombstone_no_media" in tombstone["labels"]
    assert "sender_absent" in tombstone["labels"]
    assert tombstone["callbacks"] == []
    assert tombstone["cluster_id"] is None


def test_review_accept_reject_split_does_not_mutate_archive(tmp_path: Path):
    text = "Repeat this campaign script."
    archive_dir = _export_archive(
        tmp_path,
        [
            _live_mov(uuid.uuid4(), text=text, created=1000.0),
            _live_mov(uuid.uuid4(), text=text, created=1001.0, payload=_mov_bytes(b"b")),
        ],
    )
    before = _archive_fingerprint(archive_dir)
    analysis_dir = tmp_path / "analysis"
    analyze_archive(archive_dir, analysis_dir)
    review = json.loads((analysis_dir / "review.json").read_text(encoding="utf-8"))
    cluster_id = review["clusters"][0]["cluster_id"]
    for decision, status in (("accept", "accepted"), ("reject", "rejected"), ("split", "split")):
        review_path = tmp_path / f"review-{decision}.json"
        review_path.write_text(
            json.dumps(
                {
                    "clusters": [
                        {
                            "campaign_label": "tax-relief" if decision == "accept" else None,
                            "cluster_id": cluster_id,
                            "decision": decision,
                            "notes": "human review",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        result = analyze_archive(archive_dir, analysis_dir, review_path)
        findings = _finding(analysis_dir)
        assert result["review_applied"] is True
        assert all(item["campaign_status"] == status for item in findings)
        if decision == "accept":
            assert all(item["campaign_label"] == "tax-relief" for item in findings)
        assert all("cluster_unreviewed" not in item["labels"] for item in findings)
    assert _archive_fingerprint(archive_dir) == before


def test_malformed_review_fails_closed(tmp_path: Path):
    archive_dir = _export_archive(
        tmp_path,
        [_live_mov(uuid.uuid4(), text="Solo script.")],
    )
    analysis_dir = tmp_path / "analysis"
    analyze_archive(archive_dir, analysis_dir)
    bad = tmp_path / "bad-review.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(AnalyzeReviewError):
        analyze_archive(archive_dir, analysis_dir, bad)
    unknown = tmp_path / "unknown-review.json"
    unknown.write_text(
        json.dumps(
            {
                "clusters": [
                    {
                        "cluster_id": "0" * 64,
                        "decision": "accept",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(AnalyzeReviewError):
        analyze_archive(archive_dir, analysis_dir, unknown)


def test_result_and_cli_hide_identifiers(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    record = uuid.uuid4()
    archive_dir = _export_archive(
        tmp_path,
        [_live_mov(record, text=f"{LEAK} {CALLBACK}", sender=SENDER)],
    )
    result_path = tmp_path / "result.json"
    code = main(
        [
            "--archive",
            str(archive_dir),
            "--analysis",
            str(tmp_path / "analysis"),
            "--result",
            str(result_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "Wrote result.\n"
    blob = result_path.read_text(encoding="utf-8") + captured.out + captured.err
    assert record.hex not in blob
    assert str(record) not in blob
    assert LEAK not in blob
    assert SENDER not in blob
    assert CALLBACK not in blob
    assert CALLBACK_DIGITS not in blob
    assert str(archive_dir) not in blob
    digest = hashlib.sha256(_mov_bytes()).hexdigest()
    assert digest not in blob
    assert stat.S_IMODE(result_path.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "analysis").stat().st_mode) == 0o700


def test_analysis_refuses_repo_and_symlink_paths(tmp_path: Path):
    archive_dir = _export_archive(
        tmp_path,
        [_live_mov(uuid.uuid4(), text="Repo path check.")],
    )
    repo_analysis = Path(__file__).resolve().parents[1] / "private-analysis"
    with pytest.raises(AnalyzeWriteError):
        analyze_archive(archive_dir, repo_analysis)
    assert not repo_analysis.exists()
    repo_archive = Path(__file__).resolve().parents[1]
    with pytest.raises(AnalyzeWriteError):
        analyze_archive(repo_archive, tmp_path / "analysis")
    target = tmp_path / "real-analysis"
    target.mkdir()
    link = tmp_path / "analysis-link"
    link.symlink_to(target)
    with pytest.raises(AnalyzeWriteError):
        analyze_archive(archive_dir, link)


def test_reanalysis_is_idempotent_for_machine_findings(tmp_path: Path):
    text = "Stable script for reanalysis."
    archive_dir = _export_archive(
        tmp_path,
        [
            _live_mov(uuid.uuid4(), text=text, created=1000.0),
            _live_mov(uuid.uuid4(), text=text, created=1001.0, payload=_mov_bytes(b"c")),
        ],
    )
    analysis_dir = tmp_path / "analysis"
    first = analyze_archive(archive_dir, analysis_dir)
    clusters = (analysis_dir / "clusters.json").read_text(encoding="utf-8")
    second = analyze_archive(archive_dir, analysis_dir)
    assert first["exact_clusters"] == second["exact_clusters"] == 1
    assert (analysis_dir / "clusters.json").read_text(encoding="utf-8") == clusters
    receipts = list((analysis_dir / "runs").glob("*.json"))
    assert len(receipts) == 2
