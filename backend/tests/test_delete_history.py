"""Deletion uses isolated history/auth databases only; no source or model execution."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import history, main, saved_advice
from auth_support import authenticated_headers, request
from test_reports import snapshot_fixture

ADVICE = dict(model="synthetic:test", explanation="Synthetic", suggested_fix="Review", example_code="pass", verification="Review manually", disclaimer="Unverified")


class DeleteHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="codepulse-delete-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "history.sqlite3"
        self.headers = authenticated_headers(self, self.root)
        patcher = patch.object(main.app.state, "history_db_path", self.db, create=True)
        patcher.start(); self.addCleanup(patcher.stop)
        self.result = snapshot_fixture(self.root / "source-does-not-exist")

    def save(self):
        now = datetime.now(timezone.utc)
        return history.save_scan(self.result, started_at=now, completed_at=now, db_path=self.db)["scan_id"]

    def call(self, sid=None, confirmation=None, **kwargs):
        if confirmation is None:
            confirmation = "DELETE ALL HISTORY" if sid is None else "DELETE SCAN"
        headers = kwargs.pop("headers", self.headers)
        return request("/api/scans" + ("/" + str(sid) if sid is not None else ""), "DELETE", {"confirmation": confirmation}, headers=headers, **kwargs)

    def advice(self, sid):
        history.save_suggestion(sid, 0, saved_advice.fingerprint(sid, 0, self.result["findings"][0]), ADVICE, db_path=self.db)

    def rows(self):
        with history._connection(self.db, readonly=True) as c:
            return {table: [tuple(r) for r in c.execute("SELECT * FROM " + table)] for table in ("scans", "findings", "skipped_files", "ai_suggestions", "scan_id_counter")}

    def v2(self):
        with history._connection(self.db) as c, c:
            c.execute("DROP TABLE scan_id_counter")
            c.execute("PRAGMA user_version=2")

    def test_single_cascade_preserves_other_scan_and_unrelated_table(self):
        first, second = self.save(), self.save()
        self.advice(first); self.advice(second)
        with history._connection(self.db) as c, c:
            c.execute("CREATE TABLE unrelated (value TEXT)")
            c.execute("INSERT INTO unrelated VALUES ('retain')")
        before = history.load_scan(second, db_path=self.db, include_ai=True)
        self.assertEqual(self.call(first)[0], 200)
        self.assertIsNone(history.load_scan(first, db_path=self.db))
        self.assertEqual(history.load_scan(second, db_path=self.db, include_ai=True), before)
        with history._connection(self.db) as c:
            for table in ("findings", "skipped_files", "ai_suggestions"):
                self.assertEqual(c.execute("SELECT COUNT(*) FROM " + table + " WHERE scan_id=?", (first,)).fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT * FROM unrelated").fetchone()[0], 'retain')
            self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_clear_all_cascade_and_empty_clear(self):
        self.advice(self.save()); self.advice(self.save())
        self.assertEqual(json.loads(self.call()[2]), {"deleted_count": 2})
        for table, rows in self.rows().items():
            if table != 'scan_id_counter': self.assertEqual(rows, [])
        self.assertEqual(json.loads(self.call()[2]), {"deleted_count": 0})

    def test_missing_database_not_created(self):
        self.assertEqual(self.call(1)[0], 404)
        self.assertEqual(self.call()[0], 200)
        self.assertFalse(self.db.exists())

    def test_fresh_counter_and_restart_no_id_reuse(self):
        first = self.save()
        history.delete_scans(first, db_path=self.db)
        second = self.save()
        history.delete_scans(db_path=self.db)
        self.assertGreater(second, first)
        self.assertGreater(self.save(), second)

    def test_v2_migration_preserves_records_and_ids(self):
        sid = self.save(); self.advice(sid); self.v2()
        before = history.load_scan(sid, db_path=self.db, include_ai=True)
        self.assertEqual(history.delete_scans(9999, db_path=self.db), 0)
        self.assertEqual(history.load_scan(sid, db_path=self.db, include_ai=True), before)
        with history._connection(self.db) as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 3)
        history.delete_scans(db_path=self.db)
        self.assertGreater(self.save(), sid)

    def test_v2_first_new_scan_allocates_above_existing_maximum(self):
        sid = self.save(); self.v2()
        self.assertGreater(self.save(), sid)
        self.assertIsNotNone(history.load_scan(sid, db_path=self.db))

    def test_v2_delete_failure_rolls_back_migration_and_children(self):
        a, b = self.save(), self.save(); self.advice(a); self.v2()
        with history._connection(self.db) as c, c:
            c.execute("CREATE TRIGGER prevent_delete BEFORE DELETE ON scans WHEN OLD.scan_id=%d BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END" % b)
        before = self.db.read_bytes()
        self.assertEqual(self.call()[0], 503)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(history.list_scans(db_path=self.db)['total'], 2)
        self.assertEqual(len(history.load_scan(a, db_path=self.db, include_ai=True)['ai_suggestions']), 1)
        with history._connection(self.db) as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertIsNone(c.execute("SELECT name FROM sqlite_master WHERE name='scan_id_counter'").fetchone())

    def test_fresh_failed_save_rolls_back_schema_and_counter(self):
        self.result['findings'][0]['severity'] = 'invalid'
        with self.assertRaises(history.HistoryError): self.save()
        with history._connection(self.db) as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [])

    def test_explicit_confirmation_required_for_both_operations(self):
        sid = self.save()
        for selected in (sid, None):
            for phrase in ('', 'delete', 'DELETE ALL HISTORY' if selected else 'DELETE SCAN'):
                self.assertEqual(self.call(selected, phrase)[0], 422)
            self.assertEqual(request('/api/scans' + ('/'+str(selected) if selected else ''), 'DELETE', headers=self.headers)[0], 422)
        self.assertEqual(history.list_scans(db_path=self.db)['total'], 1)

    def test_unknown_and_invalid_ids(self):
        self.save()
        self.assertEqual(self.call(999)[0], 404)
        for sid in ('0', '-1', 'abc', '1.2', '9223372036854775808', '1%20OR%201=1'):
            self.assertEqual(self.call(sid)[0], 422)

    def test_authentication_and_csrf_failures_do_not_delete(self):
        sid = self.save()
        for selected in (sid, None):
            self.assertEqual(self.call(selected, headers=[])[0], 401)
            cookie_only = [(k,v) for k,v in self.headers if k == b'cookie']
            self.assertEqual(self.call(selected, headers=cookie_only)[0], 403)
            self.assertEqual(self.call(selected, headers=cookie_only+[(b'x-csrf-token', b'x'*64)])[0], 403)
        self.assertEqual(history.list_scans(db_path=self.db)['total'], 1)

    def test_origin_host_and_remote_client_rejected(self):
        sid = self.save()
        for selected in (sid, None):
            for values in (dict(origin='https://evil.invalid'), dict(host='evil.invalid'), dict(host='[bad'), dict(client='192.0.2.1')):
                self.assertEqual(self.call(selected, **values)[0], 403)
        self.assertIsNotNone(history.load_scan(sid, db_path=self.db))

    def test_database_failure_is_clear_and_does_not_claim_success(self):
        sid = self.save()
        with patch.object(history, 'delete_scans', side_effect=history.HistoryError('private detail')):
            status, _, body = self.call(sid)
        self.assertEqual(status, 503)
        self.assertIn('No changes were committed', json.loads(body)['detail'])
        self.assertNotIn('private detail', body.decode())
        self.assertIsNotNone(history.load_scan(sid, db_path=self.db))

    def test_saved_history_totals_optional_and_refreshed(self):
        a, b = self.save(), self.save()
        self.assertNotIn('totals', history.list_scans(db_path=self.db))
        self.assertEqual(history.list_scans(include_summary=True, limit=1, offset=1, db_path=self.db)['totals'], dict(saved_scans=2, saved_findings=2))
        self.call(a)
        status, _, body = request('/api/scans?include_summary=true', headers=self.headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['totals'], dict(saved_scans=1, saved_findings=1))
        self.call()
        self.assertEqual(history.list_scans(include_summary=True, db_path=self.db)['totals'], dict(saved_scans=0, saved_findings=0))

    def test_late_suggestion_cannot_attach_to_new_scan(self):
        sid = self.save(); self.call(sid); newer = self.save()
        with self.assertRaises(history.FindingConflict): self.advice(sid)
        self.assertNotEqual(sid, newer)
        self.assertEqual(history.load_scan(newer, include_ai=True, db_path=self.db)['ai_suggestions'], [])

    def test_exports_deleted_404_other_exports_work_without_model_or_scan(self):
        a, b = self.save(), self.save(); self.advice(b); self.call(a)
        with patch.object(main, 'analyze_project', side_effect=AssertionError('No scan')), patch.object(main, 'suggest', side_effect=AssertionError('No AI')):
            for suffix in ('format=json', 'format=csv', 'format=pdf', 'format=pdf&include_ai=true'):
                self.assertEqual(request(f'/api/scans/{a}/report?{suffix}', headers=self.headers)[0], 404)
                self.assertEqual(request(f'/api/scans/{b}/report?{suffix}', headers=self.headers)[0], 200)

    def test_source_account_and_download_files_untouched(self):
        paths = [self.root/name for name in ('source.py', 'report.pdf')]
        for p in paths: p.write_bytes(b'untouched synthetic file')
        auth_db = self.root / 'isolated-auth.sqlite3'
        with closing(sqlite3.connect(auth_db)) as c:
            before = c.execute("SELECT * FROM owner").fetchall()
        sid = self.save(); self.call(sid); self.save(); self.call()
        for p in paths: self.assertEqual(p.read_bytes(), b'untouched synthetic file')
        with closing(sqlite3.connect(auth_db)) as c:
            self.assertEqual(c.execute("SELECT * FROM owner").fetchall(), before)
        # Same authenticated owner session still works after both deletion types.
        self.assertEqual(request('/api/auth/session', headers=self.headers)[0], 200)


class BrowserCleanupTests(unittest.TestCase):
    def test_failed_tree_termination_falls_back_to_owned_handle(self):
        from unittest.mock import Mock
        import subprocess
        from browser_support import _stop_browser
        process = Mock(pid=12345)
        process.wait.side_effect = [subprocess.TimeoutExpired('synthetic browser', 5), 0]
        process.poll.return_value = None
        with patch('browser_support.subprocess.run') as stop:
            stop.return_value.returncode = 1
            _stop_browser(process)
        process.kill.assert_called_once_with()
        self.assertEqual(process.wait.call_count, 2)
        if hasattr(subprocess, 'CREATE_NO_WINDOW'):
            self.assertEqual(stop.call_args.args[0], ['taskkill', '/PID', '12345', '/T', '/F'])

    def test_exited_test_browser_is_not_killed(self):
        from unittest.mock import Mock
        from browser_support import _stop_browser
        process = Mock()
        process.wait.return_value = 0
        _stop_browser(process)
        process.kill.assert_not_called()
