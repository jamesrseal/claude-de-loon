"""cookies.txt added in Settings: checked, trimmed, stored privately, and only sent securely."""

import os
import tempfile
import time

os.environ.setdefault("DEEPCUT_DEMO", "1")
os.environ.setdefault("DEEPCUT_CONFIG", tempfile.mkdtemp())

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import cookies  # noqa: E402
from app import main  # noqa: E402

OWNER = {"username": "owner", "password": "correct horse", "password2": "correct horse", "remember": "1"}
root = TestClient(main.app)
root.post("/setup" if main.accounts.count() == 0 else "/login", data=OWNER)

LATER = int(time.time()) + 86400 * 300


def line(domain, name, value="v", expires=LATER):
    return "\t".join([domain, "TRUE", "/", "TRUE", str(expires), name, value])


GOOD = "\n".join([
    "# Netscape HTTP Cookie File",
    line(".youtube.com", "SAPISID", "sapisid-secret"),
    "#HttpOnly_" + line(".youtube.com", "__Secure-3PSID", "psid-secret"),
    line(".youtube.com", "PREF", "f6=40000000"),
    line(".google.com", "NID", "nid"),
    line(".bank.example", "session", "bank-secret"),
    "",
])


def test_clean_keeps_only_youtube_and_google():
    content, n = cookies.clean(GOOD)
    assert n == 4
    assert "bank" not in content
    assert "#HttpOnly_.youtube.com" in content and content.startswith("# Netscape HTTP Cookie File")


@pytest.mark.parametrize("text, msg", [
    ('[{"domain": ".youtube.com"}]', "JSON"),
    ("just some text\twith tabs", "Netscape"),
    (line(".example.com", "SID"), "no YouTube cookies"),
    (line(".youtube.com", "PREF"), "aren't signed in"),
    (line(".youtube.com", "SAPISID", expires=1000), "expired"),
    ("x" * (cookies.MAX_BYTES + 1), "too big"),
])
def test_clean_explains_what_is_wrong(text, msg):
    with pytest.raises(cookies.CookieError, match=msg):
        cookies.clean(text)


def test_session_cookies_count_as_live():
    cookies.clean(line(".youtube.com", "SAPISID", expires=0))


@pytest.mark.parametrize("scheme, host, headers, ok", [
    ("http", "192.168.1.136", {}, True),  # straight from the home network
    ("http", "127.0.0.1", {}, True),
    ("http", "10.0.0.5", {}, True),
    ("http", "8.8.8.8", {}, False),  # port opened to the internet, no HTTPS
    ("https", "8.8.8.8", {}, True),
    ("http", "172.17.0.2", {"x-forwarded-proto": "https", "x-forwarded-for": "8.8.8.8"}, True),  # proxy with HTTPS
    ("http", "172.17.0.2", {"x-forwarded-proto": "http", "x-forwarded-for": "8.8.8.8"}, False),  # proxy over plain HTTP
    ("http", "172.17.0.2", {"x-forwarded-for": "8.8.8.8"}, False),  # proxy that doesn't say
])
def test_upload_only_travels_securely(scheme, host, headers, ok):
    assert cookies.upload_allowed(scheme, host, headers) is ok


def test_add_and_remove_through_settings():
    sp = main.spaces.get(1)
    r = root.post("/api/cookies", json={"text": GOOD})
    assert r.status_code == 200, r.text
    assert "secret" not in r.text  # only a summary comes back
    saved = sp.cookies_file.read_text()
    assert "sapisid-secret" in saved and "bank-secret" not in saved
    if os.name != "nt":
        assert (sp.cookies_file.stat().st_mode & 0o777) == 0o600
    st = root.get("/api/status").json()["cookies"]
    assert st["present"] and st["count"] == 4
    assert "secret" not in root.get("/api/status").text

    assert root.post("/api/cookies", json={"text": '{"no": 1}'}).status_code == 400
    assert sp.cookies_file.read_text() == saved  # a bad file doesn't replace a good one

    assert root.delete("/api/cookies").json()["cookies"] == {"present": False}
    assert not sp.cookies_file.exists()


def test_refused_over_plain_http_through_a_proxy():
    sp = main.spaces.get(1)
    hdr = {"x-forwarded-for": "8.8.8.8", "x-forwarded-proto": "http"}
    r = root.post("/api/cookies", json={"text": GOOD}, headers=hdr)
    assert r.status_code == 403 and "secure" in r.json()["detail"]
    assert not sp.cookies_file.exists()
    assert root.post("/api/setup", json={"headers": "cookie: x"}, headers=hdr).status_code == 403
    ok = root.post("/api/cookies", json={"text": GOOD}, headers={**hdr, "x-forwarded-proto": "https"})
    assert ok.status_code == 200
    root.delete("/api/cookies")


def test_each_account_has_its_own():
    u = root.post("/api/users", json={"username": "cookiefriend", "password": "friend pass 1", "role": "user"}).json()
    friend = TestClient(main.app)
    friend.post("/login", data={"username": "cookiefriend", "password": "friend pass 1"})
    assert friend.post("/api/cookies", json={"text": GOOD}).status_code == 200
    mine, theirs = main.spaces.get(1).cookies_file, main.spaces.get(u["id"]).cookies_file
    assert theirs.exists() and not mine.exists() and theirs != mine
    assert root.get("/api/status").json()["cookies"] == {"present": False}
    root.delete(f"/api/users/{u['id']}")


# ---- noticing when YouTube stops accepting them

from app import stream  # noqa: E402


@pytest.mark.parametrize("messages, private, failed, verdict", [
    (["The provided YouTube account cookies are no longer valid. They have likely been rotated"], False, False, "rejected"),
    (["ERROR: [youtube] abc: Private video. If the owner of this video has granted you access, please sign in."], True, True, "rejected"),
    (["ERROR: [youtube] abc: Private video. please sign in"], False, True, None),  # someone else's private video
    (["ERROR: [youtube] abc: Sign in to confirm you're not a bot"], False, True, "bot"),
    (["ERROR: [youtube] abc: Video unavailable"], False, True, None),
    ([], True, False, None),
])
def test_cookie_verdict(messages, private, failed, verdict):
    assert stream.cookie_verdict(messages, private, failed) == verdict


class FakeYDL:
    """Stands in for yt-dlp: says what `script` says, then succeeds or fails."""
    script = ([], None)
    anonymous_error = None  # how YouTube answers requests without cookies (None: it plays them)
    calls: list = []  # the cookie file of each request (None: anonymous)

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        FakeYDL.calls.append(self.opts.get("cookiefile"))
        if FakeYDL.anonymous_error and not self.opts.get("cookiefile"):
            raise Exception(FakeYDL.anonymous_error)
        warnings, error = FakeYDL.script
        for w in warnings:
            self.opts["logger"].warning(w)
        if error:
            raise Exception(error)
        return {"url": "https://example.invalid/a", "ext": "m4a"}


def test_settings_show_when_cookies_stop_working(monkeypatch):
    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    sp = main.spaces.get(1)
    assert root.post("/api/cookies", json={"text": GOOD}).status_code == 200
    c = root.get("/api/status").json()["cookies"]
    assert c["added"] and c["problem"] is None and c["refreshed"]

    FakeYDL.script = (["The provided YouTube account cookies are no longer valid."], None)
    sp.resolver.resolve("up0", private=True)  # the upload still plays, but the cookies weren't taken
    p = root.get("/api/status").json()["cookies"]["problem"]
    assert p["reason"] == "rejected" and p["at"]

    FakeYDL.script = ([], "ERROR: [youtube] gone: Video unavailable")
    with pytest.raises(Exception):
        sp.resolver.resolve("gone", private=True)
    assert root.get("/api/status").json()["cookies"]["problem"]["reason"] == "rejected"  # unrelated failure changes nothing

    FakeYDL.script = ([], None)
    sp.resolver.resolve("up2", private=True)  # taken again
    assert root.get("/api/status").json()["cookies"]["problem"] is None

    FakeYDL.script = ([], "ERROR: [youtube] up1: Private video. please sign in")
    with pytest.raises(Exception):
        sp.resolver.resolve("up1", private=True)
    assert root.get("/api/status").json()["cookies"]["problem"]["reason"] == "rejected"

    assert root.post("/api/cookies", json={"text": GOOD}).status_code == 200  # a fresh file, a fresh start
    assert root.get("/api/status").json()["cookies"]["problem"] is None
    root.delete("/api/cookies")
    assert sp.db.get("cookies_added") is None and sp.db.get("cookies_problem") is None
    FakeYDL.script = ([], None)


def test_no_cookies_file_no_verdicts(monkeypatch):
    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    sp = main.spaces.get(1)
    FakeYDL.script = (["The provided YouTube account cookies are no longer valid."], None)
    sp.resolver.resolve("song3")  # anonymous playback: nothing to report
    assert sp.db.get("cookies_problem") is None
    FakeYDL.script = ([], None)


def test_cookies_only_when_needed(monkeypatch):
    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    sp = main.spaces.get(1)
    res = sp.resolver
    assert root.post("/api/cookies", json={"text": GOOD}).status_code == 200
    FakeYDL.calls, FakeYDL.script = [], ([], None)

    res.resolve("plain1")  # a regular song plays anonymously
    res.resolve("mine1", private=True)  # your upload needs your account
    assert FakeYDL.calls == [None, str(sp.cookies_file)]

    # YouTube bot-checks anonymous requests: try once without, then with cookies.txt, and keep
    # using it for a while rather than paying for a failed try on every song
    FakeYDL.calls, FakeYDL.anonymous_error = [], "ERROR: [youtube] b1: Sign in to confirm you’re not a bot"
    res.resolve("bot1")
    res.resolve("bot2")
    assert FakeYDL.calls == [None, str(sp.cookies_file), str(sp.cookies_file)]
    FakeYDL.anonymous_error = None
    res.bot_until = 0  # half an hour later: anonymous again
    FakeYDL.calls = []
    res.resolve("plain2")
    assert FakeYDL.calls == [None]

    # an age check also needs a sign-in; other failures don't send your cookies
    FakeYDL.calls, FakeYDL.anonymous_error = [], "ERROR: [youtube] a1: Sign in to confirm your age"
    res.resolve("age1")
    assert FakeYDL.calls == [None, str(sp.cookies_file)] and res.bot_until == 0
    FakeYDL.calls, FakeYDL.anonymous_error = [], "ERROR: [youtube] g1: Video unavailable"
    with pytest.raises(Exception):
        res.resolve("gone1")
    assert FakeYDL.calls == [None]

    root.delete("/api/cookies")  # without a cookies.txt, a bot check is just a failure
    FakeYDL.calls, FakeYDL.anonymous_error = [], "ERROR: [youtube] b3: Sign in to confirm you're not a bot"
    with pytest.raises(Exception):
        res.resolve("bot3")
    assert FakeYDL.calls == [None]
    FakeYDL.anonymous_error, FakeYDL.calls = None, []
