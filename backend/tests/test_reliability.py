"""Stage 8B focused reliability regressions; model calls mocked, DB temporary."""
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from starlette.requests import Request
from app import analyzer, history, main
from auth_support import authenticated_headers


def scope(host="127.0.0.1:8000", origin=None, client="127.0.0.1"):
    headers = [(b"host", host.encode()), (b"content-type", b"application/json")]
    if origin is not None:
        headers.append((b"origin", origin.encode()))
    return dict(type="http", asgi={"version": "3.0"}, http_version="1.1",
                method="POST", scheme="http", path="/api/ollama/suggest",
                raw_path=b"/api/ollama/suggest", query_string=b"", root_path="",
                headers=headers, server=("127.0.0.1", 8000), client=(client, 1234))


def post_suggestion(finding, host="127.0.0.1:8000", headers=()):
    messages = []
    payload = json.dumps(dict(model="test:local", finding=finding)).encode()
    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}
    async def send(message):
        messages.append(message)
    request_scope = scope(host)
    request_scope["headers"].extend(headers)
    request_scope["asgi"]["spec_version"] = "2.4"
    asyncio.run(main.app(request_scope, receive, send))
    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    data = json.loads(b"".join(m.get("body", b"") for m in messages))
    return status, data


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.auth_temp = tempfile.TemporaryDirectory(prefix="codepulse-auth-reliability-")
        self.addCleanup(self.auth_temp.cleanup)
        self.auth_headers = authenticated_headers(self, self.auth_temp.name)

    def test_valid_local_hosts(self):
        for host in ("127.0.0.1", "127.0.0.1:8000", "localhost", "LOCALHOST:8000", "[::1]", "[::1]:8000"):
            with self.subTest(host=host):
                main.require_local(Request(scope(host, "http://" + host)))

    def test_disallowed_and_malformed_hosts_rejected(self):
        for host in ("", "example.com", "127.0.0.1.evil", "[", "[::1", "[garbage]", "[::1]:bad", "localhost:65536", "localhost:", "localhost:-1", "localhost:80:90", "user@localhost", "localhost/path", "localhost?x=1", "localhost#x", " localhost", "localhost\t", "[::1]extra"):
            with self.subTest(host=host), self.assertRaises(main.HTTPException) as caught:
                main.require_local(Request(scope(host)))
            self.assertEqual(caught.exception.status_code, 403)

    def test_parser_errors_are_controlled(self):
        with patch.object(main, "urlsplit", side_effect=ValueError("bad authority")):
            with self.assertRaises(main.HTTPException) as caught:
                main.require_local(Request(scope()))
        self.assertEqual(caught.exception.status_code, 403)

    def test_client_and_origin_protections_preserved(self):
        for arguments in (dict(client="192.0.2.1"), dict(origin="https://evil.example"), dict(origin="http://localhost:8000")):
            with self.subTest(arguments=arguments), self.assertRaises(main.HTTPException) as caught:
                main.require_local(Request(scope(**arguments)))
            self.assertEqual(caught.exception.status_code, 403)

    def test_long_findings_preserved_in_analysis_and_history(self):
        with tempfile.TemporaryDirectory(prefix="codepulse-reliability-") as temporary:
            root = Path(temporary)
            project = root / "project"
            project.mkdir()
            source = project / "long.py"
            source.write_text("# TODO " + ("detail " * 700) + "\n# FIXME " + chr(0x1f680) * 3500 + "\n", encoding="utf-8")
            before = hashlib.sha256(source.read_bytes()).hexdigest()
            result = analyzer.analyze_project(str(project))
            self.assertEqual(len(result["findings"]), 2)
            self.assertTrue(all(len(f["explanation"]) > 3000 for f in result["findings"]))
            now = datetime.now(timezone.utc)
            db = root / "test.sqlite3"
            saved = history.save_scan(result, started_at=now, completed_at=now, db_path=db)
            self.assertEqual(history.load_scan(saved["scan_id"], db_path=db)["findings"], result["findings"])
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)

    def test_ordinary_and_boundary_requests_still_work(self):
        for length in (30, 3000):
            finding = dict(file="example.py", line=1, severity="info", issue_type="todo", certainty="observation", explanation="x" * length)
            with self.subTest(length=length), patch.object(main, "suggest", return_value={"model": "test:local", "explanation": "Mocked"}) as suggest:
                self.assertEqual(post_suggestion(finding, headers=self.auth_headers)[0], 200)
                suggest.assert_called_once_with("test:local", finding)

    def test_direct_oversized_requests_keep_existing_422_contract(self):
        finding = dict(file="example.py", line=1, severity="info", issue_type="todo", certainty="observation", explanation="x" * 3001)
        with patch.object(main, "suggest", side_effect=AssertionError("Must not generate")):
            self.assertEqual(post_suggestion(finding, headers=self.auth_headers)[0], 422)

    def test_malformed_host_http_rejection_before_generation(self):
        finding = dict(file="example.py", line=1, severity="info", issue_type="todo", certainty="observation", explanation="Review")
        with patch.object(main, "suggest", side_effect=AssertionError("Must not generate")):
            self.assertEqual(post_suggestion(finding, host="[::1", headers=self.auth_headers)[0], 403)
