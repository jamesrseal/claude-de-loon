import random
import time
from collections import Counter

import pytest

from app.db import DB
from app.demo import FakeYTMusic
from app.engine import DEFAULT_PROFILE, PRESETS, Engine, normalize_profile
from app.ytm import Syncer, history_bucket_ts, norm

SETTINGS = {"expand_artists": 40, "catalog_depth": 100, "related_per_artist": 3, "radio_seeds": 5}


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setattr("app.ytm.PAUSE", 0)
    db = DB(tmp_path / "t.db")
    yt = FakeYTMusic()
    s = Syncer(db, lambda: yt)
    s.sync_library(yt)
    s.expand_artists(yt, SETTINGS)
    s.collect_radio(yt, SETTINGS)
    return db, yt, Engine(db, random.Random(1))


def test_sync_populates_pools(world):
    db, yt, eng = world
    sizes = eng.pool_sizes(DEFAULT_PROFILE)
    assert sizes["library"] == len({s["videoId"] for s in yt.library})
    assert sizes["known_artists"] > sizes["library"]  # whole catalogues of your artists
    assert sizes["new_artists"] > 0
    # catalogue ranks were attached, including to library rows
    assert db.q("SELECT COUNT(*) n FROM tracks WHERE in_library=1 AND artist_rank IS NOT NULL")[0]["n"] > 0


def test_deep_cuts_prefers_unplayed(world):
    db, yt, eng = world
    played = {r["video_id"] for r in db.q("SELECT video_id FROM plays")}
    q = eng.build_queue(DEFAULT_PROFILE, 40)
    lib = [t for t in q if t["pool"] == "library"]
    assert lib, "library pool should be used"
    unplayed_share = sum(t["video_id"] not in played for t in lib) / len(lib)
    lib_unplayed_share = 1 - len(played) / db.q("SELECT COUNT(*) n FROM tracks WHERE in_library=1")[0]["n"]
    assert unplayed_share >= lib_unplayed_share  # at least as unplayed as the library itself
    assert all(t["why"] for t in q)


def test_mix_is_respected(world):
    db, yt, eng = world
    p = normalize_profile({"mix": {"library": 0, "known_artists": 0, "new_artists": 100}})
    q = eng.build_queue(p, 20)
    assert {t["pool"] for t in q} == {"new_artists"}
    assert any("via" in t["why"] for t in q)


def test_artist_spacing(world):
    db, yt, eng = world
    p = normalize_profile({"artist_spacing": 3})
    q = eng.build_queue(p, 30)
    for i in range(len(q)):
        window = [t["artist_id"] for t in q[max(0, i - 3) : i]]
        assert q[i]["artist_id"] not in window


def test_thumbs_down_and_block(world):
    db, yt, eng = world
    first = eng.build_queue(DEFAULT_PROFILE, 1)[0]
    db.x("UPDATE tracks SET rating=-1 WHERE video_id=?", (first["video_id"],))
    blocked = yt.artists[0]["id"]
    db.x("UPDATE artists SET blocked=1 WHERE id=?", (blocked,))
    q = eng.build_queue(DEFAULT_PROFILE, 100)
    assert first["video_id"] not in {t["video_id"] for t in q}
    assert blocked not in {t["artist_id"] for t in q}


def test_cooldown_and_skips(world):
    db, yt, eng = world
    p = normalize_profile({"mix": {"library": 100, "known_artists": 0, "new_artists": 0}})
    q = eng.build_queue(p, 5)
    db.record_play(q[0]["video_id"], 200, 200, False)
    q2 = eng.build_queue(p, 200)
    assert q[0]["video_id"] not in {t["video_id"] for t in q2}  # inside cooldown

    # a track skipped a lot scores lower than it did
    vid = q[1]["video_id"]
    before = next(c.score for c in eng.candidates(p) if c.track["video_id"] == vid)
    for _ in range(4):
        db.record_play(vid, 5, 200, True, ts=time.time() - 30 * 86400)
    after = next(c.score for c in eng.candidates(p) if c.track["video_id"] == vid)
    assert after < before


def test_temperature_zero_is_greedy(world):
    db, yt, eng = world
    p = normalize_profile({"temperature": 0.0, "mix": {"library": 100, "known_artists": 0, "new_artists": 0}, "artist_spacing": 0})
    best = max(eng.candidates(p), key=lambda c: c.score if c.pool == "library" else -1e9)
    assert eng.build_queue(p, 1)[0]["score"] == round(best.score, 3)  # ties are broken randomly


def test_seeded_session_stays_close(world):
    db, yt, eng = world
    aid = yt.artists[0]["id"]
    seed = {"artist_id": aid}
    q = eng.build_queue(DEFAULT_PROFILE, 20, seed=seed)
    allowed = {aid} | set(yt.related[aid])
    assert q and all(t["artist_id"] in allowed for t in q)


def test_never_played_only(world):
    db, yt, eng = world
    p = next(p for p in PRESETS if p["name"] == "Never Played")
    played = {r["video_id"] for r in db.q("SELECT video_id FROM plays")}
    q = eng.build_queue(p, 30)
    assert q and not ({t["video_id"] for t in q} & played)


def test_weights_shift_selection(world):
    db, yt, eng = world
    deep = normalize_profile({"mix": {"library": 0, "known_artists": 100, "new_artists": 0},
                              "weights": {"depth": 4.0, "rarity": 0, "staleness": 0}, "temperature": 0.2})
    hits = normalize_profile({"mix": {"library": 0, "known_artists": 100, "new_artists": 0},
                              "weights": {"depth": -4.0, "rarity": 0, "staleness": 0}, "temperature": 0.2})
    rank = lambda q: sum(db.track(t["video_id"])["artist_rank"] or 0 for t in q) / len(q)
    assert rank(eng.build_queue(deep, 30)) > rank(eng.build_queue(hits, 30)) + 5


def test_norm_and_history_buckets():
    assert norm({"videoId": "x", "title": "T", "artists": [{"name": "A", "id": "UC1"}], "length": "3:05", "thumbnail": [{"url": "u"}]})["duration"] == 185
    assert norm({"videoId": None, "title": "T"}) is None
    now = time.mktime((2026, 12, 14, 12, 0, 0, 0, 0, -1))
    assert now - history_bucket_ts("Today", now) < 86400
    assert history_bucket_ts("December", time.mktime((2026, 1, 3, 12, 0, 0, 0, 0, -1))) < time.mktime((2026, 1, 1, 0, 0, 0, 0, 0, -1))
    assert time.localtime(history_bucket_ts("March 2025", now)).tm_mon == 3


def test_spacing_holds_in_seeded_session(world):
    db, yt, eng = world
    aid = yt.artists[30]["id"]  # not in the library, so its neighbourhood is lopsided
    q = eng.build_queue(DEFAULT_PROFILE, 12, seed={"artist_id": aid})
    ids = [t["artist_id"] for t in q]
    distinct = len(set(ids))
    for i in range(len(ids)):
        window = ids[max(0, i - min(4, distinct - 1)) : i]
        assert ids[i] not in window, ids
