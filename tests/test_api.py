import os
import tempfile
import time

os.environ["DEEPCUT_DEMO"] = "1"
os.environ["DEEPCUT_CONFIG"] = tempfile.mkdtemp()

from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402

c = TestClient(main.app)


def _sync():
    assert c.post("/api/sync", json={"full": True}).json()["started"]
    for _ in range(200):
        if not c.get("/api/status").json()["sync"]["running"]:
            break
        time.sleep(0.1)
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
    assert not main.config.AUTH_FILE.exists() and not main.config.AUTH_FILE.with_suffix(".new").exists()


def test_setup_saves_working_headers(monkeypatch):
    import ytmusicapi

    monkeypatch.setattr(ytmusicapi.YTMusic, "get_account_info", lambda self: {"accountName": "Tester"})
    r = c.post("/api/setup", json={"headers": HEADERS})
    assert r.json() == {"ok": True, "account": "Tester"}
    assert main.config.AUTH_FILE.exists()
    main.config.AUTH_FILE.unlink()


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
    monkeypatch.setattr(main.resolver, "resolve", lambda vid, private=False: Resolved("https://gv.test/a", {}, "audio/mp4", time.time() + 99, live_at))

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
    monkeypatch.setattr(main.resolver, "resolve", resolve)
    main.db.upsert_track({"video_id": "uplTEST0001", "title": "Mine"}, in_library=True, upload=True)
    main.db.upsert_track({"video_id": "pubTEST0001", "title": "Theirs"})
    assert c.get("/api/stream/uplTEST0001").status_code == 502
    assert c.get("/api/stream/pubTEST0001").status_code == 502
    assert seen == {"uplTEST0001": True, "pubTEST0001": False}


def test_queue_hides_ai_labelled_songs():
    _sync()
    yt = main.client()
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
    eligible = main.db.q(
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
    assert c.post(f"/api/playlists/{pid}/add", json={"video_id": "demo000001"}).json() == {"ok": True}
    again = c.post(f"/api/playlists/{pid}/add", json={"video_id": "demo000001"})
    assert again.status_code == 409 and "already" in again.json()["detail"]
    r = c.post("/api/playlists", json={"title": "  Finds  ", "video_id": "demo000002"}).json()
    assert r["title"] == "Finds" and r["id"] in {p["id"] for p in c.get("/api/playlists").json()["playlists"]}
    assert c.post("/api/playlists", json={"title": " ", "video_id": "demo000002"}).status_code == 400
