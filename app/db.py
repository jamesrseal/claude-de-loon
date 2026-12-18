"""SQLite storage: tracks, artists, the play log, and saved profiles."""

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks(
  video_id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  artists TEXT NOT NULL DEFAULT '[]',     -- JSON [{name,id}]
  artist_id TEXT, artist TEXT,             -- primary artist
  album TEXT, duration INTEGER, thumb TEXT,
  in_library INTEGER NOT NULL DEFAULT 0,
  liked INTEGER NOT NULL DEFAULT 0,
  rating INTEGER NOT NULL DEFAULT 0,       -- local thumbs: 1 up, -1 down (never play)
  artist_rank INTEGER,                     -- position in artist's popularity list (0 = biggest hit)
  source TEXT, first_seen REAL, updated REAL,
  upload INTEGER NOT NULL DEFAULT 0,       -- 1 = your own upload (private; needs your cookies to play)
  ai INTEGER, ai_checked REAL,            -- YouTube's AI label: 1 yes, 0 no, NULL not checked yet
  loudness REAL,                           -- dB above YouTube's loudness target (NULL = not known yet)
  snoozed_until REAL,                      -- "not now": kept out of queues until this time
  release_id TEXT, release_pos INTEGER,    -- the new release it came from, and its place on it
  released REAL                            -- when that release came out (NULL = not a tracked release)
);
CREATE INDEX IF NOT EXISTS tracks_artist ON tracks(artist_id);

CREATE TABLE IF NOT EXISTS artists(
  id TEXT PRIMARY KEY,
  name TEXT,
  in_library INTEGER NOT NULL DEFAULT 0,
  thumb TEXT,
  related TEXT NOT NULL DEFAULT '[]',      -- JSON list of related artist ids
  via TEXT,                                -- library artist that led us here
  blocked INTEGER NOT NULL DEFAULT 0,
  fetched REAL,
  releases_checked REAL                    -- last time we looked at their albums and singles
);

CREATE TABLE IF NOT EXISTS releases(       -- albums, EPs and singles, for "New releases"
  id TEXT PRIMARY KEY,                     -- YT Music album id (MPREb_...)
  title TEXT, kind TEXT,                   -- kind: Album, EP or Single
  artist_id TEXT, artist TEXT, year INTEGER, thumb TEXT,
  released REAL,                           -- when its songs came out on YouTube (NULL = not dated yet)
  first_seen REAL NOT NULL,
  yours INTEGER NOT NULL DEFAULT 0,        -- by an artist in your library
  suggested INTEGER NOT NULL DEFAULT 0,    -- on YouTube Music's own "New releases" shelf
  fetched REAL,                            -- when we pulled in its songs and date
  hidden INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS plays(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id TEXT NOT NULL,
  ts REAL NOT NULL,
  listened REAL, duration REAL,
  skipped INTEGER NOT NULL DEFAULT 0,
  imported INTEGER NOT NULL DEFAULT 0,     -- 1 = approximated from YT Music history
  pool TEXT,                               -- where the song came from: a pool, 'manual' or 'blend' (NULL = before this was kept)
  profile TEXT                             -- the tuning that picked it, e.g. 'Deep Cuts'
);
CREATE INDEX IF NOT EXISTS plays_vid ON plays(video_id);
CREATE INDEX IF NOT EXISTS plays_ts ON plays(ts);

CREATE TABLE IF NOT EXISTS edges(            -- "YT Music radio for src contained dst"
  src TEXT NOT NULL, dst TEXT NOT NULL, pos INTEGER,
  PRIMARY KEY(src, dst)
);

CREATE TABLE IF NOT EXISTS profiles(name TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);

CREATE TABLE IF NOT EXISTS lyrics(           -- YouTube Music's lyrics for a song, kept for a while
  video_id TEXT PRIMARY KEY, data TEXT NOT NULL, fetched REAL NOT NULL
);
"""


class DB:
    def __init__(self, path: Path | str):
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.commit()

    def _migrate(self):
        """Add columns that newer versions introduced to databases created by older ones."""
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(tracks)")}
        if "upload" not in cols:
            self.conn.execute("ALTER TABLE tracks ADD COLUMN upload INTEGER NOT NULL DEFAULT 0")
        for col, typ in (("ai", "INTEGER"), ("ai_checked", "REAL"), ("loudness", "REAL"), ("snoozed_until", "REAL"),
                         ("release_id", "TEXT"), ("release_pos", "INTEGER"), ("released", "REAL")):
            if col not in cols:
                self.conn.execute(f"ALTER TABLE tracks ADD COLUMN {col} {typ}")
        plays = {r["name"] for r in self.conn.execute("PRAGMA table_info(plays)")}
        for col in ("pool", "profile"):
            if col not in plays:
                self.conn.execute(f"ALTER TABLE plays ADD COLUMN {col} TEXT")
        if "releases_checked" not in {r["name"] for r in self.conn.execute("PRAGMA table_info(artists)")}:
            self.conn.execute("ALTER TABLE artists ADD COLUMN releases_checked REAL")
        self.conn.execute("CREATE INDEX IF NOT EXISTS tracks_release ON tracks(release_id)")

    # -- generic -----------------------------------------------------------
    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def x(self, sql: str, args=()):
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def many(self, sql: str, rows):
        with self.lock:
            self.conn.executemany(sql, rows)
            self.conn.commit()

    def get(self, k: str, default=None):
        r = self.q("SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(r[0]["v"]) if r else default

    def put(self, k: str, v):
        self.x("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))

    # -- tracks ------------------------------------------------------------
    def upsert_track(self, t: dict, *, in_library=None, liked=None, artist_rank=None, source=None, upload=None):
        """Insert or update a normalized track. Flags only ever get *set*, never cleared, here."""
        now = time.time()
        with self.lock:
            self.conn.execute(
                """INSERT INTO tracks(video_id,title,artists,artist_id,artist,album,duration,thumb,
                                      in_library,liked,artist_rank,source,first_seen,updated,upload)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(video_id) DO UPDATE SET
                     title=excluded.title,
                     artists=CASE WHEN excluded.artists!='[]' THEN excluded.artists ELSE tracks.artists END,
                     artist_id=COALESCE(excluded.artist_id, tracks.artist_id),
                     artist=COALESCE(excluded.artist, tracks.artist),
                     album=COALESCE(excluded.album, tracks.album),
                     duration=COALESCE(excluded.duration, tracks.duration),
                     thumb=COALESCE(excluded.thumb, tracks.thumb),
                     in_library=MAX(tracks.in_library, excluded.in_library),
                     liked=MAX(tracks.liked, excluded.liked),
                     artist_rank=COALESCE(excluded.artist_rank, tracks.artist_rank),
                     source=COALESCE(tracks.source, excluded.source),
                     upload=MAX(tracks.upload, excluded.upload),
                     updated=excluded.updated""",
                (
                    t["video_id"], t["title"], json.dumps(t.get("artists") or []),
                    t.get("artist_id"), t.get("artist"), t.get("album"), t.get("duration"), t.get("thumb"),
                    1 if in_library else 0, 1 if liked else 0, artist_rank, source, now, now,
                    1 if upload else 0,
                ),
            )
            self.conn.commit()

    def track(self, vid: str) -> dict | None:
        r = self.q("SELECT * FROM tracks WHERE video_id=?", (vid,))
        return track_dict(r[0]) if r else None

    def record_play(self, vid: str, listened: float, duration: float, skipped: bool, ts: float | None = None,
                    pool: str | None = None, profile: str | None = None):
        self.x(
            "INSERT INTO plays(video_id,ts,listened,duration,skipped,pool,profile) VALUES(?,?,?,?,?,?,?)",
            (vid, ts or time.time(), listened, duration, 1 if skipped else 0, pool, profile),
        )


def track_dict(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["artists"] = json.loads(d.get("artists") or "[]")
    return d
