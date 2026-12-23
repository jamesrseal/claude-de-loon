import os
import tempfile
import threading
import time

os.environ["DEEPCUT_DEMO"] = "1"
os.environ["DEEPCUT_CONFIG"] = tempfile.mkdtemp()

from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402

c = TestClient(main.app)
# first run: create the root account (demo mode needs no setup code); `c` stays signed in as it
OWNER = {"username": "owner", "password": "correct horse", "password2": "correct horse", "remember": "1"}
c.post("/setup" if main.accounts.count() == 0 else "/login", data=OWNER)
assert c.get("/api/me").json()["role"] == "root"


def ME():
    """The root account's space: what `c` reads and writes."""
    return main.spaces.get(1)


def _idle(timeout=90):
    """Wait for any sync to finish (generous, so a busy machine doesn't fail the tests)."""
    end = time.time() + timeout
    while ME().syncer.status["running"] and time.time() < end:
        time.sleep(0.05)
    assert not ME().syncer.status["running"], "sync still running"


def _sync():
    _idle()
    assert c.post("/api/sync", json={"full": True}).json()["started"]
    time.sleep(0.05)
    _idle()
    st = c.get("/api/status").json()
    assert st["sync"]["stage"] == "done", st
    return st


def test_end_to_end():
    st = _sync()
    assert st["counts"]["lib"] > 50

    profiles = c.get("/api/profiles").json()
    deep = next(p for p in profiles["profiles"] if p["name"] == "Deep Cuts")

    q = c.post("/api/queue", json={"profile": deep, "n": 10}).json()
    assert len(q["queue"]) == 10 and q["pools"]["library"] > 0
    t = q["queue"][0]

    assert c.post("/api/event", json={"video_id": t["video_id"], "listened": 200, "duration": 210, "skipped": False}).json()["ok"]
    q2 = c.post("/api/queue", json={"profile": deep, "n": 50}).json()["queue"]
    assert t["video_id"] not in {x["video_id"] for x in q2}  # cooldown

    assert c.post("/api/rate", json={"video_id": q2[0]["video_id"], "rating": -1}).json()["rating"] == -1
    assert c.put(f"/api/artist/{q2[1]['artist_id']}/block", json={"blocked": True}).json()["ok"]
    assert c.get("/api/stats").json()["blocked"][0]["id"] == q2[1]["artist_id"]

    mine = {**deep, "temperature": 0.9}
    assert c.put("/api/profiles/Mine", json=mine).json()["temperature"] == 0.9
    assert any(p["name"] == "Mine" for p in c.get("/api/profiles").json()["profiles"])

    seed = c.post("/api/seed", json={"video_id": t["video_id"]}).json()
    assert seed["artist_id"] == t["artist_id"]
    sq = c.post("/api/queue", json={"profile": deep, "n": 10, "seed": seed}).json()["queue"]
    assert sq and all(x["features"]["closeness"] > 0 for x in sq)

    assert c.get("/api/search", params={"q": t["title"][:4]}).json()["tracks"]

    r = c.get(f"/api/stream/{t['video_id']}")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert c.get("/").status_code == 200


HEADERS = (
    "Host: music.youtube.com\nUser-Agent: Mozilla/5.0\nAccept: */*\nContent-Type: application/json\n"
    "X-Goog-AuthUser: 0\nAuthorization: SAPISIDHASH 1700000000_abc\nx-origin: https://music.youtube.com\nCookie: SAPISID=abc/def; __Secure-3PAPISID=abc/def; HSID=x\n"
)


def test_setup_rejects_headers_youtube_refuses(monkeypatch):
    import ytmusicapi

    def refuse(self):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")

    monkeypatch.setattr(ytmusicapi.YTMusic, "get_account_info", refuse)
    r = c.post("/api/setup", json={"headers": HEADERS})
    assert r.status_code == 400 and "didn't accept" in r.json()["detail"]
    assert not ME().auth_file.exists() and not ME().auth_file.with_suffix(".new").exists()


def test_setup_saves_working_headers(monkeypatch):
    import ytmusicapi

    monkeypatch.setattr(ytmusicapi.YTMusic, "get_account_info", lambda self: {"accountName": "Tester"})
    r = c.post("/api/setup", json={"headers": HEADERS})
    assert r.json() == {"ok": True, "account": "Tester"}
    assert ME().auth_file.exists()
    ME().auth_file.unlink()


def test_expired_headers_get_a_readable_sync_error():
    import json

    from app.ytm import AUTH_EXPIRED, friendly_error

    try:
        json.loads("<html>")
    except json.JSONDecodeError as e:
        assert friendly_error(e) == AUTH_EXPIRED
    assert friendly_error(RuntimeError("Not connected yet")) == "Not connected yet"


def test_stream_waits_for_available_at(monkeypatch):
    """YouTube's TV-client URLs 403 until `available_at`; the proxy must wait rather than fail."""
    import httpx

    from app.stream import Resolved

    live_at = time.time() + 1.5
    monkeypatch.setattr(main.config, "DEMO", False)
    monkeypatch.setattr(ME().resolver, "resolve", lambda vid, private=False: Resolved("https://gv.test/a", {}, "audio/mp4", time.time() + 99, live_at))

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"abc"

    def upstream(req):
        if time.time() < live_at:
            return httpx.Response(403)
        return httpx.Response(206, stream=Body(), headers={"content-range": "bytes 0-2/3"})

    monkeypatch.setattr(main, "http", httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    r = c.get("/api/stream/x", headers={"Range": "bytes=0-"})
    assert r.status_code == 206 and r.content == b"abc"


def test_uploads_resolve_with_account_cookies_only(monkeypatch):
    seen = {}

    def resolve(vid, private=False):
        seen[vid] = private
        raise RuntimeError("stop here")

    monkeypatch.setattr(main.config, "DEMO", False)
    monkeypatch.setattr(ME().resolver, "resolve", resolve)
    ME().db.upsert_track({"video_id": "uplTEST0001", "title": "Mine"}, in_library=True, upload=True)
    ME().db.upsert_track({"video_id": "pubTEST0001", "title": "Theirs"})
    assert c.get("/api/stream/uplTEST0001").status_code == 502
    assert c.get("/api/stream/pubTEST0001").status_code == 502
    assert seen == {"uplTEST0001": True, "pubTEST0001": False}


def test_queue_hides_ai_labelled_songs():
    _sync()
    yt = ME().client()
    lib_only = {"name": "x", "mix": {"library": 100, "known_artists": 0, "new_artists": 0}, "artist_spacing": 0, "cooldown_hours": 0}
    everything = {"name": "x", "mix": {"library": 0, "known_artists": 0, "new_artists": 100}, "artist_spacing": 0, "cooldown_hours": 0}
    assert c.get("/api/status").json()["settings"]["hide_ai"] is True  # on by default
    for p in (lib_only, everything):
        for _ in range(3):
            q = c.post("/api/queue", json={"profile": p, "n": 100}).json()["queue"]
            assert q and not {t["video_id"] for t in q} & yt.ai_labelled
    assert c.get("/api/status").json()["counts"]["ai_hidden"] > 0

    # setting off: the labelled songs are candidates again (blocked artists and 👎 aside)
    allp = {"name": "x", "mix": {"library": 1, "known_artists": 1, "new_artists": 1}}
    eligible = ME().db.q(
        """SELECT COUNT(*) n FROM tracks t LEFT JOIN artists a ON a.id=t.artist_id
           WHERE t.ai=1 AND t.rating>=0 AND COALESCE(a.blocked,0)=0"""
    )[0]["n"]
    assert eligible > 0
    on = sum(c.post("/api/queue", json={"profile": allp, "n": 1}).json()["pools"].values())
    c.put("/api/settings", json={"hide_ai": False})
    try:
        off = sum(c.post("/api/queue", json={"profile": allp, "n": 1}).json()["pools"].values())
    finally:
        c.put("/api/settings", json={"hide_ai": True})
    assert off - on == eligible


def test_save_to_playlist():
    pls = c.get("/api/playlists").json()["playlists"]
    assert pls and "LM" not in {p["id"] for p in pls}  # Liked Music is 👍's job
    pid = pls[0]["id"]
    assert c.post(f"/api/playlists/{pid}/add", json={"video_id": "demo000001"}).json()["added"] == 1
    again = c.post(f"/api/playlists/{pid}/add", json={"video_id": "demo000001"})
    assert again.status_code == 409 and "already" in again.json()["detail"]
    r = c.post("/api/playlists", json={"title": "  Finds  ", "video_id": "demo000002"}).json()
    assert r["title"] == "Finds" and r["id"] in {p["id"] for p in c.get("/api/playlists").json()["playlists"]}
    assert c.post("/api/playlists", json={"title": " ", "video_id": "demo000002"}).status_code == 400


def test_snooze_session_finds_and_bulk_playlist():
    _sync()
    lib = {"name": "x", "mix": {"library": 100, "known_artists": 0, "new_artists": 0}, "artist_spacing": 0, "cooldown_hours": 0}
    vid = c.post("/api/queue", json={"profile": lib, "n": 1}).json()["queue"][0]["video_id"]

    # snooze: out of every queue, listed, and undoable
    assert c.post("/api/snooze", json={"video_id": vid, "days": 30}).json()["until"]
    assert vid in {t["video_id"] for t in c.get("/api/snoozed").json()["tracks"]}
    for _ in range(3):
        assert vid not in {t["video_id"] for t in c.post("/api/queue", json={"profile": lib, "n": 100}).json()["queue"]}
    c.post("/api/snooze", json={"video_id": vid, "days": 0})
    assert vid not in {t["video_id"] for t in c.get("/api/snoozed").json()["tracks"]}

    # session round-trips with a server timestamp
    saved = c.put("/api/session", json={"current": {"video_id": vid}, "position": 42.5, "queue": []}).json()["saved"]
    got = c.get("/api/session").json()
    assert got["current"]["video_id"] == vid and got["position"] == 42.5 and got["saved"] == saved

    # finds: a new-artist song you played here and then liked
    new = {"name": "x", "mix": {"library": 0, "known_artists": 0, "new_artists": 100}}
    t = c.post("/api/queue", json={"profile": new, "n": 1}).json()["queue"][0]
    assert t["video_id"] not in {f["video_id"] for f in c.get("/api/finds").json()["tracks"]}
    c.post("/api/event", json={"video_id": t["video_id"], "listened": 200, "duration": 210, "skipped": False})
    c.post("/api/rate", json={"video_id": t["video_id"], "rating": 1})
    assert t["video_id"] in {f["video_id"] for f in c.get("/api/finds").json()["tracks"]}

    # bulk add skips what's already in the playlist
    pid = c.get("/api/playlists").json()["playlists"][1]["id"]
    assert c.post(f"/api/playlists/{pid}/add", json={"video_id": "demo000010"}).json()["ok"]
    r = c.post(f"/api/playlists/{pid}/add", json={"video_ids": ["demo000010", "demo000011", "demo000012"]}).json()
    assert r == {"ok": True, "added": 2, "skipped": 1}
    assert c.post(f"/api/playlists/{pid}/add", json={"video_ids": ["demo000011", "demo000012"]}).status_code == 409


def test_stream_key_unlocks_audio_only():
    anon = TestClient(main.app)  # no sign-in cookie, like a Chromecast fetching audio
    assert anon.get("/api/status").status_code == 401
    k = c.get("/api/status").json()["stream_key"]
    assert anon.get(f"/api/stream/demo000001?k={k}").status_code == 200
    assert anon.get("/api/stream/demo000001?k=wrong").status_code == 401
    assert anon.get(f"/api/stream/demo000001?k=1.{'0' * 32}").status_code == 401
    assert anon.get(f"/api/status?k={k}").status_code == 401  # the key opens audio, nothing else


def test_auto_sync_starts_what_is_due_and_backs_off():
    _sync()  # a full sync just finished
    now = time.time()
    ME().db.put("last_auto_attempt", 0)
    assert main._auto_sync_tick(ME(), now) is None  # nothing due yet
    assert main._auto_sync_tick(ME(), now + 2 * 86400) == "library"  # a day later: library sync
    time.sleep(0.05)
    _idle()
    assert main._auto_sync_tick(ME(), now + 2 * 86400 + 60) is None  # just tried: wait 6 hours
    ME().db.put("last_auto_attempt", 0)
    c.put("/api/settings", json={"auto_sync": False})
    try:
        assert main._auto_sync_tick(ME(), now + 30 * 86400) is None  # switched off
    finally:
        c.put("/api/settings", json={"auto_sync": True})


def test_releases():
    _sync()
    # earlier tests block an artist and thumb down a song picked at random; undo that here
    ME().db.x("UPDATE artists SET blocked=0")
    ME().db.x("UPDATE tracks SET rating=0 WHERE release_id IS NOT NULL")
    r = c.get("/api/releases").json()
    ids = [x["id"] for x in r["releases"]]
    assert ids == ["MPREdemo1", "MPREdemo5", "MPREdemo2", "MPREdemo3"]  # newest first; the 2018 album isn't new
    first = r["releases"][0]
    assert first["yours"] == 1 and [t["video_id"] for t in first["tracks"]] == [f"rel01{k:05d}" for k in range(8)]
    assert r["releases"][1]["suggested"] == 1  # (and "yours" too, if an earlier test happened to like a song on it)

    assert c.post("/api/releases/MPREdemo1/hide", json={"hidden": True}).json()["ok"]
    assert "MPREdemo1" not in [x["id"] for x in c.get("/api/releases").json()["releases"]]
    assert ME().db.track("rel0100000")["released"] is None  # no longer counts as new in queues
    c.post("/api/releases/MPREdemo1/hide", json={"hidden": False})
    assert ME().db.track("rel0100000")["released"] is not None
    assert c.post("/api/releases/nope/hide", json={}).status_code == 404

    # a song from a new release that you play and then like is one of your finds
    c.post("/api/event", json={"video_id": "rel0500001", "listened": 200, "duration": 210, "skipped": False})
    c.post("/api/rate", json={"video_id": "rel0500001", "rating": 1})
    f = {x["video_id"]: x for x in c.get("/api/finds").json()["tracks"]}
    assert f["rel0500001"]["source"] == "release"


def test_unlike():
    _sync()
    vid = ME().db.q("SELECT video_id FROM tracks WHERE liked=1 AND rating=0 LIMIT 1")[0]["video_id"]  # liked in YTM
    calls = []
    yt = ME().client()
    orig = yt.rate_song
    yt.rate_song = lambda videoId, rating="INDIFFERENT": calls.append((videoId, rating)) or {}

    def told(n):  # YouTube Music is told in the background
        for _ in range(100):
            if len(calls) >= n:
                return calls[n - 1]
            time.sleep(0.02)

    try:
        assert c.post("/api/rate", json={"video_id": vid, "rating": 0}).json()["rating"] == 0
        t = ME().db.track(vid)
        assert t["liked"] == 0 and t["rating"] == 0  # un-liked, but not thumbed down
        assert told(1) == (vid, "INDIFFERENT")
        c.post("/api/rate", json={"video_id": vid, "rating": 1})
        assert ME().db.track(vid)["liked"] == 1 and told(2) == (vid, "LIKE")
    finally:
        yt.rate_song = orig


def test_rate_answers_without_waiting_for_youtube():
    """A slow or failing YouTube Music doesn't hold up (or break) a thumbs down."""
    _sync()
    vid = ME().db.q("SELECT video_id FROM tracks WHERE rating=0 LIMIT 1")[0]["video_id"]
    yt = ME().client()
    orig = yt.rate_song
    gate = threading.Event()

    def slow(videoId, rating="INDIFFERENT"):
        gate.wait(5)
        raise RuntimeError("signed out")

    yt.rate_song = slow
    try:
        t0 = time.time()
        assert c.post("/api/rate", json={"video_id": vid, "rating": -1}).json()["rating"] == -1
        assert time.time() - t0 < 2
        assert ME().db.track(vid)["rating"] == -1
    finally:
        gate.set()
        time.sleep(0.1)
        yt.rate_song = orig
        c.post("/api/rate", json={"video_id": vid, "rating": 0})


def test_share_and_import():
    deep = next(p for p in c.get("/api/profiles").json()["profiles"] if p["name"] == "Deep Cuts")
    code = c.post("/api/share", json={"profile": {**deep, "temperature": 0.8}}).json()["code"]
    got = c.post("/api/share/open", json={"text": "http://elsewhere:8077/#station=" + code}).json()["profile"]
    assert got["temperature"] == 0.8 and got["name"] == "Deep Cuts"
    r = c.post("/api/share/open", json={"text": "nonsense"})
    assert r.status_code == 400 and "LOON1" in r.json()["detail"]


def test_browsers_check_for_updates():
    r = c.get("/static/app.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    assert c.get("/static/app.js", headers={"if-none-match": r.headers["etag"]}).status_code == 304  # cheap when unchanged
    assert c.get("/").headers["cache-control"] == "no-cache"
    assert "cache-control" not in c.get("/api/me").headers  # only the page's own files
