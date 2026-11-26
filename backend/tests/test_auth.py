"""Authentication end-to-end ASGI regressions: isolated accounts and databases only."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import auth, auth_setup, history, main
from auth_support import Client, TEST_PASSWORD, request


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="codepulse-auth-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.db = self.root / "auth.sqlite3"
        self.history_db = self.root / "history.sqlite3"
        self.store = auth.Store(self.db)
        self.store.create_owner("fixture-owner", "fixture@example.invalid", TEST_PASSWORD)
        for name, value in (("auth_db_path", self.db), ("history_db_path", self.history_db)):
            patcher = patch.object(main.app.state, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = Client()

    def sign_in(self):
        status, _, _ = self.client.login()
        self.assertEqual(status, 200)

    def test_no_public_registration_or_default_account(self):
        for path in ("/api/auth/register", "/api/register", "/register"):
            self.assertIn(request(path, "POST", {})[0], (401, 404, 405))
        other = self.root / "not-configured.sqlite3"
        with patch.object(main.app.state, "auth_db_path", other):
            status, _, body = request("/api/auth/session")
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(body)["setup_required"])
            self.assertEqual(request("/")[0], 303)
        self.assertFalse(other.exists())

    def test_all_sensitive_endpoints_require_login_before_work(self):
        with patch.object(main, "analyze_project", side_effect=AssertionError("No scan")), patch.object(main, "suggest", side_effect=AssertionError("No AI")), patch.object(main, "ollama_models", side_effect=AssertionError("No Ollama")), patch.object(history, "list_scans", side_effect=AssertionError("No history read")), patch.object(history, "load_scan", side_effect=AssertionError("No snapshot read")), patch.object(main, "run_benchmark", side_effect=AssertionError("No evaluation")):
            for path, method in (("/api/analyze", "POST"), ("/api/ollama/suggest", "POST"), ("/api/ollama/status", "GET"), ("/api/scans", "GET"), ("/api/scans/1", "GET"), ("/api/evaluation", "GET"), ("/api/auth/logout", "POST"), ("/openapi.json", "GET"), *[("/api/scans/1/report?format="+format, "GET") for format in ("json", "csv", "pdf")]):
                with self.subTest(path=path):
                    self.assertEqual(request(path, method, {})[0], 401)
        self.assertFalse(self.history_db.exists())

    def test_page_redirects_and_public_health_assets(self):
        for path in ("/", "/docs", "/redoc", "/docs/oauth2-redirect"):
            status, headers, _ = request(path)
            self.assertEqual((status, headers.get("location")), (303, "/login"))
            self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(json.loads(request("/health")[2]), {"status": "healthy"})
        for path in ("/login", "/static/css/login.css", "/static/js/login.js"):
            self.assertEqual(request(path)[0], 200)

    def test_username_login_and_authenticated_dashboard(self):
        self.assertEqual(self.client.login(identifier="FIXTURE-OWNER")[0], 200)
        status, headers, body = self.client.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b"AI Fix Assistant", body)
        self.assertIn(b"logout-button", body)
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(self.client.request("/api/scans")[0], 200)
        self.assertEqual(self.client.request("/openapi.json")[0], 200)

    def test_email_login(self):
        self.assertEqual(self.client.login(identifier="FIXTURE@example.invalid")[0], 200)

    def test_invalid_credentials_generic_and_no_session_granted(self):
        messages = []
        for identifier, password in (("unknown", TEST_PASSWORD), ("fixture-owner", "incorrect password")):
            status, _, body = self.client.login(identifier=identifier, password=password)
            self.assertEqual(status, 401)
            messages.append(json.loads(body)["detail"])
            self.assertEqual(self.client.request("/api/scans")[0], 401)
        self.assertEqual(messages[0], messages[1])

    def test_cookie_settings_http_and_https(self):
        status, headers, _ = self.client.request("/api/auth/session")
        cookie = headers["set-cookie"].lower()
        self.assertEqual(status, 200)
        for expected in ("httponly", "samesite=strict", "path=/", "max-age=600"):
            self.assertIn(expected, cookie)
        self.assertNotIn("domain=", cookie)
        self.assertNotIn("secure", cookie)
        self.sign_in()
        _, headers, _ = request("/api/auth/session", scheme="https")
        self.assertIn("Secure", headers["set-cookie"])

    def test_login_rotates_nonce_cookie_and_csrf(self):
        self.client.request("/api/auth/session")
        old_cookie, old_csrf = self.client.cookie, self.client.csrf
        self.sign_in()
        self.assertNotEqual(self.client.cookie, old_cookie)
        self.assertNotEqual(self.client.csrf, old_csrf)
        self.assertEqual(request("/api/scans", headers=[(b"cookie", old_cookie.encode())])[0], 401)
        with self.store.connection() as connection:
            rows = connection.execute("SELECT token_hash FROM sessions").fetchall()
        token = self.client.cookie.split("=", 1)[1]
        self.assertIn(auth.token_hash(token), [row[0] for row in rows])
        self.assertNotIn(token, [row[0] for row in rows])

    def test_login_requires_csrf_and_matching_origin(self):
        self.client.request("/api/auth/session")
        payload = dict(identifier="fixture-owner", password=TEST_PASSWORD)
        self.assertEqual(self.client.request("/api/auth/login", "POST", payload, csrf=False)[0], 403)
        self.assertEqual(self.client.request("/api/auth/login", "POST", payload, origin="https://untrusted.invalid")[0], 403)
        self.assertEqual(self.client.request("/api/auth/login", "POST", payload)[0], 200)

    def test_protected_posts_and_logout_require_csrf(self):
        self.sign_in()
        for path in ("/api/analyze", "/api/ollama/suggest", "/api/auth/logout"):
            with self.subTest(path=path):
                self.assertEqual(self.client.request(path, "POST", {}, csrf=False)[0], 403)
        self.assertEqual(self.client.request("/api/scans")[0], 200)
        bad = [(b"cookie", self.client.cookie.encode()), (b"x-csrf-token", b"x" * 43)]
        self.assertEqual(request("/api/auth/logout", "POST", headers=bad)[0], 403)

    def test_csrf_token_from_another_session_is_rejected(self):
        self.sign_in()
        other = Client()
        other.request("/api/auth/session")
        headers = [(b"cookie", self.client.cookie.encode()), (b"x-csrf-token", other.csrf.encode())]
        self.assertEqual(request("/api/auth/logout", "POST", headers=headers)[0], 403)

    def test_logout_invalidates_server_session_and_replay(self):
        self.sign_in()
        stolen_headers = self.client.headers()
        status, headers, _ = self.client.request("/api/auth/logout", "POST")
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", headers["set-cookie"])
        self.assertIsNone(self.client.cookie)
        self.assertEqual(request("/api/scans", headers=stolen_headers)[0], 401)
        self.assertEqual(request("/api/auth/logout", "POST", headers=stolen_headers)[0], 401)

    def test_idle_expiry(self):
        self.sign_in()
        now = auth.time.time()
        with patch.object(auth.time, "time", return_value=now+auth.IDLE_SECONDS+1):
            self.assertEqual(self.client.request("/api/scans")[0], 401)

    def test_absolute_expiry_even_with_recent_activity(self):
        self.sign_in()
        future = auth.time.time()+auth.ABSOLUTE_SECONDS+1
        with self.store.connection(write=True) as connection:
            connection.execute("UPDATE sessions SET last_seen=?", (future,))
        with patch.object(auth.time, "time", return_value=future):
            self.assertEqual(self.client.request("/api/scans")[0], 401)

    def test_login_rate_limit_persists_across_nonce_sessions_and_expires(self):
        for index in range(auth.MAX_ATTEMPTS):
            self.assertEqual(Client().login(password="wrong password")[0], 401)
        status, headers, _ = self.client.login()
        self.assertEqual(status, 429)
        self.assertGreater(int(headers["retry-after"]), 0)
        now = auth.time.time()
        with patch.object(auth.time, "time", return_value=now+auth.ATTEMPT_WINDOW+1):
            self.assertEqual(Client().login()[0], 200)

    def test_argon2id_hash_salt_and_password_limits(self):
        with self.store.connection() as connection:
            encoded = connection.execute("SELECT password_hash FROM owner").fetchone()[0]
        self.assertTrue(encoded.startswith("$argon2id$"))
        self.assertNotEqual(encoded, TEST_PASSWORD)
        self.assertNotEqual(encoded, auth.password_hash(TEST_PASSWORD))
        self.assertTrue(auth.HASHER.verify(encoded, TEST_PASSWORD))
        for password in ("short", "x" * 1025, "x" * 12 + "\x00"):
            with self.subTest(length=len(password)), self.assertRaises(auth.AuthError):
                auth.password_hash(password)

    def test_login_validation_never_echoes_password(self):
        self.client.request("/api/auth/session")
        secret = "private-test-only-" * 100
        status, _, body = self.client.request("/api/auth/login", "POST", dict(identifier="fixture-owner", password=secret))
        self.assertEqual(status, 422)
        self.assertNotIn(secret.encode(), body)
        self.assertNotIn(b'"input"', body)

    def test_second_owner_refused_and_history_preserved_on_password_reset(self):
        self.sign_in()
        with self.assertRaises(auth.AuthError):
            self.store.create_owner("different-owner", None, TEST_PASSWORD)
        result = dict(project_path=str(self.root/"synthetic"), summary=dict(partial=False), findings=[], skipped_files=[], recommendations=[], warnings=[], limitations=[])
        now = datetime.now(timezone.utc)
        history.save_scan(result, started_at=now, completed_at=now, db_path=self.history_db)
        original = self.history_db.read_bytes()
        self.store.reset_password("fixture-owner", "New-synthetic-passphrase-29!")
        self.assertEqual(self.client.request("/api/scans")[0], 401)
        self.assertEqual(Client().login(password="New-synthetic-passphrase-29!")[0], 200)
        self.assertEqual(self.history_db.read_bytes(), original)

    def test_storage_failures_fail_closed(self):
        self.sign_in()
        with patch.object(auth.Store, "session", side_effect=auth.AuthError(503, "Authentication storage is unavailable.")):
            self.assertEqual(self.client.request("/api/scans")[0], 503)
        self.assertEqual(self.client.request("/api/scans")[0], 200)

    def test_malformed_tokens_rejected_and_auth_storage_outside_history(self):
        for value in ("", "bad", "x" * 500):
            self.assertIsNone(self.store.session(value))
        self.assertNotEqual(self.db, self.history_db)
        self.assertFalse(self.history_db.exists())

    def test_reopen_store_restores_session(self):
        self.sign_in()
        token = self.client.cookie.split("=", 1)[1]
        self.assertTrue(auth.Store(self.db).session(token)["authenticated"])

    def test_setup_cli_create_and_refuse_overwrite_without_exposing_password(self):
        other = self.root/"cli-auth.sqlite3"
        output = io.StringIO()
        with patch("builtins.input", side_effect=["cli-owner", ""]), patch.object(auth_setup.getpass, "getpass", return_value=TEST_PASSWORD), redirect_stdout(output):
            self.assertEqual(auth_setup.main(["create-owner", "--database", str(other)]), 0)
        self.assertTrue(auth.Store(other).configured())
        with patch("builtins.input", side_effect=AssertionError("Do not prompt before refusing")), redirect_stdout(output):
            self.assertEqual(auth_setup.main(["create-owner", "--database", str(other)]), 1)
        self.assertNotIn(TEST_PASSWORD, output.getvalue())

    def test_setup_cli_mismatch_and_reset_cancel_do_not_change_owner(self):
        other = self.root/"cancelled-auth.sqlite3"
        with patch("builtins.input", side_effect=["cli-owner", ""]), patch.object(auth_setup.getpass, "getpass", side_effect=[TEST_PASSWORD, "different"]), redirect_stdout(io.StringIO()):
            self.assertEqual(auth_setup.main(["create-owner", "--database", str(other)]), 1)
        self.assertFalse(other.exists())
        before = self.db.read_bytes()
        with patch("builtins.input", side_effect=["fixture-owner", "CANCEL"]), redirect_stdout(io.StringIO()):
            self.assertEqual(auth_setup.main(["reset-password", "--database", str(self.db)]), 1)
        self.assertEqual(self.db.read_bytes(), before)

    def test_setup_refuses_history_database(self):
        with history._connection(self.history_db) as connection, connection:
            connection.execute("CREATE TABLE scans (id INTEGER)")
        before = self.history_db.read_bytes()
        with self.assertRaises(auth.AuthError):
            auth.Store(self.history_db).create_owner("test-owner", None, TEST_PASSWORD)
        self.assertEqual(self.history_db.read_bytes(), before)

    def test_malformed_password_text_does_not_crash_or_echo(self):
        self.client.request("/api/auth/session")
        malformed = chr(0xd800) * 12
        with self.assertRaises(auth.AuthError):
            auth.password_hash(malformed)
        status, _, body = self.client.request("/api/auth/login", "POST", dict(identifier="fixture-owner", password=malformed))
        # Pydantic rejects lone surrogate text before password verification.
        self.assertEqual(status, 422)
        self.assertEqual(json.loads(body)["detail"], "Enter a username/email and a password within the allowed lengths.")
        self.assertNotIn(b'"input"', body)
        with self.assertRaises(auth.AuthError) as caught:
            self.store.login(None, "fixture-owner", malformed)
        self.assertEqual(caught.exception.status, 401)

    def test_unicode_password_login_without_history_access(self):
        unicode_password = "Synthetic-" + chr(0x0394) * 16
        self.store.reset_password("fixture-owner", unicode_password)
        self.assertEqual(self.client.login(password=unicode_password)[0], 200)
        self.assertFalse(self.history_db.exists())

    def test_setup_cli_password_reset_revokes_sessions(self):
        self.sign_in()
        with patch("builtins.input", side_effect=["fixture-owner", "RESET"]), patch.object(auth_setup.getpass, "getpass", return_value="Recovered-synthetic-password-72!"), redirect_stdout(io.StringIO()):
            self.assertEqual(auth_setup.main(["reset-password", "--database", str(self.db)]), 0)
        self.assertEqual(self.client.request("/api/scans")[0], 401)
        self.assertEqual(Client().login(password="Recovered-synthetic-password-72!")[0], 200)
