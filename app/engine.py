"""The discovery engine.

A queue is built in two steps, both controlled by a *profile*:

1. **Pools.**  Every candidate track belongs to one of three pools:
     - ``library``        songs you saved or liked
     - ``known_artists``  songs you haven't saved, by artists you already have
     - ``new_artists``    songs by artists you don't have yet (found via related artists / radio)
   Each queue slot first picks a pool using the profile's ``mix`` percentages.

2. **Scores.**  Inside the pool, every track gets a score from a handful of features, each
   between 0 and 1, multiplied by the profile's ``weights``:

     staleness       how long since you last played it (never played = 1)
     rarity          how few times you've played it
     depth           how far down the artist's popularity list it sits (deep cut = 1)
     liked           you liked it / gave it a thumbs up
     artist_fatigue  (penalty) how much of that artist you've heard lately
     skips           (penalty) how often you skip it
     closeness       (seeded sessions only) how close it is to the seed
     fresh           it's from an album or single that came out recently (out today = 1)

   A track is then *sampled* with probability proportional to exp(score / temperature):
   low temperature = always the top-scored tracks, high temperature = adventurous.

Hard rules applied on top: thumbs-down tracks and blocked artists never play, tracks played
within ``cooldown_hours`` are skipped, and the same artist can't appear twice within
``artist_spacing`` slots.  Every pick carries an explanation of why it was chosen.
"""

from __future__ import annotations

import copy
import json
import math
import random
import time
from dataclasses import dataclass, field

from .db import DB

DAY = 86400.0
POOLS = ("library", "known_artists", "new_artists")
FEATURES = ("staleness", "rarity", "depth", "liked", "artist_fatigue", "skips", "closeness", "fresh")
PENALTIES = {"artist_fatigue", "skips"}

DEFAULT_PROFILE = {
    "name": "Deep Cuts",
    "description": "Your own library, weighted hard toward songs you never or rarely play.",
    "mix": {"library": 70, "known_artists": 20, "new_artists": 10},
    "weights": {
        "staleness": 1.0,
        "rarity": 1.6,
        "depth": 0.8,
        "liked": 0.2,
        "artist_fatigue": 1.0,
        "skips": 1.2,
        "closeness": 1.5,
        "fresh": 1.0,
    },
    "temperature": 0.35,
    "artist_spacing": 4,
    "cooldown_hours": 72,
    "staleness_days": 90,
    "fatigue_days": 14,
    "min_duration": 60,
    "max_duration": 900,
    "never_played_only": False,
    "fresh_only": False,  # only songs from new releases
    "boost_artists": {},  # artist_id -> multiplier added to score, e.g. {"UC..": 0.5}
}


def _preset(name, desc, **over):
    p = copy.deepcopy(DEFAULT_PROFILE)
    p["name"], p["description"] = name, desc
    for k, v in over.items():
        if isinstance(v, dict):
            p[k].update(v)
        else:
            p[k] = v
    return p


PRESETS = [
    DEFAULT_PROFILE,
    _preset(
        "Never Played",
        "Only library songs with zero plays. Clears the backlog.",
        mix={"library": 100, "known_artists": 0, "new_artists": 0},
        never_played_only=True, temperature=0.6,
    ),
    _preset(
        "Artist Deep Dive",
        "Album tracks and B-sides from artists you already love.",
        mix={"library": 35, "known_artists": 60, "new_artists": 5},
        weights={"depth": 2.0, "rarity": 1.0}, artist_spacing=2,
    ),
    _preset(
        "Explorer",
        "Mostly artists you've never saved, anchored by a few favourites.",
        mix={"library": 25, "known_artists": 25, "new_artists": 50},
        weights={"depth": 0.2, "liked": 0.6}, temperature=0.5,
    ),
    _preset(
        "New Releases",
        "Only albums and singles from the last few weeks: your artists first, then YouTube Music's picks.",
        mix={"library": 10, "known_artists": 70, "new_artists": 20},
        weights={"fresh": 2.0, "depth": 0.0}, fresh_only=True, artist_spacing=2, temperature=0.5,
    ),
    _preset(
        "Comfort Food",
        "Liked songs you haven't heard in a while. No surprises.",
        mix={"library": 100, "known_artists": 0, "new_artists": 0},
        weights={"rarity": 0.2, "liked": 2.0, "depth": 0.0, "staleness": 1.4},
        cooldown_hours=24, temperature=0.25,
    ),
]


def normalize_profile(p: dict | None) -> dict:
    """Fill any missing keys from the default so older saved profiles keep working."""
    out = copy.deepcopy(DEFAULT_PROFILE)
    for k, v in (p or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k != "boost_artists":
            out[k].update({kk: vv for kk, vv in v.items()})
        else:
            out[k] = v
    return out


@dataclass
class Cand:
    track: dict
    pool: str
    feats: dict = field(default_factory=dict)
    score: float = 0.0
    via: str | None = None


class Engine:
    def __init__(self, db: DB, rng: random.Random | None = None):
        self.db = db
        self.rng = rng or random.Random()

    # ------------------------------------------------------------------ data
    def _load(self, profile: dict, now: float):
        db = self.db
        stats = {
            r["video_id"]: r
            for r in db.q(
                """SELECT video_id, COUNT(*) n, SUM(skipped) skips, MAX(ts) last
                   FROM plays GROUP BY video_id"""
            )
        }
        since = now - profile["fatigue_days"] * DAY
        art_recent = {
            r["artist_id"]: r["n"]
            for r in db.q(
                """SELECT t.artist_id, COUNT(*) n FROM plays p JOIN tracks t ON t.video_id=p.video_id
                   WHERE p.ts>? AND p.skipped=0 GROUP BY t.artist_id""",
                (since,),
            )
        }
        artists = {r["id"]: dict(r) for r in db.q("SELECT * FROM artists")}
        known = {a for a, r in artists.items() if r["in_library"]}
        blocked = {a for a, r in artists.items() if r["blocked"]}
        tracks = [dict(r) for r in db.q("SELECT * FROM tracks WHERE rating>=0")]
        return stats, art_recent, artists, known, blocked, tracks

    def _neighbourhood(self, seed: dict, artists: dict) -> dict[str, float]:
        """closeness by video_id or 'a:'+artist_id for a seeded session."""
        close: dict[str, float] = {}
        if seed.get("video_id"):
            for r in self.db.q("SELECT dst, pos FROM edges WHERE src=?", (seed["video_id"],)):
                close[r["dst"]] = max(close.get(r["dst"], 0), 1.0 - min(r["pos"], 50) / 60)
        aid = seed.get("artist_id")
        if aid:
            close["a:" + aid] = 1.0
            for rid in json.loads((artists.get(aid) or {}).get("related") or "[]")[:10]:
                close.setdefault("a:" + rid, 0.6)
        return close

    # ------------------------------------------------------------------ scoring
    def candidates(
        self, profile: dict, *, seed: dict | None = None, now: float | None = None, hide_ai: bool = False,
        fresh_days: float = 60,
    ) -> list[Cand]:
        p = normalize_profile(profile)
        now = now or time.time()
        stats, art_recent, artists, known, blocked, tracks = self._load(p, now)
        max_recent = max(art_recent.values(), default=0) or 1
        close = self._neighbourhood(seed, artists) if seed else None
        w = p["weights"]
        boosts = p.get("boost_artists") or {}

        out: list[Cand] = []
        for t in tracks:
            aid = t["artist_id"]
            if aid in blocked:
                continue
            if hide_ai and t.get("ai") == 1:  # YouTube labels it as made with generative AI
                continue
            if (t.get("snoozed_until") or 0) > now:  # "not now" — back after the snooze ends
                continue
            dur = t["duration"] or 0
            if dur and not (p["min_duration"] <= dur <= p["max_duration"]):
                continue
            st = stats.get(t["video_id"])
            plays = st["n"] if st else 0
            if p["never_played_only"] and plays:
                continue
            age = (now - t["released"]) / DAY if t.get("released") else None
            fresh = 0.0 if age is None else max(0.0, 1.0 - max(age, 0.0) / max(fresh_days, 1))
            if p["fresh_only"] and not fresh:
                continue
            if t["in_library"]:
                pool = "library"
            elif aid in known:
                pool = "known_artists"
            else:
                pool = "new_artists"

            closeness = 0.0
            if close is not None:
                closeness = max(close.get(t["video_id"], 0.0), close.get("a:" + (aid or ""), 0.0))
                if closeness <= 0:
                    continue  # seeded sessions stay in the seed's neighbourhood

            days = (now - st["last"]) / DAY if st and st["last"] else None
            rank = t["artist_rank"]
            f = {
                "staleness": 1.0 if days is None else min(1.0, days / max(p["staleness_days"], 1)),
                "rarity": 1.0 / (1.0 + plays),
                "depth": 0.5 if rank is None else min(1.0, math.log1p(rank) / math.log1p(40)),
                "liked": 1.0 if (t["liked"] or t["rating"] > 0) else 0.0,
                "artist_fatigue": art_recent.get(aid, 0) / max_recent,
                "skips": ((st["skips"] or 0) / (plays + 1)) if st else 0.0,
                "closeness": closeness,
                "fresh": fresh,
            }
            score = sum((-1 if k in PENALTIES else 1) * w.get(k, 0) * v for k, v in f.items())
            score += float(boosts.get(aid, 0) or 0)
            via = (artists.get(aid) or {}).get("via")
            out.append(Cand(t, pool, f, score, via))
        return out

    # ------------------------------------------------------------------ sampling
    def build_queue(
        self,
        profile: dict,
        n: int = 15,
        *,
        exclude: set[str] | None = None,
        recent_artists: list[str] | None = None,
        seed: dict | None = None,
        now: float | None = None,
        hide_ai: bool = False,
        fresh_days: float = 60,
    ) -> list[dict]:
        p = normalize_profile(profile)
        now = now or time.time()
        exclude = set(exclude or ())
        cands = self.candidates(p, seed=seed, now=now, hide_ai=hide_ai, fresh_days=fresh_days)

        cool_since = now - p["cooldown_hours"] * 3600
        cooled = {r["video_id"] for r in self.db.q("SELECT DISTINCT video_id FROM plays WHERE ts>? AND imported=0", (cool_since,))}
        if seed and seed.get("video_id"):
            exclude.add(seed["video_id"])
        recent = list(recent_artists or [])
        if not recent_artists:
            recent = [
                r["artist_id"]
                for r in self.db.q(
                    "SELECT t.artist_id FROM plays p JOIN tracks t ON t.video_id=p.video_id ORDER BY p.ts DESC LIMIT ?",
                    (p["artist_spacing"],),
                )
            ]

        by_pool: dict[str, list[Cand]] = {k: [] for k in POOLS}
        for c in cands:
            if c.track["video_id"] in exclude or c.track["video_id"] in cooled:
                continue
            by_pool[c.pool].append(c)

        temp = max(0.02, float(p["temperature"]))
        queue: list[dict] = []
        spacing = int(p["artist_spacing"])
        for _ in range(n):
            recent_set = set(recent[-spacing:]) if spacing else set()
            spaced = {k: [c for c in by_pool[k] if c.track["artist_id"] not in recent_set] for k in POOLS}
            # Prefer pools that can honour artist spacing; only relax spacing if none can.
            avail = {k: v for k, v in spaced.items() if v} or {k: v for k, v in by_pool.items() if v}
            if not avail:
                break
            mix = {k: max(0.0, float(p["mix"].get(k, 0))) for k in avail}
            if sum(mix.values()) <= 0:
                # the pools you asked for are used up (or spacing blocks them): fall back to what's left,
                # but never to a pool you set to 0 while another pool still has songs
                wanted = [k for k in POOLS if float(p["mix"].get(k, 0)) > 0 and by_pool[k]]
                if wanted:
                    avail = {k: by_pool[k] for k in wanted}
                mix = {k: 1.0 for k in avail}
            pool = self._weighted_choice(list(mix), list(mix.values()))
            pick = self._softmax_pick(avail[pool], temp)
            by_pool[pool].remove(pick)
            recent.append(pick.track["artist_id"])
            queue.append(self.explain(pick, p, now))
        return queue

    def _weighted_choice(self, items, weights):
        total = sum(weights)
        r = self.rng.random() * total
        for it, w in zip(items, weights):
            r -= w
            if r <= 0:
                return it
        return items[-1]

    def _softmax_pick(self, cands: list[Cand], temp: float) -> Cand:
        top = max(c.score for c in cands)
        if temp <= 0.02:  # temperature 0 = strictly the best (ties broken at random)
            return self.rng.choice([c for c in cands if c.score >= top - 1e-9])
        weights = [math.exp((c.score - top) / temp) for c in cands]
        return self._weighted_choice(cands, weights)

    # ------------------------------------------------------------------ explanations
    POOL_LABEL = {"library": "Library", "known_artists": "Your artist, unsaved", "new_artists": "New artist"}

    def explain(self, c: Cand, p: dict, now: float | None = None) -> dict:
        t, f, w = c.track, c.feats, p["weights"]
        contrib = {k: round((-1 if k in PENALTIES else 1) * w.get(k, 0) * v, 3) for k, v in f.items()}
        reasons = ["Your upload" if t.get("upload") else self.POOL_LABEL[c.pool]]
        if f.get("fresh"):
            days = int(((now or time.time()) - t["released"]) // DAY)
            reasons.insert(1, "new release · " + ("out today" if days <= 0 else "out yesterday" if days == 1 else f"out {days} days ago"))
        if c.pool == "new_artists" and c.via:
            via = self.db.q("SELECT name FROM artists WHERE id=?", (c.via,))
            if via and via[0]["name"]:
                reasons[0] = f"New · via {via[0]['name']}"
        if f["rarity"] == 1.0:
            reasons.append("never played")
        elif f["rarity"] >= 0.33:
            reasons.append(f"played {round(1 / f['rarity'] - 1)}×")
        days = f["staleness"] * p["staleness_days"]
        if f["rarity"] < 1 and days >= 7:
            reasons.append("not heard in " + (f"{int(days)}+ days" if f["staleness"] == 1 else f"{int(days)} days"))
        if t["artist_rank"] is not None and t["artist_rank"] >= 10:
            reasons.append(f"deep cut #{t['artist_rank'] + 1}")
        if f["liked"]:
            reasons.append("liked")
        if f["closeness"] > 0:
            reasons.append("close to your seed")
        if f["artist_fatigue"] > 0.6:
            reasons.append("artist heard a lot lately")
        return {
            **{k: t[k] for k in ("video_id", "title", "artist", "artist_id", "album", "duration", "thumb", "liked", "rating", "in_library")},
            "upload": bool(t.get("upload")),
            "artists": json.loads(t["artists"]) if isinstance(t["artists"], str) else t["artists"],
            "pool": c.pool,
            "score": round(c.score, 3),
            "features": {k: round(v, 3) for k, v in f.items()},
            "contrib": contrib,
            "why": " · ".join(reasons),
        }

    # ------------------------------------------------------------------ stats
    def pool_sizes(self, profile: dict, hide_ai: bool = False, fresh_days: float = 60) -> dict:
        sizes = {k: 0 for k in POOLS}
        for c in self.candidates(profile, hide_ai=hide_ai, fresh_days=fresh_days):
            sizes[c.pool] += 1
        return sizes
