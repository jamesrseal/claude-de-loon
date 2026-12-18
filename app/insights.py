"""Your listening, in numbers (the Stats page), and tuning suggestions drawn from it.

Every play since this was added records the pool its song came from and the tuning that picked it.
Older plays don't, so their pool is worked out from where the song came from (see POOL_SQL).
"""

from __future__ import annotations

import copy
import time

from .db import DB
from .engine import normalize_profile

DAY = 86400.0
POOLS = ("library", "known_artists", "new_artists")
POOL_NAME = {"library": "Your library", "known_artists": "Your artists, unsaved", "new_artists": "New artists",
             "manual": "Added by you", "blend": "Blend"}

# A play's pool: as recorded, or (for plays from before that) a best guess from the song's origin.
POOL_SQL = """CASE
  WHEN p.pool IS NOT NULL AND p.pool != '' THEN p.pool
  WHEN t.source IN ('library','upload') THEN 'library'
  WHEN a.in_library = 1 THEN 'known_artists'
  WHEN t.source IN ('related','radio','release','artist') THEN 'new_artists'
  WHEN t.in_library = 1 THEN 'library'
  ELSE 'new_artists' END"""

PLAYS_SQL = f"""SELECT p.video_id, p.ts, p.listened, p.skipped, p.profile, {POOL_SQL} pool,
       t.artist_id, t.artist, t.title, t.thumb, t.duration, t.artist_rank, t.released,
       t.liked, t.in_library, t.rating
FROM plays p JOIN tracks t ON t.video_id = p.video_id
LEFT JOIN artists a ON a.id = t.artist_id
WHERE p.imported = 0 AND p.ts >= ?"""


def _rate(skips: int, n: int) -> float | None:
    return round(skips / n, 3) if n else None


def stats(db: DB, days: float = 30, now: float | None = None) -> dict:
    """The Stats page: totals, each pool's skip rate and keepers, top artists and songs, tunings."""
    now = now or time.time()
    since = now - days * DAY if days else 0
    rows = db.q(PLAYS_SQL, (since,))
    n = len(rows)
    skips = sum(r["skipped"] for r in rows)

    first_song = {r["video_id"]: r["f"] for r in db.q("SELECT video_id, MIN(ts) f FROM plays WHERE imported=0 GROUP BY video_id")}
    first_artist = {
        r["artist_id"]: r["f"]
        for r in db.q("""SELECT t.artist_id, MIN(p.ts) f FROM plays p JOIN tracks t ON t.video_id=p.video_id
                         WHERE p.imported=0 AND t.artist_id IS NOT NULL GROUP BY t.artist_id""")
    }

    pools: dict[str, dict] = {}
    for r in rows:
        d = pools.setdefault(r["pool"], {"plays": 0, "skips": 0, "songs": set(), "keepers": set()})
        d["plays"] += 1
        d["skips"] += r["skipped"]
        d["songs"].add(r["video_id"])
        if r["pool"] != "library" and (r["liked"] or r["in_library"] or r["rating"] > 0):
            d["keepers"].add(r["video_id"])
    order = [*POOLS, "blend", "manual"]
    by_pool = [
        {"pool": k, "name": POOL_NAME.get(k, k), "plays": d["plays"], "skip_rate": _rate(d["skips"], d["plays"]),
         "songs": len(d["songs"]), "keepers": None if k == "library" else len(d["keepers"])}
        for k, d in sorted(pools.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else 99)
    ]

    artists: dict[str, dict] = {}
    songs: dict[str, dict] = {}
    for r in rows:
        if r["artist_id"]:
            a = artists.setdefault(r["artist_id"], {"id": r["artist_id"], "name": r["artist"], "plays": 0})
            a["plays"] += 0 if r["skipped"] else 1
        s = songs.setdefault(r["video_id"], {"video_id": r["video_id"], "title": r["title"], "artist": r["artist"],
                                             "artist_id": r["artist_id"], "thumb": r["thumb"], "duration": r["duration"], "plays": 0})
        s["plays"] += 0 if r["skipped"] else 1

    tunings: dict[str, dict] = {}
    for r in rows:
        if r["profile"]:
            t = tunings.setdefault(r["profile"], {"name": r["profile"], "plays": 0, "skips": 0, "last": 0})
            t["plays"] += 1
            t["skips"] += r["skipped"]
            t["last"] = max(t["last"], r["ts"])

    return {
        "days": days,
        "plays": n,
        "minutes": round(sum(min(r["listened"] or 0, 3600) for r in rows) / 60),
        "skip_rate": _rate(skips, n),
        "artists": len({r["artist_id"] for r in rows if r["artist_id"]}),
        "new_songs": sum(1 for v, f in first_song.items() if f >= since and v in songs),
        "new_artists": sum(1 for a, f in first_artist.items() if f >= since and a in artists),
        "pools": by_pool,
        "top_artists": sorted((a for a in artists.values() if a["plays"]), key=lambda a: -a["plays"])[:10],
        "top_songs": sorted((s for s in songs.values() if s["plays"]), key=lambda s: -s["plays"])[:10],
        "tunings": [
            {"name": t["name"], "plays": t["plays"], "skip_rate": _rate(t["skips"], t["plays"]), "last": t["last"]}
            for t in sorted(tunings.values(), key=lambda t: -t["last"])
        ],
        "since_recorded": (db.q("SELECT MIN(ts) f FROM plays WHERE profile IS NOT NULL")[0]["f"]),
    }


# ---------------------------------------------------------------------------
# suggestions
# ---------------------------------------------------------------------------

WEIGHT_RANGE = {"depth": (-2.0, 3.0)}  # every other weight: 0..3, as on the Tune tab
SUGGEST_DAYS = 30
DISMISS_FOR = 30 * DAY


def _clamp_w(k: str, v: float) -> float:
    lo, hi = WEIGHT_RANGE.get(k, (0.0, 3.0))
    return round(min(hi, max(lo, v)), 1)


def _pct(x: float) -> str:
    return f"{round(100 * x)}%"


def suggestions(db: DB, profile: dict, now: float | None = None) -> list[dict]:
    """Changes to the tuning in use that your last month of listening points to. Each one says
    what it noticed, and carries the exact change (merged into the tuning when you press Apply)."""
    now = now or time.time()
    p = normalize_profile(profile)
    rows = db.q(PLAYS_SQL, (now - SUGGEST_DAYS * DAY,))
    out: list[dict] = []

    def add(sid: str, title: str, detail: str, change: dict):
        out.append({"id": sid, "title": title, "detail": detail, "change": change})

    # 1. Pools: move part of the queue from the pool you skip most to the one you skip least.
    stat = {k: [0, 0] for k in POOLS}
    for r in rows:
        if r["pool"] in stat:
            stat[r["pool"]][0] += 1
            stat[r["pool"]][1] += r["skipped"]
    rated = {k: s[1] / s[0] for k, s in stat.items() if s[0] >= 12 and p["mix"].get(k, 0) > 0}
    moved_from = None
    if len(rated) >= 2:
        worst = max(rated, key=rated.get)
        best = min(rated, key=rated.get)
        if rated[worst] >= 0.45 and rated[worst] - rated[best] >= 0.2:
            step = min(10, p["mix"][worst])
            mix = dict(p["mix"])
            mix[worst] -= step
            mix[best] += step
            moved_from = worst
            add(f"pool:{worst}", f"Less from {POOL_NAME[worst]}",
                f"You skipped {_pct(rated[worst])} of the songs from {POOL_NAME[worst]} this month, "
                f"against {_pct(rated[best])} from {POOL_NAME[best]}. Move {step} points of the mix to {POOL_NAME[best]}.",
                {"mix": mix})

    # 2. Discovery is going well: more new artists.
    new = [r for r in rows if r["pool"] == "new_artists"]
    kept = {r["video_id"] for r in new if r["liked"] or r["in_library"] or r["rating"] > 0}
    if moved_from != "new_artists" and len(new) >= 12 and p["mix"].get("new_artists", 0) < 50:
        skip = sum(r["skipped"] for r in new) / len(new)
        heard = len({r["video_id"] for r in new})
        if skip <= 0.3 and len(kept) >= 3:
            mix = dict(p["mix"])
            donor = max((k for k in ("library", "known_artists") if mix.get(k, 0) >= 10), key=lambda k: mix[k], default=None)
            if donor:
                mix[donor] -= 10
                mix["new_artists"] = mix.get("new_artists", 0) + 10
                add("pool:more_new", "More new artists",
                    f"You kept {len(kept)} of the {heard} new-artist songs you heard this month, and skipped only "
                    f"{_pct(skip)}. Give new artists 10 more points of the mix.", {"mix": mix})

    # 3. Deep cuts against the hits.
    deep = [r for r in rows if r["artist_rank"] is not None and r["artist_rank"] >= 20]
    hits = [r for r in rows if r["artist_rank"] is not None and r["artist_rank"] < 10]
    if len(deep) >= 10 and len(hits) >= 10:
        dr = sum(r["skipped"] for r in deep) / len(deep)
        hr = sum(r["skipped"] for r in hits) / len(hits)
        w = p["weights"]["depth"]
        if dr - hr >= 0.2 and w > -2:
            add("depth:down", "Fewer deep cuts",
                f"You skipped {_pct(dr)} of the deep cuts you heard, against {_pct(hr)} of the hits. "
                f"Turn Deep cut down from {w:g} to {_clamp_w('depth', w - 0.5):g}.",
                {"weights": {"depth": _clamp_w("depth", w - 0.5)}})
        elif hr - dr >= 0.2 and w < 3:
            add("depth:up", "More deep cuts",
                f"You skipped {_pct(hr)} of the hits you heard, but only {_pct(dr)} of the deep cuts. "
                f"Turn Deep cut up from {w:g} to {_clamp_w('depth', w + 0.5):g}.",
                {"weights": {"depth": _clamp_w("depth", w + 0.5)}})

    # 4. Adventure: lots of skips, tighten it; almost none, loosen it.
    if len(rows) >= 25:
        r_all = sum(r["skipped"] for r in rows) / len(rows)
        t = float(p["temperature"])
        if r_all >= 0.45 and t >= 0.3:
            add("adventure:down", "A little less adventure",
                f"You skipped {_pct(r_all)} of all songs this month. Lower Adventure from {t:g} to {round(t - 0.1, 2):g}, "
                "so picks stick closer to the songs that score best for you.", {"temperature": round(t - 0.1, 2)})
        elif r_all <= 0.1 and len(rows) >= 40 and t <= 0.8:
            add("adventure:up", "A little more adventure",
                f"You skipped only {_pct(r_all)} of songs this month. Raise Adventure from {t:g} to {round(t + 0.1, 2):g} "
                "for more surprises.", {"temperature": round(t + 0.1, 2)})

    # 5. One artist taking over the last two weeks.
    recent = [r for r in rows if r["ts"] >= now - 14 * DAY and not r["skipped"] and r["artist_id"]]
    if len(recent) >= 20:
        counts: dict[str, int] = {}
        for r in recent:
            counts[r["artist_id"]] = counts.get(r["artist_id"], 0) + 1
        top = max(counts, key=counts.get)
        share = counts[top] / len(recent)
        w = p["weights"]["artist_fatigue"]
        if share >= 0.2 and w < 3:
            name = next(r["artist"] for r in recent if r["artist_id"] == top)
            add("fatigue:up", "More variety",
                f"{name} was {_pct(share)} of what you played in the last two weeks. "
                f"Turn Artist fatigue up from {w:g} to {_clamp_w('artist_fatigue', w + 0.5):g}.",
                {"weights": {"artist_fatigue": _clamp_w("artist_fatigue", w + 0.5)}})

    # 6. New releases that don't land.
    fresh = [r for r in rows if r["released"]]
    if len(fresh) >= 10:
        fr = sum(r["skipped"] for r in fresh) / len(fresh)
        w = p["weights"]["fresh"]
        if fr >= 0.5 and w > 0.5:
            add("fresh:down", "Fewer new releases",
                f"You skipped {_pct(fr)} of the new-release songs you heard. "
                f"Turn New release down from {w:g} to {_clamp_w('fresh', w - 0.5):g}.",
                {"weights": {"fresh": _clamp_w("fresh", w - 0.5)}})

    dismissed = db.get("suggest_dismissed") or {}
    return [s for s in out if now - dismissed.get(s["id"], 0) > DISMISS_FOR]


def dismiss(db: DB, sid: str, now: float | None = None):
    d = {k: v for k, v in (db.get("suggest_dismissed") or {}).items() if (now or time.time()) - v <= DISMISS_FOR}
    d[sid] = now or time.time()
    db.put("suggest_dismissed", d)


def apply_change(profile: dict, change: dict) -> dict:
    """A suggestion's change merged into a tuning (the browser does the same when you press Apply)."""
    p = copy.deepcopy(profile)
    for k, v in change.items():
        if isinstance(v, dict):
            p[k] = {**(p.get(k) or {}), **v}
        else:
            p[k] = v
    return p

