"""Combined reports and schema migration: temporary DBs, real auth, mocked AI."""
import builtins
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import history, main, reports, ollama_client, saved_advice
from app.risk_scoring import attach_risk
from auth_support import authenticated_headers, request
from test_reports import snapshot_fixture, pdf_streams

MODEL = "qwen2.5-coder:1.5b"
RESPONSE = dict(model=MODEL, explanation="Synthetic AI explanation; illustrative advice only.",
                suggested_fix="Review the unused import before removing it.",
                example_code="def illustrative():\n    return 1\n", verification="Run appropriate tests after manual review.",
                disclaimer="Unverified AI advice; no source files were changed.")


class CombinedReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="codepulse-combined-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.headers = authenticated_headers(self, self.root)
        self.db = self.root / "history.sqlite3"
        patcher = patch.object(main.app.state, "history_db_path", self.db, create=True)
        patcher.start(); self.addCleanup(patcher.stop)
        self.source = snapshot_fixture(self.root/"source-never-read")
        other = dict(self.source["findings"][0], explanation="Second distinct finding at the same path and line.")
        self.source["findings"].append(other)
        self.source["summary"].update(issues_detected=2, severity=dict(error=0, warning=2, info=0))
        now = datetime.now(timezone.utc)
        self.metadata = history.save_scan(self.source, started_at=now, completed_at=now, duration_seconds=.25, db_path=self.db)
        self.scan_id = self.metadata["scan_id"]

    def fp(self, position=0, scan_id=None):
        return saved_advice.fingerprint(self.scan_id if scan_id is None else scan_id, position, self.source["findings"][position])

    def save(self, response=None, position=0, scan_id=None):
        sid = self.scan_id if scan_id is None else scan_id
        return history.save_suggestion(sid, position, self.fp(position, sid), deepcopy(RESPONSE if response is None else response), db_path=self.db)

    def snapshot(self, include_ai=True):
        return history.load_scan(self.scan_id, include_ai=include_ai, db_path=self.db)

    def call(self, path, method="GET", payload=None, authenticated=True, csrf=True, **kwargs):
        headers = self.headers if authenticated else []
        if not csrf: headers = [(k,v) for k,v in headers if k != b"x-csrf-token"]
        return request(path, method, payload, headers=headers, **kwargs)

    def generate(self, position=0, scan_id=None, fingerprint=None, **kwargs):
        sid = self.scan_id if scan_id is None else scan_id
        return self.call(f"/api/scans/{sid}/findings/{position}/suggest", "POST",
                         dict(model=MODEL, finding_fingerprint=fingerprint or self.fp(position, sid)), **kwargs)

    def legacy(self):
        # Exact legacy tables/rows; remove ONLY the new table in this temporary DB.
        with history._connection(self.db) as connection, connection:
            connection.execute("DROP TABLE ai_suggestions")
            connection.execute("PRAGMA user_version=1")

    def stored_rows(self):
        with history._connection(self.db, readonly=True) as connection:
            return {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")]
                    for table in ("scans", "findings", "skipped_files")}

    def test_v1_migration_preserves_all_rows_and_advice_round_trip(self):
        self.legacy(); before = self.stored_rows()
        original = deepcopy(self.source["findings"])
        metadata = self.save()
        self.assertEqual(self.stored_rows(), before)
        self.assertEqual(self.snapshot()["findings"], original)
        advice = self.snapshot()["ai_suggestions"][0]
        self.assertEqual(advice["response"], RESPONSE)
        self.assertEqual(advice["generated_at"], metadata["generated_at"])
        self.assertEqual(advice["status"], "success")
        with history._connection(self.db) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], history.SCHEMA_VERSION)

    def test_v1_read_and_combined_export_never_migrate(self):
        self.legacy(); before = self.db.read_bytes()
        self.assertEqual(self.snapshot()["ai_suggestions"], [])
        status, _, body = self.call(f"/api/scans/{self.scan_id}/report?format=pdf&include_ai=true")
        self.assertEqual(status, 200)
        self.assertIn(b'AI suggestion not generated or saved', pdf_streams(body))
        self.assertEqual(self.db.read_bytes(), before)
        with history._connection(self.db) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_v1_new_scan_write_migrates_without_rewriting_old_scan(self):
        self.legacy(); before = self.snapshot(False)
        now = datetime.now(timezone.utc)
        new = history.save_scan(self.source, started_at=now, completed_at=now, db_path=self.db)
        self.assertNotEqual(new["scan_id"], self.scan_id)
        self.assertEqual(self.snapshot(False), before)
        self.assertEqual(history.list_scans(db_path=self.db)["total"], 2)

    def test_migration_failure_rolls_back_schema_and_old_rows(self):
        self.legacy(); before = self.stored_rows()
        original_schema = history._schema
        def fail(connection):
            original_schema(connection)
            raise sqlite3.OperationalError("synthetic failure after DDL")
        with patch.object(history, "_schema", side_effect=fail), self.assertRaises(history.HistoryError):
            self.save()
        self.assertEqual(self.stored_rows(), before)
        with history._connection(self.db) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertIsNone(connection.execute("SELECT name FROM sqlite_master WHERE name='ai_suggestions'").fetchone())

    def test_exact_scan_and_position_identity_not_line_alone(self):
        now = datetime.now(timezone.utc)
        second = history.save_scan(self.source, started_at=now, completed_at=now, db_path=self.db)["scan_id"]
        self.save(position=1)
        self.assertEqual([a["finding_position"] for a in self.snapshot()["ai_suggestions"]], [1])
        self.assertEqual(history.load_scan(second, include_ai=True, db_path=self.db)["ai_suggestions"], [])
        self.assertNotEqual(self.fp(), self.fp(1))
        self.assertNotEqual(self.fp(), self.fp(scan_id=second))
        with self.assertRaises(history.FindingConflict):
            history.save_suggestion(second, 0, self.fp(), RESPONSE, db_path=self.db)

    def test_invalid_advice_never_overwrites_success(self):
        self.save(); before = self.snapshot()["ai_suggestions"]
        for invalid in ({}, dict(RESPONSE, explanation=""), dict(RESPONSE, password="forbidden extra")):
            with self.subTest(invalid=list(invalid)), self.assertRaises(history.HistoryError):
                self.save(invalid)
            self.assertEqual(self.snapshot()["ai_suggestions"], before)

    def test_latest_success_replaces_only_that_finding(self):
        self.save(); self.save(position=1)
        replacement = dict(RESPONSE, suggested_fix="A newer reviewed-by-model suggestion, still unverified.")
        self.save(replacement)
        advice = self.snapshot()["ai_suggestions"]
        self.assertEqual(len(advice), 2)
        self.assertEqual(advice[0]["response"], replacement)
        self.assertEqual(advice[1]["response"], RESPONSE)

    def test_new_connection_restores_exact_unicode_multiline_response(self):
        response = dict(RESPONSE, example_code="def example():\n    value = 'caf"+chr(233)+" " + chr(0x4fee)+"'\n    return value\n")
        self.save(response)
        self.assertEqual(history.load_scan(self.scan_id, include_ai=True, db_path=self.db)["ai_suggestions"][0]["response"], response)

    def test_fk_constraints_and_cascade_in_temporary_database(self):
        self.save()
        with history._connection(self.db) as connection:
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE ai_suggestions SET finding_position=999")
            connection.rollback()
            with connection:
                connection.execute("DELETE FROM scans WHERE scan_id=?", (self.scan_id,))
            self.assertEqual(connection.execute("SELECT count(*) FROM ai_suggestions").fetchone()[0], 0)

    def test_tampered_saved_finding_is_not_silently_matched(self):
        self.save()
        with history._connection(self.db) as connection, connection:
            connection.execute("UPDATE findings SET explanation='changed' WHERE scan_id=? AND position=0", (self.scan_id,))
        with self.assertRaises(history.HistoryError): self.snapshot()
        self.assertEqual(self.call(f"/api/scans/{self.scan_id}/report?format=pdf&include_ai=true")[0], 503)

    def test_api_generates_from_canonical_finding_and_persists(self):
        with patch.object(main, "suggest", return_value=deepcopy(RESPONSE)) as generate:
            status, _, body = self.generate()
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertTrue(data["saved"])
        self.assertEqual(data["finding_fingerprint"], self.fp())
        generate.assert_called_once_with(MODEL, self.source["findings"][0])
        self.assertEqual(self.snapshot()["ai_suggestions"][0]["response"], RESPONSE)

    def test_api_rejects_wrong_identity_unknown_findings_and_injected_content(self):
        url = f"/api/scans/{self.scan_id}/findings/0/suggest"
        with patch.object(main, "suggest", side_effect=AssertionError("Must not generate")):
            self.assertEqual(self.generate(fingerprint=self.fp(1))[0], 409)
            self.assertEqual(self.call(url, "POST", dict(model=MODEL, finding_fingerprint=self.fp(), finding=self.source["findings"][0]))[0], 422)
            self.assertEqual(self.call(url, "POST", dict(model=MODEL, finding_fingerprint=self.fp(), response=RESPONSE))[0], 422)
            self.assertEqual(self.call(f"/api/scans/{self.scan_id}/findings/99/suggest", "POST", dict(model=MODEL, finding_fingerprint=self.fp()))[0], 404)
            self.assertEqual(self.call('/api/scans/999999/findings/0/suggest', 'POST', dict(model=MODEL, finding_fingerprint=self.fp()))[0], 404)
            self.assertEqual(self.call(f"/api/scans/{self.scan_id}/findings/-1/suggest", "POST", dict(model=MODEL, finding_fingerprint=self.fp()))[0], 422)

    def test_failed_and_timed_out_generations_preserve_previous_success(self):
        self.save(); before = self.snapshot()["ai_suggestions"]
        for message in ("Ollama timed out.", "Ollama runner failed."):
            with patch.object(main, "suggest", side_effect=ollama_client.OllamaError(message)):
                self.assertEqual(self.generate()[0], 503)
            self.assertEqual(self.snapshot()["ai_suggestions"], before)

    def test_failed_generation_without_previous_success_is_not_saved(self):
        with patch.object(main, "suggest", side_effect=ollama_client.OllamaError("timed out")):
            self.assertEqual(self.generate()[0], 503)
        self.assertEqual(self.snapshot()["ai_suggestions"], [])

    def test_invalid_model_response_never_saves(self):
        for invalid in ({}, dict(RESPONSE, model="different-model"), dict(RESPONSE, explanation="")):
            with patch.object(main, "suggest", return_value=invalid), patch.object(history, "save_suggestion", side_effect=AssertionError("No save")):
                self.assertEqual(self.generate()[0], 503)

    def test_persistence_failure_returns_valid_advice_with_explicit_unsaved_warning(self):
        with patch.object(main, "suggest", return_value=deepcopy(RESPONSE)), patch.object(history, "save_suggestion", side_effect=history.HistoryError("locked")):
            status, _, body = self.generate()
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertFalse(data["saved"])
        self.assertIn("could not be saved", data["warning"])
        self.assertNotIn("generated_at", data)
        self.assertEqual(data["suggested_fix"], RESPONSE["suggested_fix"])
        self.assertEqual(self.snapshot()["ai_suggestions"], [])

    def test_long_original_preserved_and_prompt_excerpt_explicit(self):
        source = deepcopy(self.source)
        source["findings"][0]["explanation"] = "TODO " + chr(0x1f680) * 3500
        now = datetime.now(timezone.utc)
        sid = history.save_scan(source, started_at=now, completed_at=now, db_path=self.db)["scan_id"]
        fp = saved_advice.fingerprint(sid, 0, source["findings"][0])
        with patch.object(main, "suggest", return_value=deepcopy(RESPONSE)) as generate:
            self.assertEqual(self.call(f"/api/scans/{sid}/findings/0/suggest", "POST", dict(model=MODEL,finding_fingerprint=fp))[0], 200)
        prompt = generate.call_args.args[1]
        self.assertLessEqual(len(prompt["explanation"]), 3000)
        self.assertIn("TRUNCATED EXCERPT", prompt["explanation"])
        loaded = history.load_scan(sid, include_ai=True, db_path=self.db)
        self.assertEqual(loaded["findings"][0], source["findings"][0])
        self.assertTrue(loaded["ai_suggestions"][0]["input_truncated"])

    def test_auth_csrf_and_local_restrictions(self):
        with patch.object(main, "suggest", side_effect=AssertionError("No generation")):
            self.assertEqual(self.generate(authenticated=False)[0], 401)
            self.assertEqual(self.generate(csrf=False)[0], 403)
            for options in (dict(origin="https://untrusted.invalid"), dict(host="evil.invalid"), dict(client="192.0.2.1")):
                self.assertEqual(self.generate(**options)[0], 403)
        self.assertEqual(self.call(f"/api/scans/{self.scan_id}/report?format=pdf&include_ai=true",authenticated=False)[0], 401)

    def test_combined_pdf_headers_content_and_missing_advice(self):
        self.save()
        status, headers, content = self.call(f"/api/scans/{self.scan_id}/report?format=pdf&include_ai=true")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/pdf")
        self.assertIn(f'codepulse-scan-{self.scan_id}-combined.pdf', headers['content-disposition'])
        self.assertEqual(headers['cache-control'], 'no-store')
        self.assertTrue(content.startswith(b'%PDF-'))
        self.assertTrue(content.rstrip().endswith(b'%%EOF'))
        decoded = pdf_streams(content)
        for token in (b'CodePulse AI combined report',b'AI-assisted recommendations',b'Synthetic AI explanation',b'AI suggestion not generated or saved',b'Unverified',b'Skipped files',b'Partial scan'):
            with self.subTest(token=token): self.assertIn(token, decoded)
        self.assertIn(b'position 0', decoded)
        self.assertIn(b'position 1', decoded)
        self.assertIn(b'2026', decoded)

    def test_combined_download_reads_saved_data_only_and_does_not_mutate_db(self):
        self.save(); before = self.db.read_bytes()
        original_open = builtins.open
        def guarded_open(file, *args, **kwargs):
            if isinstance(file, (str,Path)) and str(file).startswith(self.source['project_path']):
                raise AssertionError('Source files must not be opened')
            return original_open(file,*args,**kwargs)
        with patch.object(main, 'suggest', side_effect=AssertionError('No AI')), patch.object(ollama_client, 'call', side_effect=AssertionError('No Ollama')), patch.object(main, 'analyze_project', side_effect=AssertionError('No rescan')), patch.object(main, 'ollama_models', side_effect=AssertionError('No discovery')), patch.object(builtins, 'open', side_effect=guarded_open):
            self.assertEqual(self.call(f'/api/scans/{self.scan_id}/report?format=pdf&include_ai=true')[0],200)
        self.assertEqual(self.db.read_bytes(),before)

    def test_static_json_csv_and_pdf_unchanged_after_advice_saved(self):
        self.save()
        status, _, body = self.call(f'/api/scans/{self.scan_id}/report?format=json')
        self.assertEqual(status,200)
        self.assertEqual(json.loads(body),attach_risk(dict(self.source,**self.metadata)))
        self.assertNotIn('ai_suggestions',json.loads(body))
        self.assertEqual(self.call(f'/api/scans/{self.scan_id}/report?format=csv')[0],200)
        status, _, body = self.call(f'/api/scans/{self.scan_id}/report?format=pdf')
        self.assertEqual(status,200)
        self.assertNotIn(b'AI-assisted recommendations',pdf_streams(body))
        self.assertNotIn(b'Synthetic AI explanation',pdf_streams(body))

    def test_pdf_zero_findings_missing_metadata_and_failed_records(self):
        content,_ = reports.render_report({'scan_id':1},'pdf',include_ai=True)
        self.assertIn(b'No findings recorded',pdf_streams(content))
        self.assertIn(b'Not recorded',pdf_streams(content))
        snapshot = self.snapshot()
        snapshot['ai_suggestions'] = [dict(status='failed',response=RESPONSE)]
        content,_=reports.render_report(snapshot,'pdf',include_ai=True)
        self.assertNotIn(b'Synthetic AI explanation',pdf_streams(content))
        self.assertIn(b'AI suggestion not generated or saved',pdf_streams(content))

    def test_pdf_unicode_long_code_paths_page_breaks_and_escaping(self):
        response = dict(RESPONSE, explanation='Long advice without spaces: '+'LongUnbrokenToken'*350,
                        example_code="def example():\n    text = '<img src=\"https://untrusted.invalid/x\"/>'\n    return text\n"+chr(0x4fee)+chr(233))
        self.save(response)
        snapshot = self.snapshot()
        # Alter path only in a separate renderer fixture and regenerate its identity.
        snapshot['findings'][0]['file']='folder/'+'segment_'*300+'.py'
        snapshot['ai_suggestions'][0]['finding_fingerprint']=saved_advice.fingerprint(self.scan_id,0,snapshot['findings'][0])
        with patch('urllib.request.urlopen',side_effect=AssertionError('No network')):
            content,_=reports.render_report(snapshot,'pdf',include_ai=True)
        self.assertGreater(len(re.findall(rb'/Type\s*/Page\b',content)),1)
        decoded=pdf_streams(content)
        self.assertIn(b'/FontFile2',content)
        self.assertIn(b'[U+4FEE]',decoded)
        literal=b''.join(re.findall(rb'\(((?:\\.|[^\\)])*)\)\s*Tj',decoded))
        self.assertIn(b'<img',literal)
        self.assertIn(b'Verification steps',decoded)
        self.assertEqual(self.snapshot()['ai_suggestions'][0]['response'],response)

    def test_combined_unknown_ids_invalid_formats_and_generation_errors(self):
        self.assertEqual(self.call('/api/scans/99999/report?format=pdf&include_ai=true')[0],404)
        for suffix in ('format=csv&include_ai=true','format=json&include_ai=true','format=docx','format=pdf&include_ai=invalid'):
            self.assertEqual(self.call(f'/api/scans/{self.scan_id}/report?'+suffix)[0],422)
        with patch('reportlab.platypus.SimpleDocTemplate.build',side_effect=RuntimeError('synthetic PDF failure')):
            self.assertEqual(self.call(f'/api/scans/{self.scan_id}/report?format=pdf&include_ai=true')[0],500)
        with patch.dict(sys.modules,{'reportlab':None}):
            self.assertEqual(self.call(f'/api/scans/{self.scan_id}/report?format=pdf&include_ai=true')[0],503)

    def test_sqlite_failure_during_replacement_rolls_back_old_success(self):
        self.save(); before = self.snapshot()["ai_suggestions"]
        with patch.object(history, "_json", return_value="not-json"), self.assertRaises(history.HistoryError):
            self.save(dict(RESPONSE, suggested_fix="Replacement must not commit"))
        self.assertEqual(self.snapshot()["ai_suggestions"], before)

    def test_finding_changed_during_generation_is_not_attached(self):
        def change_before_save(*args):
            with history._connection(self.db) as connection, connection:
                connection.execute("UPDATE findings SET explanation='changed during generation' WHERE scan_id=? AND position=0", (self.scan_id,))
            return deepcopy(RESPONSE)
        with patch.object(main, "suggest", side_effect=change_before_save):
            status, _, body = self.generate()
        self.assertEqual(status, 409)
        self.assertIn("No advice was attached", json.loads(body)["detail"])
        self.assertEqual(self.snapshot()["ai_suggestions"], [])

    def test_combined_download_rejects_bad_auth_and_origin_without_history_changes(self):
        self.save(); before = self.db.read_bytes()
        url = f"/api/scans/{self.scan_id}/report?format=pdf&include_ai=true"
        with patch.object(main, "suggest", side_effect=AssertionError("No generation")), patch.object(main, "analyze_project", side_effect=AssertionError("No scan")):
            self.assertEqual(self.call(url, authenticated=False)[0], 401)
            for arguments in (dict(origin="https://untrusted.invalid"), dict(host="evil.invalid"), dict(client="192.0.2.1")):
                self.assertEqual(self.call(url, **arguments)[0], 403)
        self.assertEqual(self.db.read_bytes(), before)
