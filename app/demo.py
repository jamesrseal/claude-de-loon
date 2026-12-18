"""A fake YouTube Music account (DEEPCUT_DEMO=1) so the app can be tried and tested offline.

It mimics the shapes ytmusicapi returns for the handful of calls Deepcut makes.
"""

import io
import math
import random
import struct
import time
import wave
from datetime import datetime, timezone

ADJ = "Velvet Paper Copper Hollow Neon Quiet Static Golden Lunar Rust Glass Wild Northern Pale Electric Slow Silver Marble Faded Distant".split()
NOUN = "Lanterns Harbor Wolves Arcade Orchard Signal Comets Tides Engines Parade Ghosts Rivers Cassettes Pilots Gardens Satellites Motels Canyons Ferns Choir".split()
WORDS = "summer night drive heart fire rain city light dream ocean ghost gold blue river stars echo wire honey dust shadow morning fever kingdom".split()


def _title(r):
    w = r.sample(WORDS, r.choice([1, 2, 2, 3]))
    return " ".join(x.capitalize() for x in w)


class FakeYTMusic:
    def __init__(self, seed=7):
        r = random.Random(seed)
        names = set()
        while len(names) < 60:
            names.add(f"{r.choice(['The ', ''])}{r.choice(ADJ)} {r.choice(NOUN)}")
        self.artists = [{"id": f"UCdemo{i:03d}", "name": n} for i, n in enumerate(sorted(names))]
        self.catalog = {}
        vid = 0
        for a in self.artists:
            songs = []
            for k in range(r.randint(12, 40)):
                vid += 1
                album = f"{_title(r)}"
                songs.append({
                    "videoId": f"demo{vid:06d}",
                    "title": _title(r),
                    "artists": [{"name": a["name"], "id": a["id"]}],
                    "album": {"name": album, "id": None},
                    "duration_seconds": r.randint(130, 360),
                    "thumbnails": [],
                    "likeStatus": "INDIFFERENT",
                })
            self.catalog[a["id"]] = songs
        lib_artists = self.artists[:18]
        self.lib_artist_ids = {a["id"] for a in lib_artists}
        self.library, self.liked = [], []
        for a in lib_artists:
            songs = self.catalog[a["id"]]
            # libraries skew to the hits: take mostly from the top of each catalogue
            n = r.randint(4, 14)
            picks = sorted(set(min(len(songs) - 1, int(r.expovariate(1 / 6))) for _ in range(n)))
            for i in picks:
                s = dict(songs[i])
                if r.random() < 0.35:
                    s["likeStatus"] = "LIKE"
                    self.liked.append(s)
                self.library.append(s)
        self.related = {a["id"]: [x["id"] for x in r.sample(self.artists, 6) if x["id"] != a["id"]] for a in self.artists}
        # history: the same few hits on repeat, which is exactly the problem
        hot = sorted(self.library, key=lambda s: s["videoId"])[:25]
        buckets = ["Today", "Yesterday", "This week", "Last week", "November 2026", "October 2026"]
        self.history = [dict(s, played=r.choice(buckets)) for s in r.sample(hot, 20)]
        # Uploads (built without `r`, so the rest of the fake world is unchanged): some by an
        # artist YT Music knows, some by one it doesn't. Upload artists get private browse ids.
        private = "FEmusic_library_privately_owned_artist_detail_"
        known, unknown = lib_artists[0]["name"], "The Basement Tapes"
        self.uploads = [
            {
                "entityId": f"t_po_demo{i}",
                "videoId": f"upl{i:08d}",
                "title": f"{'Live' if i < 4 else 'Demo'} Take {i + 1}",
                "artists": [{"name": known if i < 4 else unknown, "id": private + ("a" if i < 4 else "b")}],
                "album": {"name": "Uploads", "id": "FEmusic_library_privately_owned_release_detail_demo"},
                "duration_seconds": 200 + i,
                "thumbnails": [],
                "likeStatus": "LIKE" if i == 0 else "INDIFFERENT",
            }
            for i in range(9)
        ]
        self.history.append(dict(self.uploads[5], played="Today"))
        # Songs YouTube would label as made with generative AI: one whole artist, plus two library songs.
        self.ai_labelled = {s["videoId"] for s in self.catalog[self.artists[-1]["id"]]}
        self.ai_labelled |= {self.library[3]["videoId"], self.library[10]["videoId"]}
        self.r = r
        # New releases (also built without `r`): three library artists have something recent,
        # one has an old album that must never count as new, and YouTube's shelf suggests an
        # album by an artist you don't have.
        now = time.time()
        self.releases = {}
        for i, a, title, kind, days_ago, n in [
            (1, lib_artists[1], "Night Drive Sessions", "Album", 4, 8),
            (2, lib_artists[2], "Golden Hour", "Single", 12, 1),
            (3, lib_artists[3], "Static Bloom", "EP", 30, 4),
            (4, lib_artists[4], "Early Recordings", "Album", 3000, 6),
            (5, self.artists[40], "Lunar Parade", "Album", 6, 7),
        ]:
            out = now - days_ago * 86400
            self.releases[f"MPREdemo{i}"] = {
                "browseId": f"MPREdemo{i}", "title": title, "type": kind, "artist": a, "published": out,
                "year": str(time.localtime(out).tm_year),
                "tracks": [
                    {"videoId": f"rel{i:02d}{k:05d}", "title": title if n == 1 else f"{title} {k + 1}",
                     "artists": [{"name": a["name"], "id": a["id"]}], "album": title,
                     "duration_seconds": 170 + 9 * k, "thumbnails": None, "isAvailable": True}
                    for k in range(n)
                ],
            }
        self.home_new = ["MPREdemo5", "MPREdemo1"]

    def get_library_songs(self, limit=25, **_):
        return self.library

    def get_liked_songs(self, limit=100):
        return {"tracks": self.liked}

    def get_library_upload_songs(self, limit=25, **_):
        return self.uploads

    def get_library_artists(self, limit=25, **_):
        return [{"browseId": a["id"], "artist": a["name"], "thumbnails": []} for a in self.artists if a["id"] in self.lib_artist_ids]

    def get_history(self):
        return self.history

    def get_artist(self, channelId):
        a = next(x for x in self.artists if x["id"] == channelId)
        return {
            "name": a["name"],
            "channelId": a["id"],
            "thumbnails": [],
            "songs": {"browseId": "VL" + a["id"], "results": self.catalog[a["id"]][:5]},
            "albums": {"results": self._releases_by(a["id"], single=False)},
            "singles": {"results": self._releases_by(a["id"], single=True)},
            "related": {"results": [{"browseId": i, "title": next(x["name"] for x in self.artists if x["id"] == i)} for i in self.related[a["id"]]]},
        }

    def _releases_by(self, artist_id, single):
        return [
            {"title": x["title"], "type": x["type"] if single else None, "year": x["year"], "browseId": x["browseId"], "thumbnails": []}
            for x in self.releases.values() if x["artist"]["id"] == artist_id and (x["type"] == "Single") == single
        ]

    def get_album(self, browseId):
        x = self.releases[browseId]
        return {"title": x["title"], "type": x["type"], "year": x["year"], "thumbnails": [], "tracks": x["tracks"]}

    def get_home(self, limit=3):
        return [
            {"title": "Listen again", "contents": []},
            {"title": "New releases", "contents": [
                {"title": x["title"], "type": x["type"], "browseId": x["browseId"], "thumbnails": [],
                 "artists": [{"name": x["artist"]["name"], "id": x["artist"]["id"]}]}
                for x in (self.releases[b] for b in self.home_new)
            ]},
        ]

    def get_playlist(self, playlistId, limit=100, **_):
        pid = playlistId.removeprefix("VL")
        if pid in self._pls():  # one of your playlists
            return {"tracks": [{"videoId": v} for v in self._pls()[pid]["items"]]}
        return {"tracks": self.catalog[pid][: limit or None]}

    def get_watch_playlist(self, videoId=None, limit=25, radio=False, **_):
        src = next((aid for aid, s in self.catalog.items() if any(x["videoId"] == videoId for x in s)), None)
        pool = [s for aid in [src] + self.related.get(src, []) if aid for s in self.catalog[aid][:10]]
        tracks = self.r.sample(pool, min(limit, len(pool)))
        # most demo songs have lyrics; every fifth has none, so that case can be tried too
        lyrics = f"MPLYdemo{videoId}" if videoId and sum(map(ord, videoId)) % 5 else None
        return {"tracks": [{**t, "length": f"{t['duration_seconds'] // 60}:{t['duration_seconds'] % 60:02d}", "thumbnail": []} for t in tracks],
                "lyrics": lyrics}

    def get_lyrics(self, browseId, timestamps=False):
        """Made-up lines, one every 3 seconds of the 30-second demo chime (plain on request)."""
        from types import SimpleNamespace

        r = random.Random(browseId)
        lines = [" ".join(r.sample(WORDS, 4)).capitalize() for _ in range(10)]
        if not timestamps:
            return {"lyrics": "\n".join(lines), "source": "Source: Demo", "hasTimestamps": False}
        return {"lyrics": [SimpleNamespace(text=t, start_time=i * 3000, end_time=i * 3000 + 2900, id=i + 1) for i, t in enumerate(lines)],
                "source": "Source: Demo", "hasTimestamps": True}

    # playlists: kept in memory, enough to try Save to playlist
    playlists = None

    def _pls(self):
        if self.playlists is None:
            self.playlists = {"PLdemo1": {"title": "Road trip", "items": []}, "PLdemo2": {"title": "Deep cuts I love", "items": []}}
        return self.playlists

    def get_library_playlists(self, limit=25):
        pls = [{"playlistId": "LM", "title": "Liked Music", "count": len(self.liked)}]
        return pls + [{"playlistId": k, "title": v["title"], "count": len(v["items"])} for k, v in self._pls().items()]

    def add_playlist_items(self, playlistId, videoIds, duplicates=False, **_):
        items = self._pls()[playlistId.removeprefix("VL")]["items"]
        if not duplicates and set(videoIds) & set(items):
            return {"status": "STATUS_FAILED", "actions": []}
        items.extend(videoIds)
        return {"status": "STATUS_SUCCEEDED", "playlistEditResults": []}

    def create_playlist(self, title, description, privacy_status="PRIVATE", video_ids=None, **_):
        pid = f"PLdemo{len(self._pls()) + 1}"
        self._pls()[pid] = {"title": title, "items": list(video_ids or [])}
        return pid

    def rate_song(self, videoId, rating="INDIFFERENT"):
        return {}

    def get_song(self, videoId, **_):
        for x in self.releases.values():
            if x["published"] and any(t["videoId"] == videoId for t in x["tracks"]):
                when = datetime.fromtimestamp(x["published"], timezone.utc).isoformat()
                return {"microformat": {"microformatDataRenderer": {"publishDate": when}}}
        return {}

    def add_history_item(self, song):
        return None


def tone_wav(vid: str, seconds: int = 30) -> bytes:
    """A short, quiet two-note chime per track so demo playback is audible and distinct."""
    rate = 22050
    h = sum(map(ord, vid))
    f1, f2 = 220 + (h % 12) * 22, 330 + (h % 7) * 33
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(rate * seconds):
            t = i / rate
            env = math.exp(-3 * (t % 1.0))
            f = f1 if int(t) % 2 == 0 else f2
            frames += struct.pack("<h", int(6000 * env * math.sin(2 * math.pi * f * t)))
        w.writeframes(bytes(frames))
    return buf.getvalue()
