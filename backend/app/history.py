"""Local scan snapshots. No source reads or network calls; validated advice is saved separately."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys

from .saved_advice import fingerprint, validate_response

ANALYZER_VERSION = "ast-symtable-1"
RESULT_FORMAT_VERSION = 1
SCHEMA_VERSION = 4
LOCK_TIMEOUT_SECONDS = 2.0


class HistoryError(Exception):
    """A snapshot could not be saved or loaded."""


def database_path(override=None):
    configured = override if override is not None else os.environ.get("CODEPULSE_HISTORY_DB")
    if configured is not None:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise ValueError("History database override must be an absolute path.")
        return path
    local = os.environ.get("LOCALAPPDATA")
    if local and Path(local).is_absolute():
        base = Path(local)
    elif sys.platform == "win32":
        base = Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        xdg = os.environ.get("XDG_DATA_HOME", "")
        base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local" / "share"
    return base / "CodePulse-AI" / "history.sqlite3"


@contextmanager
def _connection(path, *, readonly=False, existing=False):
    if readonly:
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=LOCK_TIMEOUT_SECONDS)
    elif existing:
        connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=LOCK_TIMEOUT_SECONDS)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=LOCK_TIMEOUT_SECONDS)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        yield connection
    finally:
        connection.close()


def _schema(connection):
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, 1, 2, 3, SCHEMA_VERSION):
        raise HistoryError("Unsupported history schema version; database was not changed.")
    statements = [
        """CREATE TABLE IF NOT EXISTS scans (
            scan_id INTEGER PRIMARY KEY,
            project_name TEXT NOT NULL,
            project_path TEXT NOT NULL,
            started_at TEXT NOT NULL,
            completed_at TEXT NOT NULL,
            duration_seconds REAL CHECK(duration_seconds IS NULL OR duration_seconds >= 0),
            analyzer_version TEXT NOT NULL,
            result_format_version INTEGER NOT NULL CHECK(result_format_version >= 1),
            summary_json TEXT NOT NULL CHECK(json_valid(summary_json)),
            partial INTEGER NOT NULL CHECK(partial IN (0, 1)),
            recommendations_json TEXT NOT NULL CHECK(json_valid(recommendations_json)),
            warnings_json TEXT NOT NULL CHECK(json_valid(warnings_json)),
            limitations_json TEXT NOT NULL CHECK(json_valid(limitations_json))
        )""",
        """CREATE TABLE IF NOT EXISTS findings (
            scan_id INTEGER NOT NULL REFERENCES scans(scan_id) ON DELETE CASCADE,
            position INTEGER NOT NULL CHECK(position >= 0),
            file TEXT NOT NULL,
            line INTEGER CHECK(line IS NULL OR line >= 1),
            severity TEXT NOT NULL CHECK(severity IN ('error', 'warning', 'info')),
            issue_type TEXT NOT NULL,
            certainty TEXT NOT NULL,
            explanation TEXT NOT NULL,
            PRIMARY KEY(scan_id, position)
        )""",
        """CREATE TABLE IF NOT EXISTS skipped_files (
            scan_id INTEGER NOT NULL REFERENCES scans(scan_id) ON DELETE CASCADE,
            position INTEGER NOT NULL CHECK(position >= 0),
            file TEXT NOT NULL,
            reason TEXT NOT NULL,
            PRIMARY KEY(scan_id, position)
        )""",
        """CREATE TABLE IF NOT EXISTS ai_suggestions (
            scan_id INTEGER NOT NULL,
            finding_position INTEGER NOT NULL CHECK(finding_position >= 0),
            finding_fingerprint TEXT NOT NULL CHECK(length(finding_fingerprint) = 64),
            status TEXT NOT NULL CHECK(status = 'success'),
            generated_at TEXT NOT NULL,
            model TEXT NOT NULL,
            response_json TEXT NOT NULL CHECK(json_valid(response_json)),
            input_truncated INTEGER NOT NULL CHECK(input_truncated IN (0, 1)),
            PRIMARY KEY(scan_id, finding_position),
            FOREIGN KEY(scan_id, finding_position) REFERENCES findings(scan_id, position) ON DELETE CASCADE
        )""",      
            """CREATE TABLE IF NOT EXISTS finding_reviews (
            scan_id INTEGER NOT NULL,
            finding_position INTEGER NOT NULL CHECK(finding_position >= 0),
            status TEXT NOT NULL CHECK(status IN ('reviewed', 'fixed', 'accepted')),
            updated_at TEXT NOT NULL,
            PRIMARY KEY(scan_id, finding_position),
            FOREIGN KEY(scan_id, finding_position)
                REFERENCES findings(scan_id, position) ON DELETE CASCADE
        )""",
        "CREATE INDEX IF NOT EXISTS scans_newest ON scans(completed_at DESC, scan_id DESC)",
    ]
    for statement in statements:
        connection.execute(statement)
    connection.execute("""CREATE TABLE IF NOT EXISTS scan_id_counter (
        singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
        last_id INTEGER NOT NULL CHECK(last_id >= 0))""")
    connection.execute("INSERT OR IGNORE INTO scan_id_counter VALUES (1, 0)")
    connection.execute("UPDATE scan_id_counter SET last_id = MAX(last_id, (SELECT COALESCE(MAX(scan_id), 0) FROM scans)) WHERE singleton = 1")
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _utc(value):
    if value.utcoffset() is None:
        raise ValueError("Scan timestamps must be timezone-aware.")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def save_scan(result, *, started_at, completed_at, duration_seconds=None, db_path=None):
    """Save a completed result atomically; return metadata only after commit."""
    try:
        started, completed = _utc(started_at), _utc(completed_at)
        if completed < started:
            raise ValueError("Completion timestamp precedes scan start.")
        project = Path(result["project_path"])
        with _connection(database_path(db_path)) as connection:
            # Explicit BEGIN keeps schema creation and all records in one transaction.
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                _schema(connection)
                last_id = connection.execute("SELECT last_id FROM scan_id_counter WHERE singleton=1").fetchone()[0]
                if last_id >= 9223372036854775807:
                    raise HistoryError("Scan ID capacity reached; history was not changed.")
                scan_id = last_id + 1
                connection.execute("UPDATE scan_id_counter SET last_id=? WHERE singleton=1", (scan_id,))
                connection.execute(
                    """INSERT INTO scans
                       (scan_id, project_name, project_path, started_at, completed_at, duration_seconds,
                        analyzer_version, result_format_version, summary_json, partial,
                        recommendations_json, warnings_json, limitations_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (scan_id, project.name or str(project), str(project), started, completed, duration_seconds,
                     ANALYZER_VERSION, RESULT_FORMAT_VERSION, _json(result["summary"]),
                     int(result["summary"]["partial"]), _json(result["recommendations"]),
                     _json(result["warnings"]), _json(result["limitations"])))
                for position, finding in enumerate(result["findings"]):
                    connection.execute(
                        """INSERT INTO findings
                           (scan_id, position, file, line, severity, issue_type, certainty, explanation)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (scan_id, position, finding["file"], finding["line"], finding["severity"],
                         finding["issue_type"], finding["certainty"], finding["explanation"]))
                for position, skipped in enumerate(result["skipped_files"]):
                    connection.execute(
                        "INSERT INTO skipped_files (scan_id, position, file, reason) VALUES (?, ?, ?, ?)",
                        (scan_id, position, skipped["file"], skipped["reason"]))
        return dict(scan_id=scan_id, started_at=started, completed_at=completed,
                    duration_seconds=duration_seconds)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as exc:
        raise HistoryError("History could not be saved.") from exc


def _snapshot(connection, scan_id, *, include_ai=False, include_metadata=False):
    """Restore a snapshot inside the caller's consistent read transaction."""
    row = connection.execute(
        "SELECT * FROM scans WHERE scan_id = ?", (scan_id,)
    ).fetchone()

    if row is None:
        return None

    findings = connection.execute(
        """SELECT file, line, severity, issue_type, certainty, explanation
           FROM findings WHERE scan_id = ? ORDER BY position""",
        (scan_id,)
    ).fetchall()

    version = connection.execute("PRAGMA user_version").fetchone()[0]
    review_statuses = {}

    if version == SCHEMA_VERSION:
        review_rows = connection.execute(
            "SELECT finding_position, status FROM finding_reviews WHERE scan_id = ?",
            (scan_id,)
        ).fetchall()

        review_statuses = {
            item["finding_position"]: item["status"]
            for item in review_rows
        }

    findings = [
        dict(finding, review_status=review_statuses.get(position, "unreviewed"))
        for position, finding in enumerate(findings)
    ]

    skipped = connection.execute(
        "SELECT file, reason FROM skipped_files WHERE scan_id = ? ORDER BY position",
        (scan_id,)
    ).fetchall()

    result = dict(
        project_path=row["project_path"],
        summary=json.loads(row["summary_json"]),
        findings=findings,
        skipped_files=[dict(item) for item in skipped],
        recommendations=json.loads(row["recommendations_json"]),
        warnings=json.loads(row["warnings_json"]),
        limitations=json.loads(row["limitations_json"]),
        scan_id=row["scan_id"],
        started_at=row["started_at"],
        completed_at=row["completed_at"],
        duration_seconds=row["duration_seconds"]
    )

    if include_ai:
        result["ai_suggestions"] = _read_advice(connection, scan_id, findings)

    if include_metadata:
        result.update(
            project_name=row["project_name"],
            analyzer_version=row["analyzer_version"],
            result_format_version=row["result_format_version"]
        )

    return result


def load_scan(scan_id, *, db_path=None, include_ai=False):
    """Restore one saved snapshot without rescanning or generating AI advice."""
    try:
        path = database_path(db_path)
        if not path.is_file():
            return None
        with _connection(path, readonly=True) as connection:
            with connection:
                connection.execute("BEGIN")
                return _snapshot(connection, scan_id, include_ai=include_ai)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as exc:
        raise HistoryError("History could not be loaded.") from exc


def list_scans(*, limit=20, offset=0, db_path=None, include_summary=False):
    """Read one metadata page and its total from a consistent SQLite snapshot."""
    if not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("History limit must be between 1 and 100.")
    if not isinstance(offset, int) or not 0 <= offset <= 9223372036854775807:
        raise ValueError("History offset must be a nonnegative SQLite integer.")
    try:
        path = database_path(db_path)
        if not path.is_file():
            result = dict(scans=[], total=0, limit=limit, offset=offset)
            if include_summary:
                result["totals"] = dict(saved_scans=0, saved_findings=0)
            return result
        with _connection(path, readonly=True) as connection:
            with connection:
                connection.execute("BEGIN")
                total = connection.execute("SELECT COUNT(*) FROM scans").fetchone()[0]
                totals = None
                if include_summary:
                    count = connection.execute("SELECT COUNT(*) FROM findings").fetchone()[0]
                    totals = dict(saved_scans=total, saved_findings=count)
                rows = connection.execute(
                    """SELECT scan_id, project_name, project_path, started_at, completed_at,
                              duration_seconds, analyzer_version, result_format_version,
                              summary_json, partial
                       FROM scans ORDER BY completed_at DESC, scan_id DESC LIMIT ? OFFSET ?""",
                    (limit, offset)).fetchall()
        scans = []
        for row in rows:
            entry = dict(row)
            entry["summary"] = json.loads(entry.pop("summary_json"))
            entry["partial"] = bool(entry["partial"])
            scans.append(entry)
        result = dict(scans=scans, total=total, limit=limit, offset=offset)
        if include_summary:
            result["totals"] = totals
        return result
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        raise HistoryError("History could not be listed.") from exc


class FindingConflict(HistoryError):
    """The selected finding does not match its immutable saved identity."""


def _read_advice(connection, scan_id, findings):
    # Read-only v1 compatibility: exporting never migrates/creates a database.
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version in (0, 1):
        return []
    if version not in (2, 3, SCHEMA_VERSION):
        raise HistoryError("Unsupported history schema version.")
    records = []
    for row in connection.execute("SELECT * FROM ai_suggestions WHERE scan_id=? ORDER BY finding_position", (scan_id,)):
        item = dict(row)
        position = item["finding_position"]
        if position >= len(findings) or fingerprint(scan_id, position, dict(findings[position])) != item["finding_fingerprint"]:
            raise HistoryError("Saved advice does not match its finding.")
        response = json.loads(item.pop("response_json"))
        validate_response(response)
        if response["model"] != item["model"] or item["status"] != "success":
            raise HistoryError("Invalid saved advice record.")
        item["response"] = response
        item["input_truncated"] = bool(item["input_truncated"])
        records.append(item)
    return records


def save_suggestion(scan_id, position, expected_fingerprint, response, *, input_truncated=False, db_path=None):
    """Atomically save the latest validated success, never a failed attempt."""
    try:
        validate_response(response)
        generated_at = _utc(datetime.now(timezone.utc))
        path = database_path(db_path)
        if not path.is_file():
            raise HistoryError("Saved scan is unavailable; advice was not saved.")
        with _connection(path) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                # Verify the existing finding BEFORE migration or advice mutation.
                row = connection.execute("SELECT file,line,severity,issue_type,certainty,explanation FROM findings WHERE scan_id=? AND position=?", (scan_id, position)).fetchone()
                if row is None or fingerprint(scan_id, position, dict(row)) != expected_fingerprint:
                    raise FindingConflict("Saved finding identity does not match.")
                _schema(connection)  # Transactional v1 -> v2, no existing rows rewritten.
                connection.execute("""INSERT INTO ai_suggestions
                    (scan_id,finding_position,finding_fingerprint,status,generated_at,model,response_json,input_truncated)
                    VALUES (?,?,?,'success',?,?,?,?)
                    ON CONFLICT(scan_id,finding_position) DO UPDATE SET
                    finding_fingerprint=excluded.finding_fingerprint,status=excluded.status,
                    generated_at=excluded.generated_at,model=excluded.model,
                    response_json=excluded.response_json,input_truncated=excluded.input_truncated""",
                    (scan_id, position, expected_fingerprint, generated_at, response["model"], _json(response), int(input_truncated)))
        return dict(scan_id=scan_id, finding_position=position, finding_fingerprint=expected_fingerprint,
                    generated_at=generated_at, input_truncated=bool(input_truncated))
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as exc:
        raise HistoryError("AI advice could not be saved.") from exc

def save_review_status(scan_id, position, status, *, db_path=None):
    """Atomically save or reset the review status of one saved finding."""
    allowed_statuses = {"unreviewed", "reviewed", "fixed", "accepted"}

    if status not in allowed_statuses:
        raise ValueError("Invalid finding review status.")

    if type(scan_id) is not int or scan_id < 1:
        raise ValueError("Invalid scan ID.")

    if type(position) is not int or position < 0:
        raise ValueError("Invalid finding position.")

    try:
        path = database_path(db_path)

        if not path.is_file():
            raise HistoryError("Saved scan is unavailable.")

        updated_at = _utc(datetime.now(timezone.utc))

        with _connection(path, existing=True) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                _schema(connection)

                finding = connection.execute(
                    "SELECT 1 FROM findings WHERE scan_id = ? AND position = ?",
                    (scan_id, position)
                ).fetchone()

                if finding is None:
                    raise FindingConflict("Saved finding does not exist.")

                if status == "unreviewed":
                    connection.execute(
                        """DELETE FROM finding_reviews
                           WHERE scan_id = ? AND finding_position = ?""",
                        (scan_id, position)
                    )
                else:
                    connection.execute(
                        """INSERT INTO finding_reviews
                           (scan_id, finding_position, status, updated_at)
                           VALUES (?, ?, ?, ?)
                           ON CONFLICT(scan_id, finding_position)
                           DO UPDATE SET
                               status = excluded.status,
                               updated_at = excluded.updated_at""",
                        (scan_id, position, status, updated_at)
                    )

        return dict(
            scan_id=scan_id,
            finding_position=position,
            status=status,
            updated_at=updated_at
        )

    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        raise HistoryError("Finding review status could not be saved.") from exc
    
def delete_scans(scan_id=None, *, db_path=None):
    """Delete saved snapshots only. None means all; callers enforce confirmation.

    Migration, counter initialization and cascade deletion commit together.
    An absent database is not created. No files or auth records are touched.
    """
    if scan_id is not None and (type(scan_id) is not int or not 1 <= scan_id <= 9223372036854775807):
        raise ValueError("Invalid scan ID.")
    try:
        path = database_path(db_path)
        if not path.is_file():
            return 0
        with _connection(path, existing=True) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                _schema(connection)
                if scan_id is None:
                    cursor = connection.execute("DELETE FROM scans")
                else:
                    cursor = connection.execute("DELETE FROM scans WHERE scan_id=?", (scan_id,))
                count = cursor.rowcount
        return count
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        raise HistoryError("History could not be deleted; no changes were committed.") from exc
