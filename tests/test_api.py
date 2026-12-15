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
