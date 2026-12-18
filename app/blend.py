"""Blend: one queue that mixes your picks with songs from a friend's library on the same server.

A friend's library is only used if they've switched on "Let others blend with my library" in their
Settings. Only their saved and liked songs are used: never their uploads (private to them), their
history or their thumbs. Your own thumbs-down songs and blocked artists still never play.
"""

from __future__ import annotations

import math
import random
import time

from .db import DB, track_dict


def friend_picks(mine: DB, theirs: DB, friend: str, n: int, *, exclude: set[str], hide_ai: bool,
                 temperature: float, cooldown_hours: float, now: float | None = None,
                 rng: random.Random | None = None) -> list[dict]:
    """Up to n songs from the friend's library, favouring their most-played and liked songs, songs
    you haven't heard, and songs you both have."""
    now = now or time.time()
    rng = rng or random.Random()
    their_plays = {r["video_id"]: r["n"] for r in theirs.q(
        "SELECT video_id, COUNT(*) n FROM plays WHERE skipped=0 GROUP BY video_id")}
    their_blocked = {r["id"] for r in theirs.q("SELECT id FROM artists WHERE blocked=1")}
    rows = theirs.q(
        f"""SELECT * FROM tracks WHERE in_library=1 AND upload=0 AND rating>=0
            {"AND COALESCE(ai,0)=0" if hide_ai else ""}""")

    my_stats = {r["video_id"]: r for r in mine.q(
        "SELECT video_id, COUNT(*) n, SUM(skipped) s, MAX(ts) last FROM plays GROUP BY video_id")}
    my_tracks = {r["video_id"]: r for r in mine.q("SELECT video_id, rating, liked, in_library, ai FROM tracks")}
    my_blocked = {r["id"] for r in mine.q("SELECT id FROM artists WHERE blocked=1")}
    cool = now - cooldown_hours * 3600

    top = max(their_plays.values(), default=0)
    cands = []
    for r in rows:
        vid, aid = r["video_id"], r["artist_id"]
        mt = my_tracks.get(vid)
        st = my_stats.get(vid)
        if vid in exclude or aid in my_blocked or aid in their_blocked:
            continue
        if mt and (mt["rating"] < 0 or (hide_ai and mt["ai"] == 1)):
            continue
        if st and (st["last"] or 0) > cool:
            continue
        both = bool(mt and (mt["in_library"] or mt["liked"]))
        fav = math.log1p(their_plays.get(vid, 0)) / math.log1p(top) if top else 0.0
        score = 1.0 * fav + 0.6 * bool(r["liked"]) + 0.8 * (st is None) + 0.5 * both
        if st and st["n"]:
            score -= 1.2 * (st["s"] or 0) / st["n"]
        cands.append((score, r, both, fav))

    temp = max(0.1, float(temperature))
    picks: list[dict] = []
    while cands and len(picks) < n:
        best = max(c[0] for c in cands)
        weights = [math.exp((c[0] - best) / temp) for c in cands]
        x = rng.random() * sum(weights)
        for i, w in enumerate(weights):
            x -= w
            if x <= 0:
                break
        score, r, both, fav = cands.pop(i)
        t = track_dict(r)
        mt = my_tracks.get(t["video_id"])
        reason = "In both your libraries" if both else f"From {friend}'s library"
        extra = "one of their most played" if fav >= 0.6 else "they liked it" if r["liked"] else ""
        picks.append({
            **{k: t.get(k) for k in ("video_id", "title", "artist", "artist_id", "album", "duration", "thumb")},
            "artists": t["artists"],
            "liked": bool(mt and mt["liked"]), "rating": mt["rating"] if mt else 0,
            "in_library": bool(mt and mt["in_library"]), "upload": False,
            "pool": "blend", "score": round(score, 3), "features": None, "contrib": None,
            "why": " · ".join(x for x in (reason, extra) if x),
        })
    return picks


def merge(mine: list[dict], theirs: list[dict], n: int, spacing: int) -> list[dict]:
    """Alternate yours and theirs, leaving out songs already queued, and taking from the other
    list when the next one would repeat an artist too soon (a repeat only if neither list can avoid it)."""
    out: list[dict] = []
    seen: set[str] = set()
    lists = [list(mine), list(theirs)]
    turn = 0
    while len(out) < n:
        lists = [[t for t in li if t["video_id"] not in seen] for li in lists]
        if not any(lists):
            break
        recent = {t["artist_id"] for t in out[-spacing:]} if spacing else set()
        chosen = None
        for k in (turn, 1 - turn):
            i = next((i for i, t in enumerate(lists[k]) if t["artist_id"] not in recent), None)
            if i is not None:
                chosen = lists[k].pop(i)
                break
        if chosen is None:
            chosen = (lists[turn] or lists[1 - turn]).pop(0)
        seen.add(chosen["video_id"])
        out.append(chosen)
        turn = 1 - turn
    return out


def remember(db: DB, picks: list[dict]):
    """Keep the friend's songs in your own database, so plays, stats and Finds know them."""
    for t in picks:
        db.upsert_track({**t, "artists": t.get("artists") or []}, source="blend")

