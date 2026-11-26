"""Single-owner authentication. Separate SQLite store; no history/source/AI access."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import time

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError, InvalidHashError

COOKIE = "codepulse_session"
IDLE_SECONDS = 30 * 60
ABSOLUTE_SECONDS = 8 * 60 * 60
PRELOGIN_SECONDS = 10 * 60
ATTEMPT_WINDOW = 5 * 60
MAX_ATTEMPTS = 5
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
HASHER = PasswordHasher()  # Library Argon2id defaults, including random salts.


class AuthError(Exception):
    def __init__(self, status, detail, retry_after=None):
        super().__init__(detail)
        self.status, self.detail, self.retry_after = status, detail, retry_after


def database_path(override=None):
    configured = override if override is not None else os.environ.get("CODEPULSE_AUTH_DB")
    if configured is not None:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise AuthError(503, "Authentication database must use an absolute path.")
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
    return base / "CodePulse-AI" / "auth.sqlite3"


def password_hash(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 1024 or "\x00" in password:
        raise AuthError(400, "Use a password of 12 to 1,024 characters, without null characters.")
    try:
        password.encode("utf-8")
    except UnicodeError as exc:
        raise AuthError(400, "Password contains unsupported text encoding.") from exc
    return HASHER.hash(password)


def token_hash(token):
    if not isinstance(token, str) or TOKEN.fullmatch(token) is None:
        return None
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class Store:
    def __init__(self, path=None):
        self.path = database_path(path)

    @contextmanager
    def connection(self, *, write=False):
        # Runtime connections never create databases. Only the explicit CLI does.
        connection = None
        try:
            connection = sqlite3.connect(self.path.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=2)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            with connection:
                yield connection
        except (sqlite3.Error, OSError, ValueError) as exc:
            raise AuthError(503, "Authentication storage is unavailable. Check the local setup and retry.") from exc
        finally:
            if connection is not None:
                connection.close()

    def configured(self):
        try:
            if not self.path.is_file():
                return False
        except OSError as exc:
            raise AuthError(503, "Authentication storage is unavailable.") from exc
        with self.connection() as connection:
            return connection.execute("SELECT 1 FROM owner WHERE id=1").fetchone() is not None

    def create_owner(self, username, email, password):
        username = username.strip()
        email = email.strip().casefold() if email else None
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{2,63}", username):
            raise AuthError(400, "Username must be 3-64 letters, digits, dots, underscores or hyphens.")
        if email and (len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email)):
            raise AuthError(400, "Enter a valid optional email address.")
        encoded = password_hash(password)
        connection = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.path, timeout=2)
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if tables - {"owner", "sessions", "login_attempts"}:
                    raise AuthError(409, "Refusing to use a database containing unrelated tables.")
                if connection.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
                    raise AuthError(409, "Unsupported authentication schema; no changes made.")
                connection.execute("CREATE TABLE IF NOT EXISTS owner (id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL, email TEXT, password_hash TEXT NOT NULL)")
                connection.execute("CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, csrf TEXT NOT NULL, authenticated INTEGER NOT NULL CHECK(authenticated IN (0,1)), created REAL NOT NULL, last_seen REAL NOT NULL, expires REAL NOT NULL)")
                connection.execute("CREATE INDEX IF NOT EXISTS session_expiry ON sessions(expires)")
                connection.execute("CREATE TABLE IF NOT EXISTS login_attempts (id INTEGER PRIMARY KEY CHECK(id=1), count INTEGER NOT NULL, window_start REAL NOT NULL)")
                if connection.execute("SELECT 1 FROM owner").fetchone():
                    raise AuthError(409, "An owner already exists. Use the explicit reset-password command instead.")
                connection.execute("INSERT INTO owner VALUES (1,?,?,?)", (username, email, encoded))
                connection.execute("PRAGMA user_version=1")
        except (sqlite3.Error, OSError) as exc:
            raise AuthError(503, "Owner setup failed; check the authentication database location.") from exc
        finally:
            if connection is not None:
                connection.close()

    def reset_password(self, username, password):
        encoded = password_hash(password)
        with self.connection(write=True) as connection:
            connection.execute("BEGIN IMMEDIATE")
            owner = connection.execute("SELECT username FROM owner WHERE id=1").fetchone()
            if not owner or owner["username"].casefold() != username.strip().casefold():
                raise AuthError(400, "Owner username did not match; nothing changed.")
            connection.execute("UPDATE owner SET password_hash=? WHERE id=1", (encoded,))
            connection.execute("DELETE FROM sessions")
            connection.execute("DELETE FROM login_attempts")

    @staticmethod
    def insert_session(connection, authenticated, now):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        expires = now + (ABSOLUTE_SECONDS if authenticated else PRELOGIN_SECONDS)
        connection.execute("DELETE FROM sessions WHERE expires<=? OR (authenticated=1 AND last_seen<=?)", (now, now-IDLE_SECONDS))
        # Bound nonce/session accumulation in this single-owner local service.
        connection.execute("DELETE FROM sessions WHERE token_hash IN (SELECT token_hash FROM sessions ORDER BY created DESC LIMIT -1 OFFSET 99)")
        connection.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?)", (token_hash(token), csrf, int(authenticated), now, now, expires))
        return dict(token=token, csrf=csrf, authenticated=authenticated, expires=expires)

    def new_prelogin(self):
        with self.connection(write=True) as connection:
            return self.insert_session(connection, False, time.time())

    def session(self, token, *, touch=False):
        digest = token_hash(token)
        if digest is None:
            return None
        now = time.time()
        with self.connection(write=touch) as connection:
            row = connection.execute("SELECT * FROM sessions WHERE token_hash=?", (digest,)).fetchone()
            if row is None or row["expires"] <= now or (row["authenticated"] and row["last_seen"] + IDLE_SECONDS <= now):
                return None
            if touch and row["authenticated"]:
                connection.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (now, digest))
            return dict(row)

    def login(self, token, identifier, password):
        try:
            password.encode("utf-8")
        except UnicodeError as exc:
            raise AuthError(401, "Invalid username/email or password.") from exc
        now = time.time()
        outcome = None
        with self.connection(write=True) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM sessions WHERE token_hash=?", (token_hash(token),)).fetchone()
            if not row or row["authenticated"] or row["expires"] <= now:
                raise AuthError(403, "Login session expired. Reload the login page and try again.")
            attempt = connection.execute("SELECT * FROM login_attempts WHERE id=1").fetchone()
            count, started = (attempt["count"], attempt["window_start"]) if attempt and attempt["window_start"] + ATTEMPT_WINDOW > now else (0, now)
            if count >= MAX_ATTEMPTS:
                raise AuthError(429, "Too many login attempts. Wait five minutes before trying again.", max(1, int(started+ATTEMPT_WINDOW-now)))
            connection.execute("INSERT OR REPLACE INTO login_attempts VALUES (1,?,?)", (count+1, started))
            owner = connection.execute("SELECT * FROM owner WHERE id=1").fetchone()
            if not owner:
                raise AuthError(503, "Create the local owner account using the setup command first.")
            try:
                verified = HASHER.verify(owner["password_hash"], password)
            except VerifyMismatchError:
                verified = False
            except (VerificationError, InvalidHashError) as exc:
                raise AuthError(503, "The account password record is unavailable. Use the local recovery procedure.") from exc
            matched = identifier.strip().casefold() in {owner["username"].casefold(), owner["email"]}
            if verified and matched:
                if HASHER.check_needs_rehash(owner["password_hash"]):
                    connection.execute("UPDATE owner SET password_hash=? WHERE id=1", (HASHER.hash(password),))
                connection.execute("DELETE FROM login_attempts")
                connection.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
                outcome = self.insert_session(connection, True, now)
                outcome["username"] = owner["username"]
        # Raise AFTER commit, preserving the failed-attempt counter.
        if outcome is None:
            raise AuthError(401, "Invalid username/email or password.")
        return outcome

    def logout(self, token):
        with self.connection(write=True) as connection:
            connection.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
