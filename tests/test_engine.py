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
    assert sizes["library"] == len({s["videoId"] for s in yt.library + yt.uploads})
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


def test_uploads_join_the_library(world):
    db, yt, eng = world
    ups = db.q("SELECT * FROM tracks WHERE upload=1")
    assert len(ups) == 9 and all(r["in_library"] for r in ups)
    assert db.q("SELECT liked FROM tracks WHERE video_id='upl00000000'")[0]["liked"] == 1
    # private upload-artist ids never leak in, not even via history (uploads[5] is in it)
    assert not db.q("SELECT 1 FROM tracks WHERE artist_id LIKE 'FEmusic%'")
    # an artist YT Music knows is linked by name; one it doesn't gets a stable placeholder
    assert {r["artist_id"] for r in ups if r["title"].startswith("Live")} == {yt.artists[0]["id"]}
    assert {r["artist_id"] for r in ups if r["title"].startswith("Demo")} == {"name:the basement tapes"}
    a = db.q("SELECT * FROM artists WHERE id='name:the basement tapes'")[0]
    assert a["in_library"] == 1 and a["name"] == "The Basement Tapes"
    assert a["fetched"] is None  # never looked up on YT Music
    assert not db.q("SELECT 1 FROM edges e JOIN tracks t ON t.video_id=e.src WHERE t.upload=1")  # no radio

    q = eng.build_queue(normalize_profile({"mix": {"library": 100, "known_artists": 0, "new_artists": 0}}), 80)
    ups_q = [t for t in q if t["upload"]]
    assert ups_q and all(t["why"].startswith("Your upload") for t in ups_q)


def test_placeholder_artist_relinks_and_keeps_block(world):
    db, yt, eng = world
    db.x("UPDATE artists SET blocked=1 WHERE id='name:the basement tapes'")
    db.x("INSERT INTO artists(id,name) VALUES('UCbasement','The Basement Tapes')")
    Syncer(db, lambda: yt).link_artists()
    assert {r["artist_id"] for r in db.q("SELECT artist_id FROM tracks WHERE title LIKE 'Demo%'")} == {"UCbasement"}
    assert db.q("SELECT blocked FROM artists WHERE id='UCbasement'")[0]["blocked"] == 1
    assert not db.q("SELECT 1 FROM artists WHERE id='name:the basement tapes'")


def test_old_databases_get_the_upload_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE tracks(video_id TEXT PRIMARY KEY, title TEXT NOT NULL, artists TEXT NOT NULL DEFAULT '[]', "
                "artist_id TEXT, artist TEXT, album TEXT, duration INTEGER, thumb TEXT, in_library INTEGER NOT NULL DEFAULT 0, "
                "liked INTEGER NOT NULL DEFAULT 0, rating INTEGER NOT NULL DEFAULT 0, artist_rank INTEGER, source TEXT, "
                "first_seen REAL, updated REAL)")
    con.execute("INSERT INTO tracks(video_id,title) VALUES('v','T')")
    con.commit(), con.close()
    db = DB(path)
    assert db.q("SELECT upload FROM tracks WHERE video_id='v'")[0]["upload"] == 0
    db.upsert_track({"video_id": "v", "title": "T"}, upload=True)
    assert db.q("SELECT upload FROM tracks WHERE video_id='v'")[0]["upload"] == 1
    assert db.q("SELECT ai, ai_checked FROM tracks WHERE video_id='v'")[0]["ai"] is None
    assert db.q("SELECT loudness, snoozed_until FROM tracks WHERE video_id='v'")[0]["loudness"] is None


def test_upload_cookies_come_from_pasted_headers(tmp_path):
    import json
    import os

    from app.stream import Resolver

    auth = tmp_path / "browser.json"
    auth.write_text(json.dumps({"Cookie": "SAPISID=ab/cd; __Secure-3PAPISID=x=y; HSID=h", "x-goog-authuser": "0"}))
    res = Resolver(tmp_path / "cookies.txt", auth)
    out = res._upload_cookies()
    lines = out.read_text().splitlines()
    assert lines[0] == "# Netscape HTTP Cookie File"
    rows = [l.split("\t") for l in lines if not l.startswith("#")]
    assert {(r[0], r[5], r[6]) for r in rows} == {
        (".youtube.com", "SAPISID", "ab/cd"), (".youtube.com", "__Secure-3PAPISID", "x=y"), (".youtube.com", "HSID", "h")
    }
    # new headers pasted -> regenerated
    auth.write_text(json.dumps({"cookie": "SAPISID=new"}))
    os.utime(auth, (out.stat().st_mtime + 5,) * 2)
    assert "SAPISID\tnew" in res._upload_cookies().read_text()
    # nothing usable -> no cookie file
    assert Resolver(None, tmp_path / "missing.json")._upload_cookies() is None


def test_hide_ai_skips_labelled_songs(world):
    db, yt, eng = world
    lib = next(iter(yt.ai_labelled & {s["videoId"] for s in yt.library}))
    db.x("UPDATE tracks SET ai=1 WHERE video_id=?", (lib,))
    p = normalize_profile({"mix": {"library": 100, "known_artists": 0, "new_artists": 0}, "artist_spacing": 0})
    assert lib not in {c.track["video_id"] for c in eng.candidates(p, hide_ai=True)}
    assert lib in {c.track["video_id"] for c in eng.candidates(p, hide_ai=False)}


def test_due_sync_schedule():
    from app.ytm import due_sync

    day, now = 86400, 1_000_000_000
    assert due_sync(now, None, None) == "full"  # never synced
    assert due_sync(now, now - 3600, now - 3 * day) is None  # fresh
    assert due_sync(now, now - 2 * day, now - 3 * day) == "library"  # daily library sync due
    assert due_sync(now, now - 3600, now - 8 * day) == "full"  # weekly full sync due
    assert due_sync(now, now - 3600, None) is None  # older installs: last sync stands in for a full one


def test_snoozed_songs_stay_out_until_they_wake(world):
    db, yt, eng = world
    p = normalize_profile({"mix": {"library": 100, "known_artists": 0, "new_artists": 0}, "artist_spacing": 0})
    vid = eng.candidates(p)[0].track["video_id"]
    db.x("UPDATE tracks SET snoozed_until=? WHERE video_id=?", (time.time() + 3600, vid))
    assert vid not in {c.track["video_id"] for c in eng.candidates(p)}
    assert vid in {c.track["video_id"] for c in eng.candidates(p, now=time.time() + 7200)}


def test_new_releases(world):
    db, yt, eng = world
    s = Syncer(db, lambda: yt)
    s.check_releases(yt, {"release_days": 60})
    rel = {r["id"]: dict(r) for r in db.q("SELECT * FROM releases")}
    for bid in ("MPREdemo1", "MPREdemo2", "MPREdemo3"):  # recent, by your artists
        assert rel[bid]["yours"] == 1 and rel[bid]["released"] == pytest.approx(yt.releases[bid]["published"], abs=2)
    assert rel["MPREdemo5"]["suggested"] == 1 and rel["MPREdemo5"]["yours"] == 0  # YouTube's shelf
    assert rel["MPREdemo4"]["fetched"] is None and rel["MPREdemo4"]["released"] is None  # 2018: not new

    p = next(x for x in PRESETS if x["name"] == "New Releases")
    q = eng.build_queue(p, 50)
    vids = {t["video_id"] for t in q}
    assert vids and all(v.startswith("rel") and not v.startswith("rel04") for v in vids)
    assert all("new release" in t["why"] for t in q)
    # in the everyday profile, a new song beats the same song if it were old
    new = next(c for c in eng.candidates(DEFAULT_PROFILE) if c.track["video_id"] == "rel0100000")
    assert new.feats["fresh"] > 0.9 and new.pool == "known_artists"
    assert all(c.feats["fresh"] == 0 for c in eng.candidates(DEFAULT_PROFILE, fresh_days=2) if c.track["video_id"].startswith("rel01"))

    # an album that turns up later is new, even if YouTube can't date it
    a = yt.releases["MPREdemo1"]["artist"]
    yt.releases["MPREdemo9"] = {**yt.releases["MPREdemo2"], "browseId": "MPREdemo9", "title": "Surprise", "artist": a, "type": "Album", "published": None,
                                 "tracks": [{**yt.releases["MPREdemo2"]["tracks"][0], "videoId": "undated0001", "artists": [{"name": a["name"], "id": a["id"]}]}]}
    db.x("UPDATE artists SET releases_checked=1 WHERE id=?", (a["id"],))
    s.check_releases(yt, {"release_days": 60})
    r9 = db.q("SELECT * FROM releases WHERE id='MPREdemo9'")[0]
    assert r9["released"] == pytest.approx(time.time(), abs=60)
    assert db.track("undated0001")["release_id"] == "MPREdemo9"
