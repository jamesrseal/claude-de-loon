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
