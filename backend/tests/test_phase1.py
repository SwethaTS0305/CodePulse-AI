"""Phase 1 regression tests: stdlib only, Ollama always mocked."""
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib import request, error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import analyzer, ollama_client as client, main
import uvicorn
from auth_support import authenticated_headers

FINDING = dict(file="example.py", line=1, severity="warning", issue_type="unused_import", explanation="Import os unused", certainty="heuristic")
ANSWER = dict(explanation="Illustrative example", suggested_fix="Review import", example_code="# remove if unnecessary", verification="Run analysis again")


class AnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="codepulse-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def scan(self, source=None):
        if source is not None:
            (self.root / "sample.py").write_text(source, encoding="utf-8")
        return analyzer.analyze_project(str(self.root))

    def unused(self, source):
        return [f for f in self.scan(source)["findings"] if f["issue_type"] == "unused_import"]

    def test_valid_source(self):
        self.assertEqual(self.scan("import os\nprint(os.name)\n")["findings"], [])

    def test_syntax_error(self):
        result = self.scan("def broken(:\n")
        finding = result["findings"][0]
        self.assertEqual((finding["issue_type"], finding["certainty"], finding["line"]), ("syntax_error", "confirmed", 1))

    def test_invalid_context(self):
        self.assertEqual(self.scan("return 1\n")["findings"][0]["issue_type"], "syntax_error")

    def test_unused_import(self):
        self.assertEqual(len(self.unused("import os\n")), 1)

    def test_module_import_used_in_function(self):
        self.assertEqual(self.unused("import os\ndef f():\n    return os.name\n"), [])

    def test_sibling_function_import_does_not_mask_unused(self):
        source = "def f():\n    import os\ndef g():\n    import os\n    return os.name\n"
        self.assertEqual([f["line"] for f in self.unused(source)], [2])

    def test_parameter_shadow_does_not_use_module_import(self):
        self.assertEqual(len(self.unused("import os\ndef f(os):\n    return os\n")), 1)

    def test_nested_closure_uses_import(self):
        self.assertEqual(self.unused("def f():\n    import os\n    def g():\n        return os.name\n    return g\n"), [])

    def test_string_text_does_not_hide_unused_import(self):
        self.assertEqual(len(self.unused('import os\nmessage = "most things are possible"\n')), 1)

    def test_exports_annotations_future_and_aliases(self):
        self.assertEqual(self.unused('from __future__ import annotations\nfrom pathlib import Path as P\nimport json\n__all__ = ["json"]\ndef f(value: "P"):\n    pass\n'), [])

    def test_comments_and_bare_except(self):
        source = '# TODO: work\n# FIXME: handle\ntext = "TODO not a comment"\ntry:\n    pass\nexcept:\n    pass\n'
        result = self.scan(source)
        self.assertEqual({f["issue_type"] for f in result["findings"]}, {"todo", "fixme", "bare_except"})
        self.assertEqual(result["summary"]["total_lines_scanned"], 7)

    def test_empty_and_clean_projects(self):
        self.assertEqual(self.scan()["summary"]["python_files_scanned"], 0)
        self.assertEqual(self.scan("value = 1\n")["summary"]["issues_detected"], 0)

    def test_invalid_paths(self):
        for value in ["relative/path", str(self.root / "missing")]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                analyzer.analyze_project(value)
        p = self.root / "file.py"
        p.write_text("pass")
        with self.assertRaises(ValueError):
            analyzer.analyze_project(str(p))

    def test_excluded_path_rejected_before_filesystem_access(self):
        # This is a synthetic path; the user's separate project is never accessed.
        with patch.object(Path, "resolve", side_effect=AssertionError("must not access")):
            with self.assertRaisesRegex(ValueError, "excluded"):
                analyzer.project_directory(str(self.root / "self-healing-ai"))

    def test_excluded_directories(self):
        for name in analyzer.SKIP:
            folder = self.root / name
            folder.mkdir()
            (folder / "bad.py").write_text("def broken(:")
        self.assertEqual(self.scan()["summary"]["python_files_scanned"], 0)

    def test_file_and_scan_limits(self):
        (self.root / "large.py").write_bytes(b"x" * 20)
        with patch.object(analyzer, "MAX_FILE_BYTES", 10):
            result = self.scan()
            self.assertEqual(result["summary"]["skipped_files"], 1)
            self.assertTrue(result["summary"]["partial"])
        (self.root / "small.py").write_text("pass")
        with patch.object(analyzer, "MAX_FILES", 1):
            self.assertEqual(self.scan()["summary"]["python_files_scanned"], 1)
            self.assertTrue(self.scan()["summary"]["partial"])
        with patch.object(analyzer, "MAX_TOTAL_BYTES", 1):
            self.assertTrue(self.scan()["summary"]["partial"])
        with patch.object(analyzer, "MAX_ENTRIES", 1):
            self.assertTrue(self.scan()["summary"]["partial"])

    def test_read_error_and_non_execution(self):
        source = 'raise RuntimeError("Never execute scanned source")\n'
        self.assertEqual(self.scan(source)["findings"], [])
        with patch.object(Path, "open", side_effect=PermissionError("denied")):
            self.assertEqual(self.scan()["summary"]["skipped_files"], 1)
        self.assertEqual((self.root / "sample.py").read_text(), source)


class OllamaTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(client._inference, {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call_error(self, exc):
        opener = unittest.mock.Mock()
        opener.open.side_effect = exc
        with patch.object(client.request, "build_opener", return_value=opener):
            return client.call("/api/tags")

    def test_unavailable(self):
        with self.assertRaisesRegex(client.OllamaError, "Cannot reach"):
            self.call_error(error.URLError("refused"))

    def test_timeouts_direct_and_wrapped(self):
        for exc in [TimeoutError(), error.URLError(socket.timeout())]:
            with self.subTest(exc=exc), self.assertRaisesRegex(client.OllamaError, "timed out"):
                self.call_error(exc)

    def test_http_error_preserves_cuda_detail(self):
        exc = error.HTTPError("local", 500, "failed", {}, io.BytesIO(b'{"error":"CUDA error: device kernel image is invalid"}'))
        with self.assertRaisesRegex(client.OllamaError, "device kernel image is invalid"):
            self.call_error(exc)

    def test_invalid_json_and_response_type(self):
        for body in [b"not JSON", b"[]", b'{"error":"runner failed"}']:
            opener = unittest.mock.MagicMock()
            opener.open.return_value.__enter__.return_value.read.return_value = body
            with patch.object(client.request, "build_opener", return_value=opener), self.assertRaises(client.OllamaError):
                client.call("/api/tags")

    def test_missing_model_and_initial_status(self):
        self.assertEqual(client.inference_status("test")["state"], "unverified")
        with patch.object(client, "models", return_value=[]), self.assertRaisesRegex(client.OllamaError, "installed local model"):
            client.suggest("test", FINDING)
        self.assertEqual(client.inference_status("test")["state"], "failed")

    def test_model_discovery_and_cloud_filter(self):
        with patch.object(client, "call", return_value={"models": [{"name":"test:local"}, {"name":"test:cloud"}, {"name":"remote","remote_host":"example"}]}):
            self.assertEqual(client.models(), ["test:local"])
        with patch.object(client, "call", return_value={"models": None}), self.assertRaises(client.OllamaError):
            client.models()

    def test_success_updates_status_only_after_valid_response(self):
        with patch.object(client, "models", return_value=["test"]), patch.object(client, "call", return_value={"done":True,"message":{"content":json.dumps(ANSWER)}}):
            self.assertEqual(client.suggest("test", FINDING)["suggested_fix"], ANSWER["suggested_fix"])
        self.assertEqual(client.inference_status("test")["state"], "passed")
        self.assertIsNotNone(client.inference_status("test")["tested_at"])

    def test_invalid_suggestions(self):
        for body in [{}, {"done":False,"message":{"content":json.dumps(ANSWER)}}, {"done":True,"message":{"content":"bad"}}, {"done":True,"message":{"content":"{}"}}]:
            with self.subTest(body=body), patch.object(client, "models", return_value=["test"]), patch.object(client, "call", return_value=body):
                with self.assertRaises(client.OllamaError):
                    client.suggest("test", FINDING)
                self.assertEqual(client.inference_status("test")["state"], "failed")


class EndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.history_temp = tempfile.TemporaryDirectory(prefix="codepulse-endpoint-history-")
        cls.addClassCleanup(cls.history_temp.cleanup)
        cls.history_patch = patch.object(main.app.state, "history_db_path", Path(cls.history_temp.name)/"history.sqlite3", create=True)
        cls.auth_headers = authenticated_headers(cls, cls.history_temp.name, class_scope=True)
        cls.history_patch.start()
        cls.addClassCleanup(cls.history_patch.stop)
        cls.sock = socket.socket()
        cls.sock.bind(("127.0.0.1", 0))
        cls.base = f"http://127.0.0.1:{cls.sock.getsockname()[1]}"
        cls.server = uvicorn.Server(uvicorn.Config(main.app, log_level="critical", lifespan="off"))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={"sockets":[cls.sock]}, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                break
            time.sleep(.02)
        if not cls.server.started:
            raise RuntimeError("Test HTTP server failed to start")

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=5)
        cls.sock.close()

    def request(self, route, payload=None, origin=None):
        headers = {"Content-Type":"application/json", **{k.decode():v.decode() for k,v in self.auth_headers}}
        if origin:
            headers["Origin"] = origin
        req = request.Request(self.base+route, data=json.dumps(payload).encode() if payload is not None else None, headers=headers)
        try:
            response = request.urlopen(req, timeout=5)
        except error.HTTPError as exc:
            response = exc
        with response:
            data = response.read()
            return response.status, json.loads(data) if "application/json" in response.headers.get("Content-Type", "") else data

    def test_homepage_health_and_assets(self):
        self.assertEqual(self.request("/health"), (200, {"status":"healthy"}))
        self.assertIn(b"AI Fix Assistant", self.request("/")[1])
        for path in ["/static/js/dashboard.js", "/static/css/dashboard.css"]:
            self.assertEqual(self.request(path)[0], 200)

    def test_analysis_valid_and_invalid(self):
        with tempfile.TemporaryDirectory(prefix="codepulse-http-test-") as folder:
            (Path(folder)/"example.py").write_text("import os\n")
            code, data = self.request("/api/analyze", {"project_path":folder})
            self.assertEqual(code, 200)
            self.assertEqual(data["summary"]["issues_detected"], 1)
            self.assertEqual(self.request("/api/analyze", {"project_path":str(Path(folder)/"missing")})[0], 400)
        self.assertEqual(self.request("/api/analyze", {"project_path":""})[0], 422)
        self.assertEqual(self.request("/api/analyze", {"project_path":"relative"}, "https://untrusted.example")[0], 403)

    def test_status_never_generates_and_retains_contract(self):
        with patch.object(main, "ollama_models", return_value=["test"]), patch.object(main, "inference_status", return_value={"state":"unverified","tested_at":None,"error":None}), patch.object(client, "call", side_effect=AssertionError("No inference on GET")):
            code, data = self.request("/api/ollama/status")
            self.assertEqual(code, 200)
            self.assertTrue(data["available"])
            self.assertTrue(data["model_available"])
            self.assertEqual(data["inference"]["test"]["state"], "unverified")
            self.assertIn("message", data)
        with patch.object(main, "ollama_models", side_effect=client.OllamaError("offline")):
            self.assertFalse(self.request("/api/ollama/status")[1]["available"])

    def test_suggestion_mocked_success_and_failure(self):
        payload = {"model":"test", "finding":FINDING}
        with patch.object(main, "suggest", return_value=dict(model="test", **ANSWER, disclaimer="Review")):
            self.assertEqual(self.request("/api/ollama/suggest", payload)[0], 200)
        with patch.object(main, "suggest", side_effect=client.OllamaError("CUDA failure")):
            self.assertEqual(self.request("/api/ollama/suggest", payload), (503, {"detail":"CUDA failure"}))


if __name__ == "__main__":
    unittest.main()
