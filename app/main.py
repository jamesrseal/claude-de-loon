"""Claude de Loon (codename Deepcut): a self-hosted YouTube Music player with a discovery algorithm you control."""

import asyncio
import hashlib
import json
import hmac
import logging
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from . import ailabels, config, share
from .db import DB, track_dict
from .engine import PRESETS, Engine, normalize_profile
from .stream import Resolver, fetch_loudness
from . import ytm
from .ytm import Syncer, make_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("deepcut")

STATIC = Path(__file__).parent / "static"

db = DB(config.DB_PATH)
engine = Engine(db)
_client = {"yt": None}


def client():
    if _client["yt"] is None:
        _client["yt"] = make_client(config.AUTH_FILE, config.DEMO)
    return _client["yt"]


if config.DEMO:
    ytm.PAUSE = 0  # no real servers to be polite to

syncer = Syncer(db, client)
resolver = Resolver(config.COOKIES_FILE, config.AUTH_FILE)
http = httpx.AsyncClient(timeout=httpx.Timeout(20, read=60), follow_redirects=True)


async def _fetch_ai_label(vid: str) -> bool | None:
    if config.DEMO:  # the fake account knows its own "AI" songs; never ask YouTube about demo ids
        return vid in client().ai_labelled
    return await ailabels.fetch_label(http, vid)


ai_labels = ailabels.AILabels(db, _fetch_ai_label)

@asynccontextmanager
async def lifespan(_app):
    stop = threading.Event()
    if not config.DEMO:
        threading.Thread(target=_auto_sync_loop, args=(stop,), daemon=True, name="auto-sync").start()
    yield
    stop.set()
    await http.aclose()


def _auto_sync_loop(stop: threading.Event):
    """Keep the library fresh without anyone pressing Sync: library daily, everything weekly."""
    if stop.wait(120):  # let the server settle after a (re)start
        return
    while True:
        try:
            _auto_sync_tick()
        except Exception:
            log.warning("automatic sync check failed", exc_info=True)
        if stop.wait(1800):
            return


def _auto_sync_tick(now: float | None = None) -> str | None:
    """One check: start whichever sync is due. Returns "full", "library" or None."""
    s = settings()
    now = now or time.time()
    recently_tried = now - (db.get("last_auto_attempt") or 0) < 6 * 3600  # don't hammer a failing sync
    if not s["auto_sync"] or syncer.status["running"] or recently_tried or client() is None:
        return None
    kind = ytm.due_sync(now, db.get("last_sync"), db.get("last_full_sync"))
    if kind:
        db.put("last_auto_attempt", now)
        log.info("automatic %s sync", kind)
        syncer.start(s, full=kind == "full")
    return kind


app = FastAPI(title="Claude de Loon", docs_url=None, redoc_url=None, lifespan=lifespan)


def settings() -> dict:
    return {**config.DEFAULT_SETTINGS, **(db.get("settings") or {})}


# ---------------------------------------------------------------------------
# optional password (set DEEPCUT_PASSWORD) — worth it if this sits behind your reverse proxy
# ---------------------------------------------------------------------------

def _stream_key() -> str:
    """Unlocks /api/stream only. Cast devices fetch audio themselves, without your login cookie."""
    return hmac.new(config.SECRET.encode(), b"stream:" + config.PASSWORD.encode(), hashlib.sha256).hexdigest()[:32]


def _token() -> str:
    return hmac.new(config.SECRET.encode(), config.PASSWORD.encode(), hashlib.sha256).hexdigest()


LOGIN_HTML = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Claude de Loon</title><link rel=icon href=icon.svg><style>body{background:#0c1019;color:#efe6d8;font:16px system-ui;display:grid;place-items:center;height:100vh;margin:0}
form{display:grid;gap:12px;width:260px}input,button{font:inherit;padding:12px;border-radius:10px;border:1px solid #3a342c;background:#1a1816;color:inherit}
button{background:#e8a33d;color:#1a1208;border:0;font-weight:600}</style>
<form method=post action=login><img src=icon.svg alt="" width=64 style="margin:0 auto"><h2 style="margin:0;text-align:center;font-style:italic">claude de <span style="color:#e0473a">loon</span></h2><input type=password name=password placeholder=Password autofocus><button>Unlock</button></form>"""


@app.middleware("http")
async def guard(request: Request, call_next):
    if not config.PASSWORD:
        return await call_next(request)
    path = request.url.path.rstrip("/").rsplit("/", 1)[-1]
    if path in ("login", "manifest.webmanifest", "icon.svg", "favicon-32.png", "icon-180.png", "icon-192.png", "icon-512.png") or hmac.compare_digest(request.cookies.get("deepcut", ""), _token()):
        return await call_next(request)
    if "/api/stream/" in request.url.path and hmac.compare_digest(request.query_params.get("k", ""), _stream_key()):
        return await call_next(request)
    if "/api/" in request.url.path:
        return JSONResponse({"detail": "locked"}, status_code=401)
    return HTMLResponse(LOGIN_HTML)


@app.post("/login")
async def login(request: Request):
    form = await request.form()
    resp = RedirectResponse("./", status_code=303)
    if hmac.compare_digest(str(form.get("password", "")), config.PASSWORD):
        resp.set_cookie("deepcut", _token(), max_age=180 * 86400, httponly=True, samesite="lax")
    return resp


# ---------------------------------------------------------------------------
# status / setup / sync
# ---------------------------------------------------------------------------

@app.get("/api/status")
def status():
    c = db.q(
        """SELECT SUM(in_library) lib, SUM(liked) liked, SUM(upload) uploads, COUNT(*) total,
                  (SELECT COUNT(*) FROM artists WHERE in_library=1) artists,
                  (SELECT COUNT(*) FROM plays WHERE imported=0) plays,
                  SUM(ai=1) ai_hidden
           FROM tracks"""
    )[0]
    return {
        "connected": config.DEMO or config.AUTH_FILE.exists(),
        "demo": config.DEMO,
        "sync": syncer.status,
        "counts": dict(c),
        "settings": settings(),
        "stream_key": _stream_key() if config.PASSWORD else "",
    }


class SetupIn(BaseModel):
    headers: str


@app.post("/api/setup")
def setup(body: SetupIn):
    from ytmusicapi import YTMusic, setup as yt_setup

    # Write to a scratch file and prove the headers work before replacing ones that might.
    tmp = config.AUTH_FILE.with_suffix(".new")
    try:
        yt_setup(filepath=str(tmp), headers_raw=body.headers)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        raise HTTPException(400, f"Couldn't read those headers: {e}")
    try:
        account = YTMusic(str(tmp)).get_account_info().get("accountName")
    except Exception as e:
        tmp.unlink(missing_ok=True)
        log.warning("header check failed: %r", e)
        raise HTTPException(
            400, "YouTube Music didn't accept those headers. Make sure you're signed in, then copy them again from a fresh browse request."
        )
    tmp.replace(config.AUTH_FILE)
    _client["yt"] = None
    return {"ok": True, "account": account}


class SyncIn(BaseModel):
    full: bool = True


@app.post("/api/sync")
def sync(body: SyncIn):
    started = syncer.start(settings(), full=body.full)
    return {"started": started, "sync": syncer.status}


@app.put("/api/settings")
def put_settings(body: dict):
    s = settings()
    for k, v in body.items():
        if k in config.DEFAULT_SETTINGS:
            s[k] = type(config.DEFAULT_SETTINGS[k])(v)
    db.put("settings", s)
    return s


# ---------------------------------------------------------------------------
# profiles
# ---------------------------------------------------------------------------

@app.get("/api/profiles")
def profiles():
    saved = {r["name"]: normalize_profile(json.loads(r["data"])) for r in db.q("SELECT * FROM profiles")}
    out = {p["name"]: {**normalize_profile(p), "preset": True} for p in PRESETS}
    for name, p in saved.items():
        out[name] = {**p, "preset": name in out, "custom": True}
    return {"profiles": list(out.values()), "active": db.get("active_profile", PRESETS[0]["name"])}


@app.put("/api/profiles/{name}")
def save_profile(name: str, body: dict):
    p = normalize_profile({**body, "name": name})
    p.pop("preset", None), p.pop("custom", None)
    db.x("INSERT OR REPLACE INTO profiles(name,data) VALUES(?,?)", (name, json.dumps(p)))
    db.put("active_profile", name)
    return p


@app.delete("/api/profiles/{name}")
def delete_profile(name: str):
    db.x("DELETE FROM profiles WHERE name=?", (name,))
    return {"ok": True}


class ShareIn(BaseModel):
    profile: dict


@app.post("/api/share")
def share_code(body: ShareIn):
    """A code anyone running Claude de Loon can import. It holds the tuning and nothing else."""
    return {"code": share.encode(body.profile), "profile": share.portable(body.profile)}


class ShareOpenIn(BaseModel):
    text: str


@app.post("/api/share/open")
def share_open(body: ShareOpenIn):
    """Read a shared code or link (without saving it), so it can be previewed first."""
    try:
        return {"profile": share.decode(body.text[:10_000])}
    except share.ShareError as e:
        raise HTTPException(400, str(e))


@app.put("/api/active/{name}")
def set_active(name: str):
    db.put("active_profile", name)
    return {"active": name}


# ---------------------------------------------------------------------------
# queue
# ---------------------------------------------------------------------------

class QueueIn(BaseModel):
    profile: dict
    n: int = 15
    exclude: list[str] = []
    recent_artists: list[str] = []
    seed: dict | None = None


@app.post("/api/queue")
async def queue(body: QueueIn):
    st = settings()
    hide_ai, fresh_days = bool(st["hide_ai"]), float(st["release_days"])

    def build():
        return engine.build_queue(
            body.profile, min(body.n, 100), exclude=set(body.exclude), recent_artists=body.recent_artists or None,
            seed=body.seed, hide_ai=hide_ai, fresh_days=fresh_days,
        )

    q = await run_in_threadpool(build)
    if hide_ai:
        # Check the picks against YouTube's AI label; if any are labelled, the engine now knows
        # to skip them, so pick again (a few rounds at most), then drop any that are left.
        hidden: set[str] = set()
        for attempt in range(3):
            flagged = await ai_labels.check([t["video_id"] for t in q])
            hidden |= flagged
            if not flagged or attempt == 2:
                break  # every pick in q has now been checked
            q = await run_in_threadpool(build)
        q = [t for t in q if t["video_id"] not in hidden]
    pools = await run_in_threadpool(engine.pool_sizes, body.profile, hide_ai, fresh_days)
    return {"queue": q, "pools": pools}


class SeedIn(BaseModel):
    video_id: str | None = None
    artist_id: str | None = None


@app.post("/api/seed")
def seed(body: SeedIn):
    """Start a session around a track or artist. For a track we also pull its YT Music radio."""
    out = {"video_id": body.video_id, "artist_id": body.artist_id, "label": None}
    if body.video_id:
        t = db.track(body.video_id)
        if not t:
            raise HTTPException(404, "unknown track")
        out["artist_id"] = t["artist_id"]
        out["label"] = f"{t['title']} — {t['artist']}"
        yt = client()
        if yt is not None and not db.q("SELECT 1 FROM edges WHERE src=? LIMIT 1", (body.video_id,)):
            syncer.radio_for(yt, body.video_id)
    elif body.artist_id:
        a = db.q("SELECT name FROM artists WHERE id=?", (body.artist_id,))
        out["label"] = a[0]["name"] if a else body.artist_id
    return out


@app.get("/api/search")
def search(q: str):
    like = f"%{q.strip()}%"
    tracks = [
        track_dict(r)
        for r in db.q(
            "SELECT * FROM tracks WHERE title LIKE ? OR artist LIKE ? ORDER BY in_library DESC, liked DESC LIMIT 25",
            (like, like),
        )
    ]
    artists = [dict(r) for r in db.q("SELECT id,name,in_library,thumb,blocked FROM artists WHERE name LIKE ? ORDER BY in_library DESC LIMIT 10", (like,))]
    return {"tracks": tracks, "artists": artists}


# ---------------------------------------------------------------------------
# feedback
# ---------------------------------------------------------------------------

class EventIn(BaseModel):
    video_id: str
    listened: float
    duration: float
    skipped: bool


def _report_history(vid: str):
    try:
        yt = client()
        yt.add_history_item(yt.get_song(vid))
    except Exception:
        log.warning("history report failed for %s", vid, exc_info=True)


@app.post("/api/event")
def event(body: EventIn):
    if body.listened < 3:  # a mis-tap, not a judgement
        return {"ok": True, "ignored": True}
    db.record_play(body.video_id, body.listened, body.duration, body.skipped)
    if not body.skipped and settings()["report_history"] and client() is not None:
        threading.Thread(target=_report_history, args=(body.video_id,), daemon=True).start()
    return {"ok": True}


class RateIn(BaseModel):
    video_id: str
    rating: int  # 1, 0, -1


@app.post("/api/rate")
def rate(body: RateIn):
    r = max(-1, min(1, body.rating))
    # 0 = no opinion: un-liking (or undoing a thumbs down) is not the same as a thumbs down.
    # Anything but a like also clears the like you made in YouTube Music, as YTM does.
    db.x("UPDATE tracks SET rating=?, liked=CASE WHEN ?<1 THEN 0 ELSE liked END WHERE video_id=?", (r, r, body.video_id))
    if settings()["sync_ratings"] and client() is not None:
        try:
            client().rate_song(body.video_id, {1: "LIKE", -1: "DISLIKE", 0: "INDIFFERENT"}[r])
            if r == 1:  # liking it in YTM puts it in Liked Music, i.e. your library
                db.x("UPDATE tracks SET liked=1, in_library=1 WHERE video_id=?", (body.video_id,))
        except Exception as e:
            log.warning("rate sync failed: %s", e)
    return {"ok": True, "rating": r}


# ---------------------------------------------------------------------------
# playlists (Save to playlist)
# ---------------------------------------------------------------------------

def _yt_or_400():
    yt = client()
    if yt is None:
        raise HTTPException(400, "Connect your YouTube Music account in Settings first.")
    return yt


@app.get("/api/playlists")
def playlists_list():
    yt = _yt_or_400()
    try:
        pls = yt.get_library_playlists(limit=None)
    except Exception as e:
        log.warning("playlists failed: %s", e)
        raise HTTPException(502, "Couldn't load your playlists from YouTube Music.")
    # Liked Music and Episodes for later can't take songs this way (👍 is how you like a song).
    return {
        "playlists": [
            {"id": p["playlistId"], "title": p.get("title") or "Untitled", "count": p.get("count")}
            for p in pls if p.get("playlistId") and p["playlistId"] not in ("LM", "SE")
        ]
    }


class PlaylistAddIn(BaseModel):
    video_id: str | None = None
    video_ids: list[str] = []

    def ids(self) -> list[str]:
        return list(dict.fromkeys(self.video_ids or ([self.video_id] if self.video_id else [])))


@app.post("/api/playlists/{playlist_id}/add")
def playlist_add(playlist_id: str, body: PlaylistAddIn):
    yt = _yt_or_400()
    ids = body.ids()
    if not ids:
        raise HTTPException(400, "No songs to add.")
    skipped = 0
    if len(ids) > 1:  # adding many: leave out the ones already there instead of failing on them
        try:
            have = {t.get("videoId") for t in (yt.get_playlist(playlist_id, limit=None).get("tracks") or [])}
        except Exception:
            have = set()
        skipped = sum(1 for v in ids if v in have)
        ids = [v for v in ids if v not in have]
        if not ids:
            raise HTTPException(409, "They're all in that playlist already.")
    try:
        r = yt.add_playlist_items(playlist_id, ids)
    except Exception as e:
        log.warning("add to playlist failed: %s", e)
        raise HTTPException(502, "YouTube Music couldn't add it to that playlist.")
    if not (isinstance(r, dict) and "SUCCEEDED" in str(r.get("status", ""))):
        raise HTTPException(409, "YouTube Music didn't add it. It may already be in that playlist.")
    return {"ok": True, "added": len(ids), "skipped": skipped}


class PlaylistNewIn(BaseModel):
    title: str
    video_id: str | None = None
    video_ids: list[str] = []


@app.post("/api/playlists")
def playlist_new(body: PlaylistNewIn):
    yt = _yt_or_400()
    title = body.title.strip()[:150]
    if not title:
        raise HTTPException(400, "Give the playlist a name.")
    try:
        ids = list(dict.fromkeys(body.video_ids or ([body.video_id] if body.video_id else [])))
        pid = yt.create_playlist(title, "", video_ids=ids)  # private by default
    except Exception as e:
        log.warning("create playlist failed: %s", e)
        pid = None
    if not isinstance(pid, str):
        raise HTTPException(502, "YouTube Music couldn't create the playlist.")
    return {"id": pid, "title": title}


class SnoozeIn(BaseModel):
    video_id: str
    days: float = 30  # 0 = wake it up now


@app.post("/api/snooze")
def snooze(body: SnoozeIn):
    """'Not now': keep a song out of queues for a while, without the permanence of 👎."""
    until = time.time() + body.days * 86400 if body.days > 0 else None
    db.x("UPDATE tracks SET snoozed_until=? WHERE video_id=?", (until, body.video_id))
    return {"ok": True, "until": until}


@app.get("/api/snoozed")
def snoozed():
    rows = db.q(
        "SELECT video_id, title, artist, snoozed_until FROM tracks WHERE snoozed_until>? ORDER BY snoozed_until",
        (time.time(),),
    )
    return {"tracks": [dict(r) for r in rows]}


@app.get("/api/session")
def session_get():
    """The queue and the song you're on, so another device can carry on where this one left off."""
    return db.get("session") or {}


@app.put("/api/session")
async def session_put(request: Request):
    raw = await request.body()
    if len(raw) > 512_000:
        raise HTTPException(413, "Session too large.")
    data = json.loads(raw or b"{}")
    data["saved"] = time.time()
    db.put("session", data)
    return {"saved": data["saved"]}


@app.get("/api/finds")
def finds():
    """Songs Deepcut brought in from outside your library (artist catalogues, related artists,
    radio, new releases) that you played here and then liked or saved."""
    rows = db.q(
        """SELECT t.video_id, t.title, t.artist, t.album, t.thumb, t.source, t.liked, t.in_library,
                  MIN(p.ts) first_played, COUNT(p.id) plays
           FROM tracks t JOIN plays p ON p.video_id=t.video_id AND p.imported=0
           WHERE t.source IN ('artist','related','radio','release') AND t.upload=0
             AND (t.liked=1 OR t.in_library=1 OR t.rating=1)
           GROUP BY t.video_id ORDER BY first_played DESC LIMIT 300"""
    )
    return {"tracks": [dict(r) for r in rows]}


@app.get("/api/releases")
def releases():
    """Albums, EPs and singles out in the last `release_days` days: by your artists, and from
    YouTube Music's own New releases shelf. Each comes with its songs, in album order."""
    st = settings()
    now = time.time()
    since = now - float(st["release_days"]) * 86400
    rows = db.q(
        """SELECT r.* FROM releases r LEFT JOIN artists a ON a.id=r.artist_id
           WHERE r.hidden=0 AND r.released>=? AND COALESCE(a.blocked,0)=0
             AND (r.year IS NULL OR r.year>=?)
           ORDER BY r.released DESC""",
        (since, time.localtime(since).tm_year),
    )
    played = {r["video_id"] for r in db.q("SELECT DISTINCT video_id FROM plays")}
    out = []
    for r in rows:
        tracks = [
            {**track_dict(t), "played": t["video_id"] in played}
            for t in db.q(
                f"""SELECT * FROM tracks WHERE release_id=? AND rating>=0 {"AND COALESCE(ai,0)=0" if st["hide_ai"] else ""}
                    ORDER BY release_pos""",
                (r["id"],),
            )
        ]
        if tracks:
            out.append({**dict(r), "tracks": tracks})
    return {"releases": out, "days": st["release_days"], "checked": db.get("releases_checked")}


class HideIn(BaseModel):
    hidden: bool = True


@app.post("/api/releases/{release_id}/hide")
def release_hide(release_id: str, body: HideIn):
    """Hide a release from New releases; its songs also stop counting as new in queues."""
    r = db.q("SELECT released FROM releases WHERE id=?", (release_id,))
    if not r:
        raise HTTPException(404, "No such release")
    db.x("UPDATE releases SET hidden=? WHERE id=?", (1 if body.hidden else 0, release_id))
    db.x("UPDATE tracks SET released=? WHERE release_id=?", (None if body.hidden else r[0]["released"], release_id))
    return {"ok": True}


@app.get("/api/loudness/{vid}")
async def loudness(vid: str):
    """How far above YouTube's loudness target a song is, so the player can turn it down."""
    if config.DEMO:
        return {"db": None}
    row = db.q("SELECT loudness, upload FROM tracks WHERE video_id=?", (vid,))
    if row and row[0]["loudness"] is not None:
        return {"db": row[0]["loudness"]}
    if row and row[0]["upload"]:
        return {"db": None}  # private uploads can't be looked up anonymously
    value = await run_in_threadpool(fetch_loudness, vid)
    if value is not None:
        db.x("UPDATE tracks SET loudness=? WHERE video_id=?", (value, vid))
    return {"db": value}


@app.put("/api/artist/{artist_id}/block")
def block(artist_id: str, body: dict):
    db.x(
        "INSERT INTO artists(id,blocked) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET blocked=excluded.blocked",
        (artist_id, 1 if body.get("blocked") else 0),
    )
    return {"ok": True}


@app.get("/api/stats")
def stats():
    now = time.time()
    lib = db.q(
        """SELECT COUNT(*) n, SUM(CASE WHEN p.c IS NULL THEN 1 ELSE 0 END) never
           FROM tracks t LEFT JOIN (SELECT video_id, COUNT(*) c FROM plays GROUP BY video_id) p
           ON p.video_id=t.video_id WHERE t.in_library=1"""
    )[0]
    top = db.q(
        """SELECT t.artist name, COUNT(*) n FROM plays p JOIN tracks t ON t.video_id=p.video_id
           WHERE p.ts>? GROUP BY t.artist_id ORDER BY n DESC LIMIT 8""",
        (now - 30 * 86400,),
    )
    blocked = db.q("SELECT id, name FROM artists WHERE blocked=1")
    return {
        "library": lib["n"],
        "never_played": lib["never"] or 0,
        "top_artists_30d": [dict(r) for r in top],
        "blocked": [dict(r) for r in blocked],
        "plays_30d": db.q("SELECT COUNT(*) n FROM plays WHERE ts>? AND imported=0", (now - 30 * 86400,))[0]["n"],
    }


# ---------------------------------------------------------------------------
# audio
# ---------------------------------------------------------------------------

@app.get("/api/stream/{vid}")
async def stream(vid: str, request: Request):
    if config.DEMO:
        from .demo import tone_wav

        return Response(tone_wav(vid), media_type="audio/wav")

    private = _is_upload(vid)
    for attempt in (1, 2):
        try:
            r = await run_in_threadpool(resolver.resolve, vid, private)
        except Exception as e:
            if private:
                log.warning(
                    "upload %s failed: %s — uploads play with your account's cookies: re-paste your headers "
                    "in Settings, or put an exported cookies.txt in the config folder", vid, e,
                )
            else:
                log.warning("resolve %s failed: %s", vid, e)
            raise HTTPException(502, "Couldn't get audio for this track")
        # YouTube's TV client (which yt-dlp picks when a JS runtime is present) issues URLs that
        # 403 until `available_at`, usually ~4s away. yt-dlp's own downloader waits; so must we.
        if (wait := r.available_at - time.time()) > 0:
            await asyncio.sleep(min(wait, 15))
        headers = {k: v for k, v in r.headers.items() if k.lower() in ("user-agent", "accept-language", "referer", "origin")}
        if "range" in request.headers:
            headers["Range"] = request.headers["range"]
        upstream = await http.send(http.build_request("GET", r.url, headers=headers), stream=True)
        if upstream.status_code in (403, 410) and attempt == 1:
            await upstream.aclose()
            resolver.invalidate(vid)
            continue
        out = {k: upstream.headers[k] for k in ("content-length", "content-range", "accept-ranges") if k in upstream.headers}
        out.setdefault("accept-ranges", "bytes")
        out["cache-control"] = "no-store"
        return StreamingResponse(
            upstream.aiter_raw(), status_code=upstream.status_code, media_type=r.mime, headers=out,
            background=BackgroundTask(upstream.aclose),
        )
    raise HTTPException(502, "Upstream refused the stream")


def _is_upload(vid: str) -> bool:
    return bool(db.q("SELECT 1 FROM tracks WHERE video_id=? AND upload=1", (vid,)))


@app.post("/api/prefetch/{vid}")
def prefetch(vid: str):
    """Resolve the next track while this one plays, so skipping doesn't mean ~7s of silence."""
    if not config.DEMO:
        def warm():
            try:
                resolver.resolve(vid, _is_upload(vid))
                if not db.q("SELECT 1 FROM tracks WHERE video_id=? AND (loudness IS NOT NULL OR upload=1)", (vid,)):
                    value = fetch_loudness(vid)
                    if value is not None:
                        db.x("UPDATE tracks SET loudness=? WHERE video_id=?", (value, vid))
            except Exception as e:
                log.info("prefetch %s failed: %s", vid, e)
        threading.Thread(target=warm, daemon=True).start()
    return {"ok": True}


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/icon.svg")
def icon():
    return FileResponse(STATIC / "icon.svg", media_type="image/svg+xml")


