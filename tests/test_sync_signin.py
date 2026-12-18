"""Syncing carries on with cookies.txt when YouTube Music signs out the pasted headers."""

import os
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("DEEPCUT_DEMO", "1")
os.environ.setdefault("DEEPCUT_CONFIG", tempfile.mkdtemp())

from requests.structures import CaseInsensitiveDict  # noqa: E402
from ytmusicapi.auth.auth_parse import determine_auth_type  # noqa: E402
from ytmusicapi.auth.types import AuthType  # noqa: E402
from ytmusicapi.helpers import sapisid_from_cookie  # noqa: E402

from app import ytm  # noqa: E402
from app.db import DB  # noqa: E402
from app.demo import FakeYTMusic  # noqa: E402

# What ytmusicapi raised for the real failure: YT Music sent the page a signed-out visitor sees.
SIGNED_OUT_ERROR = KeyError(
    "Unable to find 'twoColumnBrowseResultsRenderer' using path [...] on {'singleColumnBrowseResultsRenderer': "
    "{... 'text': 'Sign in to listen to your liked tracks' ... 'signInEndpoint': {'hack': True} ...}}"
)


def cookie_file(tmp: Path, lines: list[str]) -> Path:
    p = tmp / "cookies.txt"
    p.write_text("# Netscape HTTP Cookie File\n" + "\n".join(lines) + "\n")
    return p


def test_signed_out_page_reads_as_signed_out():
    assert ytm.is_signed_out(SIGNED_OUT_ERROR)
    assert ytm.friendly_error(SIGNED_OUT_ERROR) == ytm.AUTH_EXPIRED
    assert not ytm.is_signed_out(KeyError("Unable to find 'musicShelfRenderer'"))


def test_headers_from_cookiefile():
    tmp = Path(tempfile.mkdtemp())
    future, past = int(time.time()) + 86400, int(time.time()) - 86400
    p = cookie_file(tmp, [
        f".youtube.com\tTRUE\t/\tTRUE\t{future}\t__Secure-3PAPISID\tabc",
        f"#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t{future}\tSID\tsid1",
        f".youtube.com\tTRUE\t/\tTRUE\t{past}\tOLD\tgone",
        f".google.com\tTRUE\t/\tTRUE\t{future}\tNID\tnot-for-youtube",
        f".youtube.com\tTRUE\t/\tTRUE\t0\tPREF\tsession",
    ])
    h = ytm.headers_from_cookiefile(p, {"X-Goog-AuthUser": "1", "X-Goog-PageId": "123"})
    jar = dict(kv.split("=", 1) for kv in h["cookie"].split("; "))
    assert jar == {"__Secure-3PAPISID": "abc", "SID": "sid1", "PREF": "session"}
    assert (h["x-goog-authuser"], h["x-goog-pageid"]) == ("1", "123")  # the same Google account as the headers
    # ytmusicapi takes it as browser headers, signed with the cookie's SAPISID
    assert determine_auth_type(CaseInsensitiveDict(h)) == AuthType.BROWSER
    assert sapisid_from_cookie(h["cookie"]) == "abc"

    no_sapisid = cookie_file(tmp, [f".youtube.com\tTRUE\t/\tTRUE\t{future}\tSID\tsid1"])
    assert ytm.headers_from_cookiefile(no_sapisid) is None
    assert ytm.headers_from_cookiefile(tmp / "missing.txt") is None


class SignedOut:
    def get_library_songs(self, limit=None):
        raise SIGNED_OUT_ERROR


def run_sync(syncer):
    assert syncer.start({}, full=False)
    for _ in range(200):
        if not syncer.status["running"]:
            break
        time.sleep(0.02)
    return syncer.status


def test_sync_switches_to_cookies_when_headers_are_signed_out():
    db = DB(Path(tempfile.mkdtemp()) / "deepcut.db")
    clients = [SignedOut(), FakeYTMusic()]
    switched = threading.Event()

    def on_signed_out():
        switched.set()
        return True

    st = run_sync(ytm.Syncer(db, lambda: clients.pop(0), on_signed_out))
    assert switched.is_set()
    assert st["stage"] == "done" and st["error"] is None
    assert db.q("SELECT COUNT(*) n FROM tracks WHERE in_library=1")[0]["n"] > 0

    # Nothing else to try: a readable error, not ytmusicapi's
    st = run_sync(ytm.Syncer(db, SignedOut, lambda: False))
    assert st["stage"] == "failed" and st["error"] == ytm.AUTH_EXPIRED


def test_space_moves_to_cookies_and_back(monkeypatch):
    from app import config
    from app.spaces import Space

    monkeypatch.setattr(config, "DEMO", False)
    made = []
    monkeypatch.setattr("app.spaces.make_client", lambda auth, demo, cookie_headers=None: made.append(cookie_headers) or object())
    root = Path(tempfile.mkdtemp())
    monkeypatch.setattr(config, "CONFIG_DIR", root)
    sp = Space({"id": 99, "data_dir": "u99"}, lambda s, v: None, None)
    assert sp.sync_via() is None and not sp.connected

    sp.auth_file.write_text('{"cookie": "x=1", "authorization": "SAPISIDHASH 0_0"}')
    assert sp.sync_via() == "headers"
    assert sp._signed_out() is False  # no cookies.txt to fall back on
    sp.db.put("headers_signed_out", None)

    future = int(time.time()) + 86400
    cookie_file(sp.dir, [f".youtube.com\tTRUE\t/\tTRUE\t{future}\t__Secure-3PAPISID\tabc"])
    assert sp.sync_via() == "headers"  # pasted headers come first while they work
    sp.client()
    assert made[-1] is None
    assert sp._signed_out() is True
    assert sp.sync_via() == "cookies"
    sp.client()
    assert "__Secure-3PAPISID=abc" in made[-1]["cookie"]
    assert sp._signed_out() is False  # cookies.txt signed out too: nothing left to try

    sp.auth_file.unlink()
    sp.db.put("headers_signed_out", None)
    assert sp.sync_via() == "cookies" and sp.connected  # a cookies.txt alone is enough
    sp.close()
