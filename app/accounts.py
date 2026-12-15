"""User accounts, modelled on audiobookshelf's.

Four account types:
  root   the first account, made when the server is set up. Like admin, but no one else can edit it.
  admin  manages users (add, edit, disable, delete, reset passwords).
  user   an ordinary account.
  guest  like user, but can't change their own password.

Each account has its own YouTube Music connection and its own data (see spaces.py). This module
only knows about accounts and sign-in sessions, kept in server.db next to everyone's data.

Passwords are stored as scrypt hashes. Sign-in sessions are random tokens; only their SHA-256 is
stored, so a copy of server.db doesn't let anyone sign in.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

ROLES = ("root", "admin", "user", "guest")
USERNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
MIN_PASSWORD = 8
REMEMBER = 30 * 86400  # "Remember me"
SHORT = 12 * 3600  # otherwise: until the browser closes, and at most this long
MAX_FAILS, FAIL_WINDOW = 8, 15 * 60  # sign-in attempts per username, and per address

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  pw TEXT NOT NULL,                        -- scrypt$n$r$p$salt$hash
  role TEXT NOT NULL,
  disabled INTEGER NOT NULL DEFAULT 0,
  data_dir TEXT NOT NULL,                  -- relative to the config folder; '' = the folder itself
  created REAL NOT NULL,
  last_seen REAL
);
CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY,                  -- sha256 of the cookie value
  user_id INTEGER NOT NULL,
  created REAL NOT NULL,
  expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS song_facts(     -- facts about songs that aren't personal, shared by everyone
  video_id TEXT PRIMARY KEY,
  ai INTEGER, ai_checked REAL,             -- YouTube's AI label (1 yes, 0 no)
  loudness REAL                            -- dB above YouTube's loudness target
);
"""


class AccountError(ValueError):
    """Something the person can fix: shown to them as is."""


def hash_password(pw: str, *, n: int = 2**14) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=n, r=8, p=1, dklen=32)
    return f"scrypt${n}$8$1${salt.hex()}${h.hex()}"


def check_password(pw: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, h = stored.split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(h) // 2)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got.hex(), h)


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def public(u) -> dict:
    """An account as the API shows it (never the password hash)."""
    d = dict(u)
    d.pop("pw", None)
    d["disabled"] = bool(d["disabled"])
    return d


class Accounts:
    def __init__(self, path: Path | str):
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()
        self._fails: dict[str, list[float]] = {}
        # wrong passwords take as long as right ones, so timing doesn't reveal which usernames exist
        self._dummy = hash_password(secrets.token_hex(8))

    # -- plumbing -------------------------------------------------------------------
    def q(self, sql, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def x(self, sql, args=()):
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    # -- accounts -------------------------------------------------------------------
    def count(self) -> int:
        return self.q("SELECT COUNT(*) n FROM users")[0]["n"]

    def get(self, uid: int) -> dict | None:
        r = self.q("SELECT * FROM users WHERE id=?", (uid,))
        return dict(r[0]) if r else None

    def by_name(self, username: str) -> dict | None:
        r = self.q("SELECT * FROM users WHERE username=?", (username.strip(),))
        return dict(r[0]) if r else None

    def all(self) -> list[dict]:
        order = "CASE role WHEN 'root' THEN 0 WHEN 'admin' THEN 1 WHEN 'user' THEN 2 ELSE 3 END"
        return [dict(r) for r in self.q(f"SELECT * FROM users ORDER BY {order}, username COLLATE NOCASE")]

    @staticmethod
    def check_username(username: str) -> str:
        username = (username or "").strip()
        if not USERNAME.match(username):
            raise AccountError("Usernames are 1–32 letters, numbers, dots, dashes or underscores, starting with a letter or number.")
        return username

    @staticmethod
    def check_new_password(pw: str) -> str:
        if len(pw or "") < MIN_PASSWORD:
            raise AccountError(f"Passwords need at least {MIN_PASSWORD} characters.")
        if len(pw) > 256:
            raise AccountError("That password is too long.")
        return pw

    def create(self, username: str, password: str, role: str) -> dict:
        username = self.check_username(username)
        self.check_new_password(password)
        if role not in ROLES:
            raise AccountError("Unknown account type.")
        with self.lock:
            if role == "root" and self.q("SELECT 1 FROM users WHERE role='root'"):
                raise AccountError("There's already a root account.")
            if self.by_name(username):
                raise AccountError(f"There's already an account called “{username}”.")
            first = self.count() == 0
            cur = self.x(
                "INSERT INTO users(username,pw,role,data_dir,created) VALUES(?,?,?,?,?)",
                (username, hash_password(password), role, "", time.time()),
            )
            uid = cur.lastrowid
            # The first account keeps the data that's already in the config folder, so upgrading a
            # one-person install hands everything to its owner. Everyone else gets their own folder.
            if not first:
                self.x("UPDATE users SET data_dir=? WHERE id=?", (f"users/{uid}", uid))
        return self.get(uid)

    def update(self, uid: int, *, username=None, role=None, disabled=None, password=None) -> dict:
        u = self.get(uid)
        if not u:
            raise AccountError("No such account.")
        if username is not None and username.strip() != u["username"]:
            username = self.check_username(username)
            other = self.by_name(username)
            if other and other["id"] != uid:
                raise AccountError(f"There's already an account called “{username}”.")
            self.x("UPDATE users SET username=? WHERE id=?", (username, uid))
        if role is not None and role != u["role"]:
            if "root" in (role, u["role"]) or role not in ROLES:
                raise AccountError("The root account's type can't be changed, and there's only one.")
            self.x("UPDATE users SET role=? WHERE id=?", (role, uid))
        if disabled is not None:
            if disabled and u["role"] == "root":
                raise AccountError("The root account can't be disabled.")
            self.x("UPDATE users SET disabled=? WHERE id=?", (1 if disabled else 0, uid))
            if disabled:
                self.end_sessions(uid)
        if password is not None:
            self.check_new_password(password)
            self.x("UPDATE users SET pw=? WHERE id=?", (hash_password(password), uid))
        return self.get(uid)

    def delete(self, uid: int):
        u = self.get(uid)
        if not u:
            raise AccountError("No such account.")
        if u["role"] == "root":
            raise AccountError("The root account can't be deleted.")
        self.end_sessions(uid)
        self.x("DELETE FROM users WHERE id=?", (uid,))

    # -- signing in -----------------------------------------------------------------
    def _limited(self, key: str, now: float) -> bool:
        hits = [t for t in self._fails.get(key, []) if now - t < FAIL_WINDOW]
        self._fails[key] = hits
        return len(hits) >= MAX_FAILS

    def authenticate(self, username: str, password: str, address: str = "") -> dict:
        """The account for these details, or AccountError. Repeated failures lock that username
        (and that address) out for a while, so passwords can't be guessed quickly."""
        now = time.time()
        keys = ["u:" + (username or "").strip().casefold(), "a:" + address]
        if any(self._limited(k, now) for k in keys):
            raise AccountError("Too many wrong passwords. Wait 15 minutes, then try again.")
        u = self.by_name(username or "")
        ok = check_password(password or "", u["pw"] if u else self._dummy)
        if not (u and ok):
            for k in keys:
                self._fails.setdefault(k, []).append(now)
            raise AccountError("Wrong username or password.")
        if u["disabled"]:
            raise AccountError("This account is disabled. Ask whoever runs this server.")
        self._fails.pop(keys[0], None)
        return u

    def new_session(self, uid: int, remember: bool) -> tuple[str, int]:
        """A sign-in token for the cookie, and how long it lasts."""
        token = secrets.token_urlsafe(32)
        life = REMEMBER if remember else SHORT
        now = time.time()
        self.x("INSERT INTO sessions(token,user_id,created,expires) VALUES(?,?,?,?)", (_sha(token), uid, now, now + life))
        self.x("DELETE FROM sessions WHERE expires<?", (now,))
        self.x("UPDATE users SET last_seen=? WHERE id=?", (now, uid))
        return token, life

    def session_user(self, token: str | None) -> dict | None:
        if not token:
            return None
        r = self.q(
            """SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id
               WHERE s.token=? AND s.expires>? AND u.disabled=0""",
            (_sha(token), time.time()),
        )
        if not r:
            return None
        u = dict(r[0])
        if not u["last_seen"] or time.time() - u["last_seen"] > 300:
            self.x("UPDATE users SET last_seen=? WHERE id=?", (time.time(), u["id"]))
        return u

    def end_session(self, token: str | None):
        if token:
            self.x("DELETE FROM sessions WHERE token=?", (_sha(token),))

    def end_sessions(self, uid: int, keep: str | None = None):
        """Sign an account out everywhere (except, optionally, the session in `keep`)."""
        self.x("DELETE FROM sessions WHERE user_id=? AND token!=?", (uid, _sha(keep) if keep else ""))

    # -- shared song facts ----------------------------------------------------------
    def facts(self, vids: list[str]) -> dict[str, dict]:
        if not vids:
            return {}
        out = {}
        for i in range(0, len(vids), 500):
            chunk = vids[i : i + 500]
            for r in self.q(f"SELECT * FROM song_facts WHERE video_id IN ({','.join('?' * len(chunk))})", chunk):
                out[r["video_id"]] = dict(r)
        return out

    def put_fact(self, vid: str, **kw):
        cols = [k for k in ("ai", "ai_checked", "loudness") if k in kw]
        if not cols:
            return
        self.x(
            f"""INSERT INTO song_facts(video_id,{','.join(cols)}) VALUES(?{',?' * len(cols)})
                ON CONFLICT(video_id) DO UPDATE SET {','.join(f'{c}=excluded.{c}' for c in cols)}""",
            (vid, *(kw[c] for c in cols)),
        )
