"""Stage 1 snapshots: all databases and source fixtures are temporary."""
from copy import deepcopy
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib import request, error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import history, main
from auth_support import authenticated_headers
from app.risk_scoring import attach_risk
import uvicorn

START = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
END = START + timedelta(seconds=1)


def fixture(project):
    return dict(project_path=str(project),
                summary=dict(python_files_scanned=2, total_lines_scanned=8, issues_detected=2,
                             severity=dict(error=0, warning=1, info=1), skipped_files=2, partial=True),
                findings=[dict(file="z_\u4fee\u590d.py", line=7, severity="info", issue_type="todo", certainty="observation", explanation="TODO: \u4fee\u590d caf\u00e9"),
                          dict(file="a.py", line=None, severity="warning", issue_type="unused_import", certainty="heuristic", explanation="Review 'os'; don't remove blindly.")],
                skipped_files=[dict(file="z.py", reason="Unreadable \u03b1"), dict(file="a.py", reason="Too large")],
                recommendations=["Review \u03b2"], warnings=["Partial coverage"], limitations=["Heuristic analysis"])


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="codepulse-history-test-")
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "local" / "history.sqlite3"
        self.result = fixture(Path(self.temp.name) / "example")

    def save(self, result=None, **kwargs):
        return history.save_scan(self.result if result is None else result,
                                 started_at=START, completed_at=END, duration_seconds=1.0,
                                 db_path=self.db, **kwargs)

    def test_roundtrip_unicode_original_order_and_no_mutation(self):
        original = deepcopy(self.result)
        self.assertTrue(any(ord(c) > 127 for c in original["findings"][0]["explanation"]))
        self.assertTrue(any(ord(c) > 127 for c in original["findings"][0]["file"]))
        metadata = self.save()
        self.assertEqual(history.load_scan(metadata["scan_id"], db_path=self.db), dict(original, **metadata))
        self.assertEqual(self.result, original)
        self.assertEqual(metadata["started_at"], "2026-01-02T03:04:05.000000+00:00")
        with closing(sqlite3.connect(self.db)) as connection, connection:
            row = connection.execute("SELECT project_name, analyzer_version, result_format_version, partial FROM scans").fetchone()
            self.assertEqual(row, ("example", history.ANALYZER_VERSION, history.RESULT_FORMAT_VERSION, 1))
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], history.SCHEMA_VERSION)

    def test_new_process_can_reload(self):
        metadata = self.save()
        script = "import json,sys; from app.history import load_scan; print(json.dumps(load_scan(int(sys.argv[2]),db_path=sys.argv[1])))"
        completed = subprocess.run([sys.executable, "-B", "-c", script, str(self.db), str(metadata["scan_id"])],
                                   cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(completed.stdout), dict(self.result, **metadata))

    def test_empty_and_partial_snapshots(self):
        empty = deepcopy(self.result)
        empty.update(findings=[], skipped_files=[], warnings=[])
        empty["summary"] = dict(python_files_scanned=0, total_lines_scanned=0, issues_detected=0,
                                severity=dict(error=0, warning=0, info=0), skipped_files=0, partial=False)
        for snapshot in [empty, self.result]:
            with self.subTest(partial=snapshot["summary"]["partial"]):
                metadata = self.save(snapshot)
                self.assertEqual(history.load_scan(metadata["scan_id"], db_path=self.db), dict(snapshot, **metadata))

    def test_foreign_keys_constraints_and_index(self):
        metadata = self.save()
        with history._connection(self.db) as connection:
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone()[0], 2000)
            self.assertIn("scans_newest", [r[1] for r in connection.execute("PRAGMA index_list(scans)")])
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("INSERT INTO skipped_files VALUES (?, ?, ?, ?)", (99999, 0, "a.py", "reason"))
            connection.rollback()
            with connection:
                connection.execute("DELETE FROM scans WHERE scan_id = ?", (metadata["scan_id"],))
            self.assertEqual(connection.execute("SELECT count(*) FROM findings").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM skipped_files").fetchone()[0], 0)

    def test_failure_rolls_back_all_rows_preserving_previous_scan(self):
        first = self.save()
        broken = deepcopy(self.result)
        broken["skipped_files"][1]["reason"] = None
        with self.assertRaises(history.HistoryError):
            self.save(broken)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            self.assertEqual([connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                              for table in ["scans", "findings", "skipped_files"]], [1, 2, 2])
        self.assertEqual(history.load_scan(first["scan_id"], db_path=self.db), dict(self.result, **first))

    def test_failure_on_first_save_rolls_back_schema_and_snapshot(self):
        broken = deepcopy(self.result)
        broken["findings"][1]["severity"] = "invalid"
        with self.assertRaises(history.HistoryError):
            self.save(broken)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [])
        # A later valid save succeeds after the failed initialization.
        self.assertIsNotNone(self.save()["scan_id"])

    def test_unknown_scan_and_read_does_not_create_database(self):
        self.assertIsNone(history.load_scan(123, db_path=self.db))
        self.assertFalse(self.db.exists())
        self.save()
        self.assertIsNone(history.load_scan(99999, db_path=self.db))

    def test_storage_failure_and_bounded_lock_wait(self):
        with patch.object(history.sqlite3, "connect", side_effect=sqlite3.OperationalError("denied")):
            with self.assertRaises(history.HistoryError):
                self.save()
        self.save()
        blocker = sqlite3.connect(self.db)
        try:
            blocker.execute("BEGIN IMMEDIATE")
            started = time.monotonic()
            with patch.object(history, "LOCK_TIMEOUT_SECONDS", .05), self.assertRaises(history.HistoryError):
                self.save()
            self.assertLess(time.monotonic() - started, 2.0)
        finally:
            blocker.rollback()
            blocker.close()

    def test_unsupported_schema_not_overwritten(self):
        self.save()
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("PRAGMA user_version = 999")
        with self.assertRaises(history.HistoryError):
            self.save()
        with closing(sqlite3.connect(self.db)) as connection, connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 999)
            self.assertEqual(connection.execute("SELECT count(*) FROM scans").fetchone()[0], 1)

    def test_timezone_validation_and_conversion(self):
        with self.assertRaises(history.HistoryError):
            history.save_scan(self.result, started_at=START.replace(tzinfo=None), completed_at=END, db_path=self.db)
        self.assertFalse(self.db.exists())
        offset = timezone(timedelta(hours=5, minutes=30))
        metadata = history.save_scan(self.result, started_at=START.astimezone(offset), completed_at=END.astimezone(offset), db_path=self.db)
        self.assertEqual(metadata["started_at"], "2026-01-02T03:04:05.000000+00:00")

    def test_path_selection_without_opening_real_database(self):
        with patch.dict(os.environ, {"LOCALAPPDATA":str(Path(self.temp.name)/"localapp")}, clear=True):
            self.assertEqual(history.database_path(), Path(self.temp.name)/"localapp/CodePulse-AI/history.sqlite3")
        with patch.dict(os.environ, {"CODEPULSE_HISTORY_DB":str(self.db)}, clear=True):
            self.assertEqual(history.database_path(), self.db)
            self.assertEqual(history.database_path(self.db.with_name("explicit.sqlite3")), self.db.with_name("explicit.sqlite3"))
        for platform, suffix in [("win32", "AppData/Local"), ("darwin", "Library/Application Support"), ("linux", ".local/share")]:
            with self.subTest(platform=platform), patch.dict(os.environ, {}, clear=True), patch.object(history.sys, "platform", platform), patch.object(Path, "home", return_value=Path(self.temp.name)):
                self.assertEqual(history.database_path(), Path(self.temp.name)/suffix/"CodePulse-AI/history.sqlite3")
        with patch.dict(os.environ, {"XDG_DATA_HOME":str(Path(self.temp.name)/"xdg")}, clear=True), patch.object(history.sys, "platform", "linux"):
            self.assertEqual(history.database_path(), Path(self.temp.name)/"xdg/CodePulse-AI/history.sqlite3")
        with self.assertRaises(ValueError):
            history.database_path("relative.sqlite3")
        self.assertFalse(self.db.exists())

    def test_only_whitelisted_diagnostics_are_persisted(self):
        extra = deepcopy(self.result)
        extra.update(source_code="SECRET SOURCE", ast="AST", ollama_suggestion="AI OUTPUT")
        metadata = self.save(extra)
        loaded = history.load_scan(metadata["scan_id"], db_path=self.db)
        self.assertNotIn("source_code", loaded)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            dump = "\n".join(connection.iterdump())
        self.assertNotIn("SECRET SOURCE", dump)
        self.assertNotIn("AI OUTPUT", dump)


class HistoryEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sock = socket.socket()
        cls.sock.bind(("127.0.0.1", 0))
        cls.base = f"http://127.0.0.1:{cls.sock.getsockname()[1]}"
        cls.server = uvicorn.Server(uvicorn.Config(main.app, log_level="critical", lifespan="off"))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={"sockets":[cls.sock]}, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                return
            time.sleep(.02)
        raise RuntimeError("History test server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=5)
        cls.sock.close()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="codepulse-history-http-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.auth_headers = authenticated_headers(self, self.root)
        self.db = self.root / "database/history.sqlite3"
        patcher = patch.object(main.app.state, "history_db_path", self.db, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.project = self.root / "project"
        self.project.mkdir()

    def post(self, path, origin=None):
        req = request.Request(self.base+"/api/analyze", data=json.dumps({"project_path":path}).encode(),
                              headers={"Content-Type":"application/json", "Origin":origin or self.base, **{k.decode():v.decode() for k,v in self.auth_headers}})
        try:
            response = request.urlopen(req, timeout=5)
        except error.HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def test_completed_scan_saved_and_result_preserved(self):
        (self.project/"sample.py").write_text("import os\n", encoding="utf-8")
        code, result = self.post(str(self.project))
        self.assertEqual(code, 200)
        self.assertEqual(result["summary"]["issues_detected"], 1)
        self.assertEqual(attach_risk(history.load_scan(result["scan_id"], db_path=self.db)), result)
        self.assertGreaterEqual(result["duration_seconds"], 0)
        self.assertEqual(datetime.fromisoformat(result["completed_at"]).utcoffset(), timedelta(0))

    def test_invalid_and_forbidden_paths_never_reach_persistence(self):
        with patch.object(main.history, "save_scan", side_effect=AssertionError("must not save")):
            self.assertEqual(self.post(str(self.project/"missing"))[0], 400)
            self.assertEqual(self.post("")[0], 422)
            self.assertEqual(self.post(str(self.project), "https://untrusted.example")[0], 403)
        self.assertFalse(self.db.exists())

    def test_invalid_path_leaves_existing_history_unchanged(self):
        self.assertEqual(self.post(str(self.project))[0], 200)
        self.assertEqual(self.post(str(self.project/"missing"))[0], 400)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM scans").fetchone()[0], 1)

    def test_database_failure_returns_findings_with_warning_and_no_id(self):
        (self.project/"sample.py").write_text("import os\n")
        with patch.object(main.history, "save_scan", side_effect=history.HistoryError("locked")):
            code, result = self.post(str(self.project))
        self.assertEqual(code, 200)
        self.assertEqual(result["summary"]["issues_detected"], 1)
        self.assertFalse(result["summary"]["partial"])
        self.assertIn("History could not be saved", " ".join(result["warnings"]))
        for key in ["scan_id", "started_at", "completed_at", "duration_seconds"]:
            self.assertNotIn(key, result)
        self.assertFalse(self.db.exists())

    def test_empty_and_partial_analyses_are_saved(self):
        code, empty = self.post(str(self.project))
        self.assertEqual(code, 200)
        self.assertEqual(empty["summary"]["python_files_scanned"], 0)
        (self.project/"a.py").write_text("pass\n")
        (self.project/"b.py").write_text("pass\n")
        with patch.object(main, "analyze_project", wraps=main.analyze_project), patch("app.analyzer.MAX_FILES", 1):
            code, partial = self.post(str(self.project))
        self.assertEqual(code, 200)
        self.assertTrue(partial["summary"]["partial"])
        self.assertEqual(attach_risk(history.load_scan(partial["scan_id"], db_path=self.db)), partial)
        self.assertNotEqual(empty["scan_id"], partial["scan_id"])

    def test_only_history_and_report_routes_added(self):
        routes = {route.path for route in main.app.routes if route.path.startswith('/api/scans')}
        self.assertEqual(routes, {'/api/scans', '/api/scans/{scan_id}', '/api/scans/{scan_id}/report', '/api/scans/{scan_id}/findings/{position}/suggest'})


    def get(self, route, *, origin=None, host=None):
        headers = {"Origin": origin or self.base, **{k.decode():v.decode() for k,v in self.auth_headers}}
        if host is not None:
            headers["Host"] = host
        req = request.Request(self.base+route, headers=headers)
        try:
            response = request.urlopen(req, timeout=5)
        except error.HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def save_fixture(self, seconds=0, result=None):
        result = fixture(self.project) if result is None else result
        metadata = history.save_scan(result, started_at=START+timedelta(seconds=seconds),
                                     completed_at=END+timedelta(seconds=seconds), duration_seconds=1,
                                     db_path=self.db)
        return dict(result, **metadata)

    def test_history_empty_without_creating_database(self):
        self.assertEqual(self.get('/api/scans'), (200, dict(scans=[], total=0, limit=20, offset=0)))
        self.assertEqual(self.get('/api/scans/1'), (404, {'detail':'Scan not found.'}))
        self.assertFalse(self.db.exists())

    def test_initialized_empty_history(self):
        self.save_fixture()
        with history._connection(self.db) as connection, connection:
            connection.execute('DELETE FROM scans')
        self.assertEqual(self.get('/api/scans')[1]['total'], 0)
        self.assertEqual(self.get('/api/scans')[1]['scans'], [])

    def test_newest_first_and_stable_ties(self):
        snapshots = [self.save_fixture(seconds=n) for n in [3, 1, 2, 2]]
        code, page = self.get('/api/scans')
        self.assertEqual(code, 200)
        self.assertEqual(page['total'], 4)
        self.assertEqual([s['scan_id'] for s in page['scans']],
                         [snapshots[i]['scan_id'] for i in [0, 3, 2, 1]])
        item = page['scans'][0]
        self.assertEqual(item['summary'], snapshots[0]['summary'])
        self.assertEqual(item['project_name'], self.project.name)
        self.assertEqual(item['analyzer_version'], history.ANALYZER_VERSION)
        self.assertNotIn('findings', item)
        self.assertNotIn('skipped_files', item)

    def test_pagination_boundaries(self):
        ids = [self.save_fixture(seconds=n)['scan_id'] for n in range(3)]
        code, page = self.get('/api/scans?limit=1&offset=1')
        self.assertEqual(code, 200)
        self.assertEqual((page['total'],page['limit'],page['offset']), (3,1,1))
        self.assertEqual([s['scan_id'] for s in page['scans']], [ids[1]])
        for offset in [3, 999, 9223372036854775807]:
            with self.subTest(offset=offset):
                code, page = self.get(f'/api/scans?limit=100&offset={offset}')
                self.assertEqual(code, 200)
                self.assertEqual(page['total'], 3)
                self.assertEqual(page['scans'], [])

    def test_invalid_pagination_and_ids_rejected_before_storage(self):
        routes = ['/api/scans?limit='+v for v in ['0','-1','101','abc','1.5','']]
        routes += ['/api/scans?offset='+v for v in ['-1','abc','1.5','9223372036854775808']]
        routes += ['/api/scans/'+v for v in ['0','-1','abc','1.5','9223372036854775808','1%20OR%201=1']]
        with patch.object(history, 'list_scans', side_effect=AssertionError('must not query')), patch.object(history, 'load_scan', side_effect=AssertionError('must not query')):
            for route in routes:
                with self.subTest(route=route):
                    self.assertEqual(self.get(route)[0], 422)
        self.assertFalse(self.db.exists())

    def test_detail_roundtrip_no_rescan_or_ollama(self):
        snapshot = self.save_fixture()
        # Remove the source folder: retrieval must still work from SQLite alone.
        self.project.rmdir()
        with patch.object(main, 'analyze_project', side_effect=AssertionError('must not rescan')), patch.object(main, 'suggest', side_effect=AssertionError('must not generate')), patch.object(main, 'ollama_models', side_effect=AssertionError('must not call Ollama')):
            self.assertEqual(self.get('/api/scans/'+str(snapshot['scan_id'])), (200, attach_risk(snapshot)))
            self.assertEqual(self.get('/api/scans')[0], 200)
            self.assertEqual(self.get('/api/scans/999999')[0], 404)

    def test_snapshots_independent(self):
        first = self.save_fixture()
        second_result = fixture(self.project/'other')
        second_result['findings'][0]['explanation'] = 'Second snapshot only'
        second = self.save_fixture(seconds=1, result=second_result)
        self.assertEqual(self.get('/api/scans/'+str(first['scan_id']))[1], attach_risk(first))
        self.assertEqual(self.get('/api/scans/'+str(second['scan_id']))[1], attach_risk(second))

    def test_history_access_protections(self):
        from starlette.requests import Request
        with patch.object(history, 'list_scans', side_effect=AssertionError('must not query')), patch.object(history, 'load_scan', side_effect=AssertionError('must not query')):
            for route in ['/api/scans','/api/scans/1']:
                self.assertEqual(self.get(route, origin='https://untrusted.example')[0], 403)
                self.assertEqual(self.get(route, host='untrusted.example')[0], 403)
            scope = dict(type='http', method='GET', path='/api/scans', scheme='http',
                         headers=[(b'host',b'127.0.0.1')], client=('192.0.2.1',1234), app=main.app)
            for endpoint, kwargs in [(main.scan_history,dict(limit=20,offset=0)), (main.scan_snapshot,dict(scan_id=1))]:
                with self.assertRaises(main.HTTPException) as exc:
                    endpoint(Request(scope), **kwargs)
                self.assertEqual(exc.exception.status_code, 403)
        self.assertFalse(self.db.exists())

    def test_history_storage_errors_are_safe_503(self):
        with patch.object(history,'list_scans',side_effect=history.HistoryError('private database path')):
            self.assertEqual(self.get('/api/scans'),(503,{'detail':'Scan history is temporarily unavailable.'}))
        with patch.object(history,'load_scan',side_effect=history.HistoryError('private database path')):
            self.assertEqual(self.get('/api/scans/1'),(503,{'detail':'Scan history is temporarily unavailable.'}))

    def test_listing_only_reads_parent_metadata(self):
        from contextlib import contextmanager
        self.save_fixture()
        traced = []
        original = history._connection
        @contextmanager
        def traced_connection(path, *, readonly=False):
            self.assertTrue(readonly)
            with original(path, readonly=readonly) as connection:
                connection.set_trace_callback(traced.append)
                yield connection
        with patch.object(history,'_connection',traced_connection):
            self.assertEqual(self.get('/api/scans')[0],200)
        selects = [sql.lower() for sql in traced if sql.lower().startswith('select')]
        self.assertEqual(len(selects),2)
        self.assertFalse(any('from findings' in sql or 'from skipped_files' in sql for sql in selects))


if __name__ == "__main__":
    unittest.main()
