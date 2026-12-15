"""Pulls your YouTube Music library, history and artist graph into the local DB.

Everything here goes through ytmusicapi (https://github.com/sigma67/ytmusicapi).
The sync is deliberately incremental and rate-limited: artist catalogs and related
artists are cached for two weeks, so re-syncing is cheap.
"""

import calendar
import json
import logging
import random
import re
import threading
import time
from datetime import datetime

from .db import DB

log = logging.getLogger("deepcut.sync")

ARTIST_TTL = 14 * 86400
PAUSE = 0.35  # seconds between artist calls, to be polite

PRIVATE_PREFIX = "FEmusic_library_privately_owned"  # ids of your uploads' artists and albums
NAME_PREFIX = "name:"  # our id for an uploaded artist that YT Music doesn't know


def is_private(browse_id) -> bool:
    return isinstance(browse_id, str) and browse_id.startswith(PRIVATE_PREFIX)


# ---------------------------------------------------------------------------
# normalisation
# ---------------------------------------------------------------------------

def _dur(text) -> int | None:
    if not text or not isinstance(text, str):
        return None
    secs = 0
    for part in text.split(":"):
        if not part.isdigit():
            return None
        secs = secs * 60 + int(part)
    return secs


def norm(t: dict) -> dict | None:
    """Turn any ytmusicapi song-ish dict (playlist item, watch item, artist song) into our shape."""
    vid = t.get("videoId")
    if not vid or not t.get("title"):
        return None
    if t.get("isAvailable") is False:
        return None
    # Uploads credit "private" artists whose ids aren't real artist pages: keep the name only,
    # and let Syncer.link_artists match it to the real artist.
    artists = [
        {"name": a.get("name"), "id": None if is_private(a.get("id")) else a.get("id")}
        for a in (t.get("artists") or []) if a.get("name")
    ]
    thumbs = t.get("thumbnails") or t.get("thumbnail") or []
    thumb = thumbs[-1]["url"] if thumbs else None
    album = t.get("album")
    if isinstance(album, dict):
        album = album.get("name")
    primary = next((a for a in artists if a.get("id")), artists[0] if artists else {})
    return {
        "video_id": vid,
        "title": t["title"],
        "artists": artists,
        "artist_id": primary.get("id"),
        "artist": primary.get("name"),
        "album": album,
        "duration": t.get("duration_seconds") or _dur(t.get("duration")) or _dur(t.get("length")),
        "thumb": thumb,
    }


_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}


def history_bucket_ts(label: str, now: float | None = None) -> float:
    """YT Music history only says 'Today', 'Last week', 'March 2026'... Map that to a rough time."""
    now = now or time.time()
    l = (label or "").strip().lower()
    day = 86400
    if l == "today":
        return now - 0.25 * day
    if l == "yesterday":
        return now - 1.25 * day
    if l == "this week":
        return now - 4 * day
    if l == "last week":
        return now - 10 * day
    m = re.match(r"([a-z]+)(?:\s+(\d{4}))?$", l)
    if m and m.group(1) in _MONTHS:
        month = _MONTHS[m.group(1)]
        year = int(m.group(2)) if m.group(2) else datetime.fromtimestamp(now).year
        ts = datetime(year, month, 15).timestamp()
        if ts > now:  # e.g. "December" seen in January
            ts = datetime(year - 1, month, 15).timestamp()
        return ts
    return now - 60 * day


# ---------------------------------------------------------------------------
# client
# ---------------------------------------------------------------------------

def make_client(auth_file, demo: bool):
    if demo:
        from .demo import FakeYTMusic
        return FakeYTMusic()
    if not auth_file.exists():
        return None
    from ytmusicapi import YTMusic
    return YTMusic(str(auth_file))


AUTH_EXPIRED = "YouTube Music rejected your saved headers (they've probably expired). Paste fresh ones in Settings → Connect your account."


def friendly_error(e: Exception) -> str:
    """Expired browser headers make YT Music answer with a non-JSON page, which ytmusicapi
    surfaces as a bare JSON parse error. Say what actually went wrong."""
    msg = str(e)
    if isinstance(e, json.JSONDecodeError) or any(s in msg for s in ("401", "403", "Unauthorized", "Forbidden")):
        return AUTH_EXPIRED
    return msg


# ---------------------------------------------------------------------------
# sync
# ---------------------------------------------------------------------------

def due_sync(now: float, last: float | None, last_full: float | None, day: float = 86400) -> str | None:
    """Which automatic sync is due: a full one weekly, a library-only one daily, else None."""
    last_full = last_full or last  # installs from before we tracked full syncs separately
    if not last_full or now - last_full >= 7 * day:
        return "full"
    if not last or now - last >= day:
        return "library"
    return None


class Syncer:
    def __init__(self, db: DB, client_factory):
        self.db = db
        self.client_factory = client_factory
        self.status = {
            "running": False, "stage": "idle", "error": None,
            "last": db.get("last_sync"), "last_full": db.get("last_full_sync"),
        }
        self._lock = threading.Lock()

    def start(self, settings: dict, full: bool = True) -> bool:
        if not self._lock.acquire(blocking=False):
            return False
        threading.Thread(target=self._run, args=(settings, full), daemon=True).start()
        return True

    def _stage(self, s: str):
        log.info(s)
        self.status["stage"] = s

    def _run(self, settings: dict, full: bool):
        self.status.update(running=True, error=None)
        try:
            yt = self.client_factory()
            if yt is None:
                raise RuntimeError("Not connected to YouTube Music yet — paste your headers in Settings.")
            self.sync_library(yt)
            if full:
                self.expand_artists(yt, settings)
                self.link_artists()  # catalogues may have named artists your uploads credit
                self.collect_radio(yt, settings)
            self.status["last"] = time.time()
            self.db.put("last_sync", self.status["last"])
            if full:
                self.status["last_full"] = self.status["last"]
                self.db.put("last_full_sync", self.status["last"])
            self._stage("done")
        except Exception as e:  # surface to UI
            log.exception("sync failed")
            self.status["error"] = friendly_error(e)
            self._stage("failed")
        finally:
            self.status["running"] = False
            self._lock.release()

    # -- stage 1: your stuff --------------------------------------------------
    def sync_library(self, yt):
        self._stage("library songs")
        for t in yt.get_library_songs(limit=None):
            n = norm(t)
            if n:
                self.db.upsert_track(n, in_library=True, liked=t.get("likeStatus") == "LIKE", source="library")

        self._stage("liked songs")
        for t in (yt.get_liked_songs(limit=None) or {}).get("tracks", []):
            n = norm(t)
            if n:
                self.db.upsert_track(n, in_library=True, liked=True, source="library")

        self._stage("uploaded songs")
        try:
            uploads = yt.get_library_upload_songs(limit=None)
        except Exception:  # uploads are a bonus; never let them sink the whole sync
            log.warning("couldn't fetch uploads", exc_info=True)
            uploads = []
        for t in uploads:
            n = norm(t)
            if n:
                self.db.upsert_track(n, in_library=True, liked=t.get("likeStatus") == "LIKE", source="upload", upload=True)

        self._stage("play history")
        self.import_history(yt.get_history())

        self._stage("library artists")
        for a in yt.get_library_artists(limit=None):
            if a.get("browseId"):
                thumbs = a.get("thumbnails") or []
                self.db.x(
                    """INSERT INTO artists(id,name,in_library,thumb) VALUES(?,?,1,?)
                       ON CONFLICT(id) DO UPDATE SET in_library=1, name=excluded.name,
                       thumb=COALESCE(excluded.thumb, artists.thumb)""",
                    (a["browseId"], a.get("artist"), thumbs[-1]["url"] if thumbs else None),
                )
        self.link_artists()
        # artists of library tracks count as "yours" even if YTM doesn't list them
        for r in self.db.q("SELECT DISTINCT artist_id, artist FROM tracks WHERE in_library=1 AND artist_id IS NOT NULL"):
            self.db.x(
                "INSERT INTO artists(id,name,in_library) VALUES(?,?,1) ON CONFLICT(id) DO UPDATE SET in_library=1",
                (r["artist_id"], r["artist"]),
            )

    def link_artists(self):
        """Give tracks with no artist id (mostly uploads) the id of the real artist with the same
        name, so spacing, fatigue and blocking treat an artist's uploads and catalogue as one.
        With no match yet, use a stable 'name:' id; a later sync relinks it once the artist shows up."""
        real = {}
        for r in self.db.q(
            f"SELECT id, name FROM artists WHERE name IS NOT NULL AND id NOT LIKE '{NAME_PREFIX}%' ORDER BY in_library ASC"
        ):
            real[r["name"].casefold()] = r["id"]  # library artists come last, so they win ties
        rows = self.db.q(
            f"SELECT DISTINCT artist_id, artist FROM tracks WHERE artist IS NOT NULL AND (artist_id IS NULL OR artist_id LIKE '{NAME_PREFIX}%')"
        )
        for r in rows:
            key = r["artist"].casefold()
            new = real.get(key) or NAME_PREFIX + key
            if new == r["artist_id"]:
                continue
            if r["artist_id"]:  # relinking a placeholder: keep a block on it
                self.db.x(
                    "UPDATE artists SET blocked=1 WHERE id=? AND EXISTS(SELECT 1 FROM artists WHERE id=? AND blocked=1)",
                    (new, r["artist_id"]),
                )
                self.db.x("UPDATE tracks SET artist_id=? WHERE artist_id=?", (new, r["artist_id"]))
            else:
                self.db.x("UPDATE tracks SET artist_id=? WHERE artist_id IS NULL AND artist=?", (new, r["artist"]))
        self.db.x(
            f"DELETE FROM artists WHERE id LIKE '{NAME_PREFIX}%' AND id NOT IN (SELECT DISTINCT artist_id FROM tracks WHERE artist_id IS NOT NULL)"
        )

    def import_history(self, history: list[dict]):
        """YTM history is coarse (one row per song, bucketed by day/week/month), so it only seeds
        'last played' for tracks we have never seen played locally."""
        now = time.time()
        self.db.x("DELETE FROM plays WHERE imported=1")
        local = {r["video_id"] for r in self.db.q("SELECT DISTINCT video_id FROM plays WHERE imported=0")}
        rows = []
        for t in history:
            n = norm(t)
            if not n:
                continue
            self.db.upsert_track(n, source="history")
            if n["video_id"] not in local:
                rows.append((n["video_id"], history_bucket_ts(t.get("played", ""), now), n.get("duration"), n.get("duration")))
        self.db.many("INSERT INTO plays(video_id,ts,listened,duration,skipped,imported) VALUES(?,?,?,?,0,1)", rows)

    # -- stage 2: artist catalogs + related artists ------------------------------
    def _fetch_artist(self, yt, artist_id: str, depth: int, via: str | None, in_library: bool):
        a = yt.get_artist(artist_id)
        related = [r["browseId"] for r in (a.get("related") or {}).get("results", []) if r.get("browseId")]
        thumbs = a.get("thumbnails") or []
        self.db.x(
            """INSERT INTO artists(id,name,in_library,thumb,related,via,fetched) VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET name=excluded.name, related=excluded.related,
                 thumb=COALESCE(excluded.thumb, artists.thumb), fetched=excluded.fetched,
                 via=COALESCE(artists.via, excluded.via)""",
            (artist_id, a.get("name"), 1 if in_library else 0, thumbs[-1]["url"] if thumbs else None,
             json.dumps(related), via, time.time()),
        )
        songs = a.get("songs") or {}
        items = songs.get("results") or []
        # The "songs" browseId is a playlist of the artist's whole catalogue, most popular first.
        # Walking it is what lets us find their deep cuts, not just the top 5.
        if depth > 5 and songs.get("browseId"):
            try:
                items = yt.get_playlist(songs["browseId"], limit=depth).get("tracks", []) or items
            except Exception:
                log.warning("catalog fetch failed for %s", artist_id, exc_info=True)
        src = "artist" if in_library else "related"
        for rank, t in enumerate(items[:depth]):
            n = norm(t)
            if n:
                if not n.get("artist_id"):
                    n["artist_id"], n["artist"] = artist_id, a.get("name")
                self.db.upsert_track(n, artist_rank=rank if n["artist_id"] == artist_id else None, source=src)
        return related

    def expand_artists(self, yt, s: dict):
        cutoff = time.time() - ARTIST_TTL
        top = self.db.q(
            """SELECT a.id, a.fetched, COUNT(t.video_id) n FROM artists a
               LEFT JOIN tracks t ON t.artist_id=a.id AND t.in_library=1
               WHERE a.in_library=1 AND a.blocked=0 AND a.id NOT LIKE ?
               GROUP BY a.id ORDER BY n DESC LIMIT ?""",
            (NAME_PREFIX + "%", int(s["expand_artists"])),
        )
        known = {r["id"] for r in self.db.q("SELECT id FROM artists WHERE in_library=1")}
        for i, r in enumerate(top):
            self._stage(f"artist catalogs {i + 1}/{len(top)}")
            if r["fetched"] and r["fetched"] > cutoff:
                related = json.loads(self.db.q("SELECT related FROM artists WHERE id=?", (r["id"],))[0]["related"])
            else:
                try:
                    related = self._fetch_artist(yt, r["id"], int(s["catalog_depth"]), None, True)
                except Exception:
                    log.warning("artist %s failed", r["id"], exc_info=True)
                    continue
                time.sleep(PAUSE)
            # explore a few related artists you *don't* have
            for rid in [x for x in related if x not in known][: int(s["related_per_artist"])]:
                row = self.db.q("SELECT fetched FROM artists WHERE id=?", (rid,))
                if row and row[0]["fetched"] and row[0]["fetched"] > cutoff:
                    continue
                try:
                    self._fetch_artist(yt, rid, 15, r["id"], False)
                except Exception:
                    log.warning("related %s failed", rid, exc_info=True)
                time.sleep(PAUSE)

    # -- stage 3: radio edges --------------------------------------------------------
    def collect_radio(self, yt, s: dict, seeds: list[str] | None = None):
        if seeds is None:
            # uploads have no YT Music radio
            liked = [r["video_id"] for r in self.db.q("SELECT video_id FROM tracks WHERE in_library=1 AND upload=0")]
            seeds = random.sample(liked, min(len(liked), int(s["radio_seeds"])))
        for i, vid in enumerate(seeds):
            self._stage(f"radio {i + 1}/{len(seeds)}")
            self.radio_for(yt, vid)
            time.sleep(PAUSE)

    def radio_for(self, yt, vid: str) -> list[str]:
        try:
            wp = yt.get_watch_playlist(videoId=vid, limit=50, radio=True)
        except Exception:
            log.warning("radio %s failed", vid, exc_info=True)
            return []
        out = []
        for pos, t in enumerate(wp.get("tracks") or []):
            n = norm(t)
            if n and n["video_id"] != vid:
                self.db.upsert_track(n, source="radio")
                self.db.x("INSERT OR REPLACE INTO edges(src,dst,pos) VALUES(?,?,?)", (vid, n["video_id"], pos))
                out.append(n["video_id"])
        return out
