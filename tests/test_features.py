"""Stats, tuning suggestions, artist pages and Blend."""

import os
import tempfile
import time

os.environ.setdefault("DEEPCUT_DEMO", "1")
os.environ.setdefault("DEEPCUT_CONFIG", tempfile.mkdtemp())

from fastapi.testclient import TestClient  # noqa: E402

from app import blend, insights, main  # noqa: E402
from app.db import DB  # noqa: E402

OWNER = {"username": "owner", "password": "correct horse", "password2": "correct horse", "remember": "1"}
c = TestClient(main.app)
c.post("/setup" if main.accounts.count() == 0 else "/login", data=OWNER)


def song(db, vid, artist="a1", *, lib=False, liked=False, rank=None, source="library", upload=False):
    db.upsert_track({"video_id": vid, "title": vid.title(), "artist_id": artist, "artist": artist.upper(), "duration": 200},
                    in_library=lib, liked=liked, artist_rank=rank, source=source, upload=upload)


def plays(db, vid, n, skipped=0, pool=None, profile=None, ago=86400):
    for i in range(n):
        db.record_play(vid, 30 if i < skipped else 200, 200, i < skipped, ts=time.time() - ago + i, pool=pool, profile=profile)


def test_events_keep_pool_and_tuning():
    sp = main.spaces.get(1)
    song(sp.db, "evt1", lib=True)
    r = c.post("/api/event", json={"video_id": "evt1", "listened": 100, "duration": 200, "skipped": False,
                                   "pool": "library", "profile": "Deep Cuts"})
    assert r.json()["ok"]
    row = sp.db.q("SELECT pool, profile FROM plays WHERE video_id='evt1'")[0]
    assert (row["pool"], row["profile"]) == ("library", "Deep Cuts")
    # older clients send neither, and that's fine
    assert c.post("/api/event", json={"video_id": "evt1", "listened": 100, "duration": 200, "skipped": True}).json()["ok"]


def test_stats(tmp_path):
    db = DB(tmp_path / "s.db")
    song(db, "lib1", "a1", lib=True)
    song(db, "new1", "a2", source="related")
    song(db, "new2", "a3", source="radio", liked=True)  # kept: liked after hearing it
    plays(db, "lib1", 4, skipped=1, pool="library", profile="Deep Cuts")
    plays(db, "new1", 2, skipped=2, pool="new_artists", profile="Explorer")
    plays(db, "new2", 2, pool=None)  # from before pools were recorded: guessed from where it came from
    plays(db, "lib1", 3, ago=90 * 86400)  # outside the 30 days

    s = insights.stats(db, 30)
    assert s["plays"] == 8 and s["skip_rate"] == round(3 / 8, 3)
    pools = {p["pool"]: p for p in s["pools"]}
    assert pools["library"]["plays"] == 4 and pools["library"]["keepers"] is None
    assert pools["new_artists"]["plays"] == 4 and pools["new_artists"]["keepers"] == 1
    assert pools["new_artists"]["skip_rate"] == 0.5
    assert {t["name"]: t["plays"] for t in s["tunings"]} == {"Deep Cuts": 4, "Explorer": 2}
    assert s["top_artists"][0]["id"] == "a1" and s["top_artists"][0]["plays"] == 3
    assert s["new_songs"] == 2  # lib1 was first heard 90 days ago
    assert insights.stats(db, 0)["plays"] == 11  # 0 = all time
    assert c.get("/api/insights?days=7").status_code == 200


def test_suggestions(tmp_path):
    db = DB(tmp_path / "g.db")
    for i in range(15):
        song(db, f"l{i}", f"la{i % 8}", lib=True, rank=1)
        song(db, f"n{i}", f"na{i}", source="related", rank=30)
    for i in range(15):
        plays(db, f"l{i}", 1, pool="library")
        plays(db, f"n{i}", 1, skipped=1, pool="new_artists")
    p = {"mix": {"library": 60, "known_artists": 20, "new_artists": 20}}
    got = {s["id"]: s for s in insights.suggestions(db, p)}
    s = got["pool:new_artists"]
    assert s["change"]["mix"] == {"library": 70, "known_artists": 20, "new_artists": 10}
    assert "100%" in s["detail"]
    assert got["depth:down"]["change"] == {"weights": {"depth": 0.3}}  # deep cuts skipped, hits not
    assert insights.apply_change({"weights": {"depth": 0.8, "rarity": 1.6}}, {"weights": {"depth": 0.3}})["weights"] == {"depth": 0.3, "rarity": 1.6}

    insights.dismiss(db, "pool:new_artists")
    assert "pool:new_artists" not in {s["id"] for s in insights.suggestions(db, p)}
    # a pool you've set to 0 isn't suggested against
    assert "pool:new_artists" not in {s["id"] for s in insights.suggestions(db, {"mix": {"library": 100, "known_artists": 0, "new_artists": 0}})}
    assert c.post("/api/suggestions", json={"profile": p}).status_code == 200


def synced():
    """The demo library, synced (other test files may have done it already)."""
    sp = main.spaces.get(1)
    if not sp.db.q("SELECT 1 FROM artists WHERE in_library=1 AND fetched IS NOT NULL LIMIT 1"):
        end = time.time() + 90
        while sp.syncer.status["running"] and time.time() < end:
            time.sleep(0.05)
        c.post("/api/sync", json={"full": True})
        time.sleep(0.05)
        while sp.syncer.status["running"] and time.time() < end:
            time.sleep(0.05)
    return sp


def test_artist_page():
    sp = synced()
    aid = sp.db.q("SELECT id FROM artists WHERE in_library=1 AND fetched IS NOT NULL LIMIT 1")[0]["id"]
    a = c.get(f"/api/artist/{aid}").json()
    ranks = [t["artist_rank"] for t in a["tracks"] if t["artist_rank"] is not None]
    assert ranks == sorted(ranks) and len(a["tracks"]) > 5  # most popular first, deep cuts last
    assert a["related"] and all(r["name"] for r in a["related"])  # related artists come with names

    # an artist only seen as "related" gets their catalogue fetched when you open their page
    other = next(r["id"] for r in a["related"])
    sp.db.x("UPDATE artists SET fetched=NULL WHERE id=?", (other,))
    sp.db.x("DELETE FROM tracks WHERE artist_id=?", (other,))
    b = c.get(f"/api/artist/{other}").json()
    assert b["tracks"] and b["name"]
    assert c.get("/api/artist/UCnobody").status_code == 404


def test_lyrics():
    sp = synced()
    vids = [r["video_id"] for r in sp.db.q("SELECT video_id FROM tracks WHERE in_library=1 LIMIT 40")]
    has = [v for v in vids if sum(map(ord, v)) % 5]  # the demo account gives most songs lyrics
    none = [v for v in vids if not sum(map(ord, v)) % 5]
    d = c.get(f"/api/lyrics/{has[0]}").json()
    assert d["kind"] == "timed" and d["source"]
    ts = [l["t"] for l in d["lines"]]
    assert ts == sorted(ts) and all(l["text"] for l in d["lines"])
    assert sp.db.q("SELECT 1 FROM lyrics WHERE video_id=?", (has[0],))  # kept, so YouTube Music is asked once
    if none:
        assert c.get(f"/api/lyrics/{none[0]}").json()["kind"] == "none"
    assert c.get("/api/lyrics/not a song!").status_code in (400, 404)


def test_fetch_lyrics_shapes():
    from types import SimpleNamespace

    from app.ytm import fetch_lyrics

    class YT:
        def __init__(self, lyrics, timed_fails=False):
            self.lyrics, self.timed_fails = lyrics, timed_fails

        def get_watch_playlist(self, videoId, limit=1):
            return {"tracks": [], "lyrics": "MPLYx" if self.lyrics else None}

        def get_lyrics(self, browseId, timestamps=False):
            if timestamps and self.timed_fails:
                raise KeyError("timedLyricsData")
            if timestamps:
                return {"lyrics": [SimpleNamespace(text="la", start_time=1200, end_time=2000, id=1)], "source": "Source: X", "hasTimestamps": True}
            return {"lyrics": "la\nla", "source": None, "hasTimestamps": False}

    assert fetch_lyrics(YT(None), "v") == {"kind": "none"}
    assert fetch_lyrics(YT(True), "v") == {"kind": "timed", "lines": [{"t": 1200, "text": "la"}], "source": "Source: X"}
    assert fetch_lyrics(YT(True, timed_fails=True), "v") == {"kind": "plain", "text": "la\nla", "source": None}


def test_merge_alternates_and_spaces_artists():
    mine = [{"video_id": f"m{i}", "artist_id": "A" if i < 3 else f"m{i}"} for i in range(6)]
    theirs = [{"video_id": f"t{i}", "artist_id": f"t{i}"} for i in range(6)] + [{"video_id": "m5", "artist_id": "m5"}]
    out = blend.merge(mine, theirs, 10, 2)
    ids = [t["video_id"] for t in out]
    assert len(ids) == len(set(ids)) == 10
    arts = [t["artist_id"] for t in out]
    assert all(arts[i] not in arts[max(0, i - 2):i] for i in range(len(arts)))  # no artist twice within 2
    assert ids[0].startswith("m") and ids[1].startswith("t")


def test_blend_needs_their_ok_and_keeps_private_things_private():
    r = c.post("/api/users", json={"username": "friend", "password": "friend pass 1", "role": "user"})
    uid = r.json()["id"] if r.status_code == 200 else next(u["id"] for u in main.accounts.all() if u["username"] == "friend")
    fsp = main.spaces.get(uid)
    for i in range(20):
        song(fsp.db, f"fr{i}", f"fa{i}", lib=True, liked=i % 2 == 0)
    song(fsp.db, "frupload", "fz", lib=True, upload=True, source="upload")
    plays(fsp.db, "fr3", 5)  # one of their favourites

    me = synced()
    prof = c.get("/api/profiles").json()["profiles"][0]
    assert all(p["id"] != uid for p in c.get("/api/blend/people").json()["people"])
    assert c.post("/api/queue", json={"profile": prof, "n": 10, "blend": uid}).status_code == 403

    f = TestClient(main.app)
    assert f.post("/login", data={"username": "friend", "password": "friend pass 1"}).status_code in (200, 303)
    f.put("/api/settings", json={"blend_ok": True})
    assert any(p["id"] == uid for p in c.get("/api/blend/people").json()["people"])

    song(me.db, "fr0", "fa0")
    me.db.x("UPDATE tracks SET rating=-1 WHERE video_id='fr0'")  # your thumbs-down still counts
    q = c.post("/api/queue", json={"profile": prof, "n": 12, "blend": uid}).json()["queue"]
    theirs = [t for t in q if t["pool"] == "blend"]
    assert 4 <= len(theirs) <= 8 and len(q) == 12
    ids = {t["video_id"] for t in q}
    assert "frupload" not in ids and "fr0" not in ids
    assert all("library" in t["why"] for t in theirs)
    assert me.db.track(theirs[0]["video_id"])["source"] == "blend"  # known to you now, for plays and Finds
    assert c.post("/api/queue", json={"profile": prof, "n": 5, "blend": 1}).status_code == 404  # not yourself
