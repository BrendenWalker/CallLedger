"""Private analysis of a completed M3 archive.

Review this file before running it. An authorized agent session may run it.
Pass every path yourself; there is no default archive or analysis location.

    python -m callledger.analyze --archive DIR --analysis DIR --result PATH
    python -m callledger.analyze --archive DIR --analysis DIR --review PATH --result PATH

The archive, analysis, review, and result paths must stay outside this
repository. The result JSON is aggregate counts. It does not contain UUIDs,
paths, hashes, sender values, phone numbers, or transcript text.

Analysis reads the archive. It does not mutate events, objects, or receipts.
Observed sender and spoken callbacks stay separate. Clusters are proposals
until a human review accepts them. Call history is not read.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import sqlite3
import string
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from callledger import __version__
from callledger.archive import identity_dirname
from callledger.single_export import ExportWriteError, _outside_repo, _repo_root

_ARCHIVE_SCHEMA = "1"
_SCHEMA_VERSION = "1"
_MAX_TRANSCRIPT_BYTES = 1_048_576
_MAX_REVIEW_BYTES = 1_048_576
_NEAR_DUPLICATE_RATIO = 0.92
_READ_FAILED = "Analysis failed. Archive could not be read."
_SCHEMA_FAILED = "Unsupported archive or analysis."
_WRITE_FAILED = "Analysis failed. Output could not be written outside the repository."
_REVIEW_FAILED = "Analysis failed. Review file could not be applied."
_NANP = re.compile(
    r"(?<!\d)(?:\+?1[\s.\-]?)?(?:\(?[2-9]\d{2}\)?[\s.\-]?)[2-9]\d{2}[\s.\-]?\d{4}(?!\d)"
)
_DIGITISH = re.compile(r"(?<!\d)\+?\d[\d\s.\-()]{5,}\d(?!\d)")
_IDENTITY_SEP = "\n"
_MEDIA_ROLES = frozenset({"media_mov", "media_amr"})
_REVIEW_DECISIONS = frozenset({"accept", "reject", "split", "unreviewed"})


class AnalyzeReadError(Exception):
    """The archive could not be read."""

    def __init__(self) -> None:
        super().__init__(_READ_FAILED)


class AnalyzeSchemaError(Exception):
    """The archive or analysis schema is unsupported."""

    def __init__(self) -> None:
        super().__init__(_SCHEMA_FAILED)


class AnalyzeWriteError(Exception):
    """The private analysis could not be written outside the repository."""

    def __init__(self) -> None:
        super().__init__(_WRITE_FAILED)


class AnalyzeReviewError(Exception):
    """The review file is malformed or names an unknown cluster."""

    def __init__(self) -> None:
        super().__init__(_REVIEW_FAILED)


def analyze_archive(
    archive_dir: Path,
    analysis_dir: Path,
    review_path: Path | None = None,
) -> dict[str, object]:
    """Analyze one archive and return a sanitized result."""
    archive_root = _existing_dir(archive_dir, AnalyzeReadError)
    events, media_hashes = _load_archive(archive_root)
    destination = _open_analysis(analysis_dir)
    previous_review = _load_existing_review(destination)
    findings = [_analyze_event(archive_root, event, media_hashes) for event in events]
    clusters = _cluster_scripts(findings)
    _attach_cluster_labels(findings, clusters)
    review = _resolve_review(destination, clusters, previous_review, review_path)
    _apply_review_labels(findings, clusters, review)
    run_id = str(uuid.uuid4())
    started_at = datetime.now(UTC).isoformat()
    review_applied = review_path is not None
    _write_analysis(destination, findings, clusters, review, run_id, started_at, review_applied)
    return _sanitized_result(findings, clusters, review, review_applied)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze a private voicemail archive.")
    parser.add_argument("--archive", required=True, help="Completed M3 archive directory")
    parser.add_argument("--analysis", required=True, help="Private analysis directory")
    parser.add_argument("--review", help="Human review JSON outside the repository")
    parser.add_argument(
        "--result", required=True, help="Sanitized result JSON outside the repository"
    )
    args = parser.parse_args(argv)
    try:
        result = analyze_archive(
            Path(args.archive),
            Path(args.analysis),
            None if args.review is None else Path(args.review),
        )
        _write_result(Path(args.result), result)
    except AnalyzeSchemaError:
        print(_SCHEMA_FAILED, file=sys.stderr)
        return 2
    except AnalyzeReviewError:
        print(_REVIEW_FAILED, file=sys.stderr)
        return 1
    except AnalyzeReadError:
        print(_READ_FAILED, file=sys.stderr)
        return 1
    except (AnalyzeWriteError, ExportWriteError):
        print(_WRITE_FAILED, file=sys.stderr)
        return 1
    print("Wrote result.")
    return 0 if result["status"] == "ok" else 1


def extract_numbers(text: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Return spoken NANP callbacks and leftover unparsed digit spans."""
    spoken: list[dict[str, str]] = []
    occupied: list[tuple[int, int]] = []
    for match in _NANP.finditer(text):
        digits = _nanp_digits(match.group(0))
        if digits is None:
            continue
        spoken.append({"digits": digits, "kind": "spoken_callback", "raw": match.group(0)})
        occupied.append((match.start(), match.end()))
    unparsed: list[dict[str, str]] = []
    for match in _DIGITISH.finditer(text):
        if _overlaps(match.start(), match.end(), occupied):
            continue
        digits = re.sub(r"\D", "", match.group(0))
        if len(digits) < 7:
            continue
        unparsed.append({"digits": digits, "kind": "unparsed_number", "raw": match.group(0)})
    return spoken, unparsed


def normalize_script(text: str) -> str:
    """Normalize transcript text for comparison only."""
    collapsed = " ".join(text.casefold().split())
    return collapsed.strip(string.punctuation + " ")


def _analyze_event(
    archive_root: Path,
    event: dict[str, object],
    media_hashes: dict[tuple[str, int, str], set[str]],
) -> dict[str, object]:
    key = (
        str(event["record_uuid"]),
        int(event["message"]),
        str(event["created_key"]),
    )
    labels = ["call_history_not_used"]
    sender = event["sender"] if isinstance(event["sender"], str) and event["sender"] else None
    sender_digits = re.sub(r"\D", "", sender) if sender is not None else ""
    if sender is None:
        labels.append("sender_absent")
    transcript_status = (
        event["transcript_status"] if isinstance(event["transcript_status"], str) else None
    )
    kind = event["kind"] if isinstance(event["kind"], str) else "unknown"
    text = None
    spoken: list[dict[str, str]] = []
    unparsed: list[dict[str, str]] = []
    if kind == "tombstone":
        labels.append("tombstone_no_media")
    if transcript_status == "failed":
        labels.append("transcript_failed")
    elif transcript_status == "decoded":
        text = _read_transcript(archive_root, str(event["identity_dir"]))
        if text is None:
            labels.append("transcript_failed")
        else:
            labels.append("apple_transcript_machine_generated")
            spoken, unparsed = extract_numbers(text)
    else:
        labels.append("transcript_absent")
    if unparsed:
        labels.append("callback_unparsed")
    hashes = media_hashes.get(key, set())
    return {
        "callbacks": spoken,
        "cluster_id": None,
        "cluster_kind": None,
        "created_key": key[2],
        "identical_audio": False,
        "identity_dir": str(event["identity_dir"]),
        "kind": kind,
        "labels": labels,
        "media_hashes": sorted(hashes),
        "message": key[1],
        "normalized": None if text is None or kind == "tombstone" else normalize_script(text),
        "observed_sender": sender,
        "observed_sender_digits": sender_digits or None,
        "record_uuid": key[0],
        "campaign_label": None,
        "campaign_status": "none",
        "review_decision": None,
        "transcript_status": transcript_status,
        "unparsed": unparsed,
    }


def _cluster_scripts(findings: list[dict[str, object]]) -> list[dict[str, object]]:
    _mark_identical_audio(findings)
    eligible = [
        item
        for item in findings
        if item["kind"] != "tombstone"
        and isinstance(item["normalized"], str)
        and item["normalized"]
    ]
    exact_groups: dict[str, list[dict[str, object]]] = {}
    for item in eligible:
        exact_groups.setdefault(str(item["normalized"]), []).append(item)
    representatives = [
        {"members": members, "normalized": normalized}
        for normalized, members in exact_groups.items()
    ]
    # ponytail: O(n^2) SequenceMatcher over unique scripts; fine at one-device
    # voicemail scale. Upgrade to blocking or minhash if unique scripts exceed
    # a few thousand.
    parent = list(range(len(representatives)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left in range(len(representatives)):
        for right in range(left + 1, len(representatives)):
            ratio = difflib.SequenceMatcher(
                None,
                str(representatives[left]["normalized"]),
                str(representatives[right]["normalized"]),
            ).ratio()
            if ratio >= _NEAR_DUPLICATE_RATIO:
                parent[find(right)] = find(left)
    merged: dict[int, list[int]] = {}
    for index in range(len(representatives)):
        merged.setdefault(find(index), []).append(index)
    clusters: list[dict[str, object]] = []
    for members_idx in merged.values():
        members: list[dict[str, object]] = []
        norms: set[str] = set()
        for index in members_idx:
            group = representatives[index]
            norms.add(str(group["normalized"]))
            members.extend(group["members"])  # type: ignore[arg-type]
        if len(members) < 2:
            continue
        kind = "exact_script" if len(norms) == 1 else "candidate_script"
        identities = sorted(_identity_token(item) for item in members)
        cluster_id = hashlib.sha256(_IDENTITY_SEP.join(identities).encode("utf-8")).hexdigest()
        clusters.append(
            {
                "campaign_label": None,
                "cluster_id": cluster_id,
                "kind": kind,
                "member_count": len(members),
                "members": [
                    {
                        "created_key": item["created_key"],
                        "identity_dir": item["identity_dir"],
                        "message": item["message"],
                        "record_uuid": item["record_uuid"],
                    }
                    for item in members
                ],
                "review_decision": "unreviewed",
                "stale": False,
            }
        )
        for item in members:
            item["cluster_id"] = cluster_id
            item["cluster_kind"] = kind
    clusters.sort(key=lambda item: str(item["cluster_id"]))
    return clusters


def _attach_cluster_labels(
    findings: list[dict[str, object]], clusters: list[dict[str, object]]
) -> None:
    kinds = {str(cluster["cluster_id"]): str(cluster["kind"]) for cluster in clusters}
    for item in findings:
        labels = item["labels"]
        if not isinstance(labels, list):
            continue
        cluster_id = item["cluster_id"]
        if isinstance(cluster_id, str):
            labels.append("cluster_unreviewed")
            if kinds.get(cluster_id) == "candidate_script":
                labels.append("cluster_candidate")
            item["campaign_status"] = "inferred"
        if item["identical_audio"]:
            labels.append("identical_audio_distinct_events")
        item["labels"] = sorted({str(label) for label in labels})


def _mark_identical_audio(findings: list[dict[str, object]]) -> None:
    owners: dict[str, list[dict[str, object]]] = {}
    for item in findings:
        hashes = item["media_hashes"]
        if not isinstance(hashes, list):
            continue
        for digest in hashes:
            if isinstance(digest, str):
                owners.setdefault(digest, []).append(item)
    for group in owners.values():
        identities = {_identity_token(item) for item in group}
        if len(identities) < 2:
            continue
        for item in group:
            item["identical_audio"] = True


def _resolve_review(
    analysis_root: Path,
    clusters: list[dict[str, object]],
    previous: dict[str, object] | None,
    review_path: Path | None,
) -> dict[str, object]:
    incoming = _load_review_file(review_path) if review_path is not None else previous
    known = {str(cluster["cluster_id"]): cluster for cluster in clusters}
    decisions: dict[str, dict[str, object]] = {}
    if incoming is not None:
        rows = incoming.get("clusters")
        if not isinstance(rows, list):
            raise AnalyzeReviewError
        for row in rows:
            parsed = _parse_review_row(row)
            cluster_id = str(parsed["cluster_id"])
            if review_path is not None and cluster_id not in known:
                raise AnalyzeReviewError
            decisions[cluster_id] = parsed
    stale_ids: set[str] = set()
    if previous is not None and review_path is None:
        previous_rows = previous.get("clusters")
        if isinstance(previous_rows, list):
            previous_ids = {
                str(row.get("cluster_id"))
                for row in previous_rows
                if isinstance(row, dict) and isinstance(row.get("cluster_id"), str)
            }
            current_ids = set(known)
            if previous_ids != current_ids:
                stale_ids = previous_ids | current_ids
    review_clusters = []
    for cluster in clusters:
        cluster_id = str(cluster["cluster_id"])
        prior = decisions.get(cluster_id)
        decision = "unreviewed"
        label = None
        notes = None
        stale = cluster_id in stale_ids
        if prior is not None and not stale:
            decision = str(prior["decision"])
            label = prior.get("campaign_label")
            notes = prior.get("notes")
        if stale:
            decision = "unreviewed"
            label = None
        cluster["review_decision"] = decision
        cluster["campaign_label"] = label if isinstance(label, str) else None
        cluster["stale"] = stale
        review_clusters.append(
            {
                "campaign_label": cluster["campaign_label"],
                "cluster_id": cluster_id,
                "decision": decision,
                "notes": notes if isinstance(notes, str) else None,
                "stale": stale,
            }
        )
    if previous is not None:
        previous_rows = previous.get("clusters")
        if isinstance(previous_rows, list):
            for row in previous_rows:
                if not isinstance(row, dict) or not isinstance(row.get("cluster_id"), str):
                    continue
                cluster_id = str(row["cluster_id"])
                if cluster_id in known:
                    continue
                review_clusters.append(
                    {
                        "campaign_label": None,
                        "cluster_id": cluster_id,
                        "decision": "unreviewed",
                        "notes": None,
                        "stale": True,
                    }
                )
    return {"clusters": review_clusters}


def _apply_review_labels(
    findings: list[dict[str, object]],
    clusters: list[dict[str, object]],
    review: dict[str, object],
) -> None:
    by_id = {
        str(row["cluster_id"]): row
        for row in review.get("clusters", [])
        if isinstance(row, dict) and isinstance(row.get("cluster_id"), str)
    }
    cluster_kinds = {str(cluster["cluster_id"]): str(cluster["kind"]) for cluster in clusters}
    for item in findings:
        cluster_id = item["cluster_id"]
        if not isinstance(cluster_id, str):
            continue
        row = by_id.get(cluster_id, {})
        decision = row.get("decision") if isinstance(row.get("decision"), str) else "unreviewed"
        stale = bool(row.get("stale"))
        item["review_decision"] = decision
        labels = [label for label in item["labels"] if isinstance(label, str)]
        if stale or decision == "unreviewed":
            item["campaign_status"] = "inferred"
            item["campaign_label"] = None
            if "cluster_unreviewed" not in labels:
                labels.append("cluster_unreviewed")
        else:
            labels = [label for label in labels if label != "cluster_unreviewed"]
            if decision == "accept":
                item["campaign_status"] = "accepted"
                label = row.get("campaign_label")
                item["campaign_label"] = label if isinstance(label, str) else None
            elif decision == "reject":
                item["campaign_status"] = "rejected"
                item["campaign_label"] = None
            else:
                item["campaign_status"] = "split"
                item["campaign_label"] = None
        if (
            cluster_kinds.get(cluster_id) == "candidate_script"
            and "cluster_candidate" not in labels
        ):
            labels.append("cluster_candidate")
        item["labels"] = sorted(set(labels))


def _load_archive(
    archive_root: Path,
) -> tuple[list[dict[str, object]], dict[tuple[str, int, str], set[str]]]:
    sqlite_path = archive_root / "archive.sqlite"
    if sqlite_path.is_symlink() or not sqlite_path.is_file():
        raise AnalyzeReadError
    connection = _connect_readonly(sqlite_path)
    try:
        row = connection.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if row is None or row[0] != _ARCHIVE_SCHEMA:
            raise AnalyzeSchemaError
        events = []
        for item in connection.execute("SELECT * FROM events"):
            record_uuid = item["record_uuid"]
            message = item["message"]
            created_key = item["created_key"]
            identity_dir = item["identity_dir"]
            if (
                not isinstance(record_uuid, str)
                or isinstance(message, bool)
                or not isinstance(message, int)
                or not isinstance(created_key, str)
                or not isinstance(identity_dir, str)
            ):
                raise AnalyzeSchemaError
            expected = identity_dirname(record_uuid, message, created_key)
            if identity_dir != expected:
                raise AnalyzeSchemaError
            events.append(
                {
                    "created_key": created_key,
                    "identity_dir": identity_dir,
                    "kind": item["kind"],
                    "message": message,
                    "record_uuid": record_uuid,
                    "sender": item["sender"],
                    "transcript_status": item["transcript_status"],
                }
            )
        media_hashes: dict[tuple[str, int, str], set[str]] = {}
        for item in connection.execute("SELECT * FROM event_objects"):
            role = item["role"]
            digest = item["sha256"]
            if role not in _MEDIA_ROLES or not isinstance(digest, str):
                continue
            key = (str(item["record_uuid"]), int(item["message"]), str(item["created_key"]))
            media_hashes.setdefault(key, set()).add(digest)
    except AnalyzeSchemaError:
        raise
    except sqlite3.Error:
        raise AnalyzeSchemaError from None
    finally:
        connection.close()
    events.sort(
        key=lambda item: (str(item["record_uuid"]), int(item["message"]), str(item["created_key"]))
    )
    return events, media_hashes


def _read_transcript(archive_root: Path, identity_dir: str) -> str | None:
    if not re.fullmatch(r"[0-9a-f]{64}", identity_dir):
        raise AnalyzeSchemaError
    event_dir = _confined(archive_root, "events", identity_dir)
    path = event_dir / "transcript.txt"
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > _MAX_TRANSCRIPT_BYTES:
            raise AnalyzeReadError
        return path.read_text(encoding="utf-8")
    except AnalyzeReadError:
        raise
    except (OSError, UnicodeError):
        raise AnalyzeReadError from None


def _open_analysis(analysis_dir: Path) -> Path:
    try:
        expanded = analysis_dir.expanduser()
        if expanded.exists() and expanded.is_symlink():
            raise AnalyzeWriteError
        resolved = _outside_repo(analysis_dir)
    except ExportWriteError:
        raise AnalyzeWriteError from None
    if resolved.exists():
        if resolved.is_symlink() or not resolved.is_dir():
            raise AnalyzeWriteError
        sqlite_path = resolved / "analysis.sqlite"
        if sqlite_path.exists():
            _require_analysis_schema(sqlite_path)
            for name in ("events", "runs"):
                _mkdir_private(resolved / name)
            return resolved
        if any(resolved.iterdir()):
            raise AnalyzeWriteError
    else:
        try:
            resolved.mkdir(mode=0o700, parents=False)
            os.chmod(resolved, 0o700)
        except OSError:
            raise AnalyzeWriteError from None
    for name in ("events", "runs"):
        _mkdir_private(resolved / name)
    _init_analysis(resolved / "analysis.sqlite")
    return resolved


def _init_analysis(sqlite_path: Path) -> None:
    connection = sqlite3.connect(sqlite_path)
    try:
        connection.executescript(
            """
            CREATE TABLE meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL,
                tool_version TEXT NOT NULL,
                events_seen INTEGER,
                review_applied INTEGER
            );
            CREATE TABLE findings (
                record_uuid TEXT NOT NULL,
                message INTEGER NOT NULL,
                created_key TEXT NOT NULL,
                identity_dir TEXT NOT NULL,
                observed_sender TEXT,
                observed_sender_digits TEXT,
                transcript_status TEXT,
                cluster_id TEXT,
                cluster_kind TEXT,
                campaign_status TEXT,
                campaign_label TEXT,
                review_decision TEXT,
                labels TEXT NOT NULL,
                PRIMARY KEY (record_uuid, message, created_key)
            );
            CREATE TABLE callbacks (
                record_uuid TEXT NOT NULL,
                message INTEGER NOT NULL,
                created_key TEXT NOT NULL,
                kind TEXT NOT NULL,
                raw TEXT NOT NULL,
                digits TEXT NOT NULL
            );
            CREATE TABLE clusters (
                cluster_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                member_count INTEGER NOT NULL,
                review_decision TEXT NOT NULL,
                campaign_label TEXT,
                stale INTEGER NOT NULL
            );
            """
        )
        connection.execute(
            "INSERT INTO meta(key, value) VALUES ('schema_version', ?)",
            (_SCHEMA_VERSION,),
        )
        connection.commit()
    except sqlite3.Error:
        raise AnalyzeWriteError from None
    finally:
        connection.close()
    try:
        os.chmod(sqlite_path, 0o600)
    except OSError:
        raise AnalyzeWriteError from None


def _require_analysis_schema(sqlite_path: Path) -> None:
    if sqlite_path.is_symlink() or not sqlite_path.is_file():
        raise AnalyzeWriteError
    connection = _connect_readonly(sqlite_path)
    try:
        row = connection.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.Error:
        raise AnalyzeSchemaError from None
    finally:
        connection.close()
    if row is None or row[0] != _SCHEMA_VERSION:
        raise AnalyzeSchemaError


def _write_analysis(
    analysis_root: Path,
    findings: list[dict[str, object]],
    clusters: list[dict[str, object]],
    review: dict[str, object],
    run_id: str,
    started_at: str,
    review_applied: bool,
) -> None:
    sqlite_path = analysis_root / "analysis.sqlite"
    connection = sqlite3.connect(sqlite_path)
    try:
        connection.execute("DELETE FROM findings")
        connection.execute("DELETE FROM callbacks")
        connection.execute("DELETE FROM clusters")
        for item in findings:
            connection.execute(
                """
                INSERT INTO findings(
                    record_uuid, message, created_key, identity_dir, observed_sender,
                    observed_sender_digits, transcript_status, cluster_id, cluster_kind,
                    campaign_status, campaign_label, review_decision, labels
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["record_uuid"],
                    item["message"],
                    item["created_key"],
                    item["identity_dir"],
                    item["observed_sender"],
                    item["observed_sender_digits"],
                    item["transcript_status"],
                    item["cluster_id"],
                    item["cluster_kind"],
                    item["campaign_status"],
                    item["campaign_label"],
                    item["review_decision"],
                    json.dumps(item["labels"], sort_keys=True),
                ),
            )
            for group in (item["callbacks"], item["unparsed"]):
                if not isinstance(group, list):
                    continue
                for callback in group:
                    if not isinstance(callback, dict):
                        continue
                    connection.execute(
                        """
                        INSERT INTO callbacks(
                            record_uuid, message, created_key, kind, raw, digits
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            item["record_uuid"],
                            item["message"],
                            item["created_key"],
                            callback["kind"],
                            callback["raw"],
                            callback["digits"],
                        ),
                    )
            payload = {
                "callbacks": item["callbacks"],
                "campaign_label": item["campaign_label"],
                "campaign_status": item["campaign_status"],
                "cluster_id": item["cluster_id"],
                "cluster_kind": item["cluster_kind"],
                "created_key": item["created_key"],
                "identity_dir": item["identity_dir"],
                "kind": item["kind"],
                "labels": item["labels"],
                "media_hashes": item["media_hashes"],
                "message": item["message"],
                "observed_sender": item["observed_sender"],
                "observed_sender_digits": item["observed_sender_digits"],
                "record_uuid": item["record_uuid"],
                "review_decision": item["review_decision"],
                "transcript_status": item["transcript_status"],
                "unparsed": item["unparsed"],
            }
            _write_json(analysis_root / "events" / f"{item['identity_dir']}.json", payload)
        for cluster in clusters:
            connection.execute(
                """
                INSERT INTO clusters(
                    cluster_id, kind, member_count, review_decision, campaign_label, stale
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    cluster["cluster_id"],
                    cluster["kind"],
                    cluster["member_count"],
                    cluster["review_decision"],
                    cluster["campaign_label"],
                    1 if cluster["stale"] else 0,
                ),
            )
        connection.execute(
            """
            INSERT INTO runs(run_id, started_at, tool_version, events_seen, review_applied)
            VALUES (?, ?, ?, ?, ?)
            """,
            (run_id, started_at, __version__, len(findings), 1 if review_applied else 0),
        )
        connection.commit()
    except sqlite3.Error:
        raise AnalyzeWriteError from None
    finally:
        connection.close()
    _write_json(
        analysis_root / "clusters.json",
        {
            "clusters": [
                {
                    "campaign_label": cluster["campaign_label"],
                    "cluster_id": cluster["cluster_id"],
                    "kind": cluster["kind"],
                    "member_count": cluster["member_count"],
                    "members": cluster["members"],
                    "review_decision": cluster["review_decision"],
                    "stale": cluster["stale"],
                }
                for cluster in clusters
            ],
            "near_duplicate_ratio": _NEAR_DUPLICATE_RATIO,
        },
    )
    _write_json(analysis_root / "review.json", review)
    _write_json(
        analysis_root / "runs" / f"{run_id}.json",
        {
            "events_seen": len(findings),
            "run_id": run_id,
            "started_at": started_at,
            "tool_version": __version__,
        },
        exclusive=True,
    )


def _sanitized_result(
    findings: list[dict[str, object]],
    clusters: list[dict[str, object]],
    review: dict[str, object],
    review_applied: bool,
) -> dict[str, object]:
    label_counts: dict[str, int] = {}
    spoken = 0
    unparsed = 0
    sender_present = 0
    transcripts_used = 0
    for item in findings:
        labels = item["labels"] if isinstance(item["labels"], list) else []
        for label in labels:
            if isinstance(label, str):
                label_counts[label] = label_counts.get(label, 0) + 1
        callbacks = item["callbacks"] if isinstance(item["callbacks"], list) else []
        leftover = item["unparsed"] if isinstance(item["unparsed"], list) else []
        spoken += len(callbacks)
        unparsed += len(leftover)
        if item["observed_sender"] is not None:
            sender_present += 1
        if "apple_transcript_machine_generated" in labels:
            transcripts_used += 1
    review_rows = review.get("clusters") if isinstance(review.get("clusters"), list) else []
    unreviewed = 0
    stale = 0
    for row in review_rows:
        if not isinstance(row, dict):
            continue
        if row.get("stale"):
            stale += 1
        elif row.get("decision") == "unreviewed" and any(
            str(cluster["cluster_id"]) == str(row.get("cluster_id")) for cluster in clusters
        ):
            unreviewed += 1
    return {
        "candidate_clusters": sum(
            1 for cluster in clusters if cluster["kind"] == "candidate_script"
        ),
        "events_seen": len(findings),
        "exact_clusters": sum(1 for cluster in clusters if cluster["kind"] == "exact_script"),
        "observed_sender_absent": len(findings) - sender_present,
        "observed_sender_present": sender_present,
        "review_applied": review_applied,
        "spoken_callbacks": spoken,
        "stale_reviews": stale,
        "status": "ok",
        "tool_version": __version__,
        "transcripts_used": transcripts_used,
        "uncertainty_labels": dict(sorted(label_counts.items())),
        "unparsed_numbers": unparsed,
        "unreviewed_clusters": unreviewed,
    }


def _load_existing_review(analysis_root: Path) -> dict[str, object] | None:
    path = analysis_root / "review.json"
    if not path.exists():
        return None
    return _read_review_path(path)


def _load_review_file(review_path: Path) -> dict[str, object]:
    try:
        resolved = _outside_repo(review_path)
    except ExportWriteError:
        raise AnalyzeWriteError from None
    return _read_review_path(resolved)


def _read_review_path(path: Path) -> dict[str, object]:
    try:
        if path.is_symlink() or not path.is_file():
            raise AnalyzeReviewError
        if path.stat().st_size > _MAX_REVIEW_BYTES:
            raise AnalyzeReviewError
        payload = json.loads(path.read_text(encoding="utf-8"))
    except AnalyzeReviewError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise AnalyzeReviewError from None
    if not isinstance(payload, dict):
        raise AnalyzeReviewError
    return payload


def _parse_review_row(row: object) -> dict[str, object]:
    if not isinstance(row, dict):
        raise AnalyzeReviewError
    cluster_id = row.get("cluster_id")
    decision = row.get("decision")
    label = row.get("campaign_label")
    notes = row.get("notes")
    if not isinstance(cluster_id, str) or not re.fullmatch(r"[0-9a-f]{64}", cluster_id):
        raise AnalyzeReviewError
    if decision not in _REVIEW_DECISIONS:
        raise AnalyzeReviewError
    if label is not None and not isinstance(label, str):
        raise AnalyzeReviewError
    if notes is not None and not isinstance(notes, str):
        raise AnalyzeReviewError
    return {
        "campaign_label": label,
        "cluster_id": cluster_id,
        "decision": decision,
        "notes": notes,
    }


def _write_result(path: Path, payload: dict[str, object]) -> None:
    try:
        expanded = path.expanduser()
        if expanded.exists() and expanded.is_symlink():
            raise AnalyzeWriteError
        resolved = _outside_repo(path)
    except ExportWriteError:
        raise AnalyzeWriteError from None
    if resolved.exists():
        raise AnalyzeWriteError
    _write_json(resolved, payload, exclusive=True)


def _existing_dir(path: Path, error: type[Exception]) -> Path:
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        raise error() from None
    root = _repo_root()
    if root is not None and (resolved == root or root in resolved.parents):
        raise AnalyzeWriteError
    if resolved.is_symlink() or not resolved.is_dir():
        raise error()
    return resolved


def _confined(root: Path, *parts: str) -> Path:
    try:
        base = root.resolve()
        candidate = base.joinpath(*parts)
        if candidate.is_symlink():
            raise AnalyzeReadError
        resolved = candidate.resolve()
    except AnalyzeReadError:
        raise
    except OSError:
        raise AnalyzeReadError from None
    if resolved != base and base not in resolved.parents:
        raise AnalyzeReadError
    return resolved


def _connect_readonly(sqlite_path: Path) -> sqlite3.Connection:
    try:
        connection = sqlite3.connect(f"{sqlite_path.resolve().as_uri()}?mode=ro", uri=True)
        connection.execute("PRAGMA query_only=ON")
        connection.row_factory = sqlite3.Row
        return connection
    except sqlite3.Error:
        raise AnalyzeReadError from None


def _mkdir_private(path: Path) -> None:
    try:
        path.mkdir(mode=0o700, parents=False, exist_ok=True)
        os.chmod(path, 0o700)
    except OSError:
        raise AnalyzeWriteError from None


def _write_json(path: Path, payload: dict[str, object], exclusive: bool = False) -> None:
    encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    try:
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(encoded.encode("utf-8"))
        os.chmod(path, 0o600)
    except OSError:
        raise AnalyzeWriteError from None


def _nanp_digits(raw: str) -> str | None:
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return None
    return digits


def _overlaps(start: int, end: int, occupied: list[tuple[int, int]]) -> bool:
    return any(start < other_end and end > other_start for other_start, other_end in occupied)


def _identity_token(item: dict[str, object]) -> str:
    return _IDENTITY_SEP.join(
        (str(item["record_uuid"]), str(item["message"]), str(item["created_key"]))
    )


if __name__ == "__main__":
    raise SystemExit(main())
