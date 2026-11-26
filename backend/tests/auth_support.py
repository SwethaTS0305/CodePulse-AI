"""Real login/session helpers using ONLY an explicitly supplied temporary auth DB."""
import asyncio
from http.cookies import SimpleCookie
import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from app import auth, main

TEST_PASSWORD = "Synthetic-test-only-passphrase-91!"


def request(path, method="GET", payload=None, headers=(), host="127.0.0.1:8000", origin=None, client="127.0.0.1", scheme="http"):
    parsed = urlsplit(path)
    body = json.dumps(payload).encode() if payload is not None else b""
    request_headers = [(b"host", host.encode()), (b"content-type", b"application/json"), *headers]
    if origin is not None:
        request_headers.append((b"origin", origin.encode()))
    scope = dict(type="http", asgi={"version": "3.0", "spec_version": "2.4"}, http_version="1.1",
                 method=method, scheme=scheme, path=parsed.path, raw_path=parsed.path.encode(),
                 query_string=parsed.query.encode(), root_path="", headers=request_headers,
                 server=("127.0.0.1", 8000), client=(client, 1234))
    messages = []
    delivered = False
    async def receive():
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()
    async def send(message):
        messages.append(message)
    asyncio.run(main.app(scope, receive, send))
    start = next(m for m in messages if m["type"] == "http.response.start")
    return start["status"], {k.decode(): v.decode() for k, v in start["headers"]}, b"".join(m.get("body", b"") for m in messages)


class Client:
    def __init__(self):
        self.cookie = None
        self.csrf = None

    def request(self, path, method="GET", payload=None, *, csrf=True, **kwargs):
        headers = []
        if self.cookie:
            headers.append((b"cookie", self.cookie.encode()))
        if csrf and self.csrf:
            headers.append((b"x-csrf-token", self.csrf.encode()))
        status, response_headers, body = request(path, method, payload, headers, **kwargs)
        if "set-cookie" in response_headers:
            cookies = SimpleCookie(response_headers["set-cookie"])
            morsel = cookies.get(auth.COOKIE)
            if morsel:
                self.cookie = auth.COOKIE + "=" + morsel.value if morsel.value else None
        if "application/json" in response_headers.get("content-type", ""):
            data = json.loads(body)
            if "csrf_token" in data:
                self.csrf = data["csrf_token"]
        return status, response_headers, body

    def login(self, identifier="fixture-owner", password=TEST_PASSWORD):
        status, _, body = self.request("/api/auth/session")
        if status != 200:
            raise AssertionError((status, body))
        result = self.request("/api/auth/login", "POST", dict(identifier=identifier, password=password))
        if result[0] == 200:
            self.request("/api/auth/session")  # Obtain rotated CSRF token.
        return result

    def headers(self):
        return [(b"cookie", self.cookie.encode()), (b"x-csrf-token", self.csrf.encode())]


def authenticated_headers(case, directory, *, class_scope=False):
    database = Path(directory) / "isolated-auth.sqlite3"
    auth.Store(database).create_owner("fixture-owner", "fixture@example.invalid", TEST_PASSWORD)
    patcher = patch.object(main.app.state, "auth_db_path", database, create=True)
    patcher.start()
    (case.addClassCleanup if class_scope else case.addCleanup)(patcher.stop)
    client = Client()
    status, _, body = client.login()
    if status != 200:
        raise AssertionError((status, body))
    return client.headers()
