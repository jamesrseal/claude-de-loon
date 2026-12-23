"""Claude de Loon (codename Deepcut): a self-hosted YouTube Music player with a discovery algorithm you control.

One server, several people: each account has its own YouTube Music connection and its own data
(see accounts.py and spaces.py). Every /api/ request acts on the signed-in person's space.
"""

import asyncio
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from . import ailabels, blend, config, cookies, insights, share
from . import ytm
from .accounts import ROLES, AccountError, Accounts, public
from .db import track_dict
from .engine import PRESETS, normalize_profile
from .spaces import Space, Spaces
from .stream import fetch_loudness

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("deepcut")


class _HideStreamKeys(logging.Filter):
    """Access-log lines show each request's path, query and all; a stream key (?k=…) in there
    would let anyone who reads the log play music as that person, so it's blanked out."""

    KEY = re.compile(r"([?&]k=)[^&\s\"]*")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self.KEY.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.msg, str):
            record.msg = self.KEY.sub(r"\1***", record.msg)
        return True


logging.getLogger("uvicorn.access").addFilter(_HideStreamKeys())

STATIC = Path(__file__).parent / "static"
COOKIE = "loon_session"

if config.DEMO:
    ytm.PAUSE = 0  # no real servers to be polite to

http = httpx.AsyncClient(timeout=httpx.Timeout(20, read=60), follow_redirects=True)


async def _fetch_ai_label(sp: Space, vid: str) -> bool | None:
    if config.DEMO:  # the fake account knows its own "AI" songs; never ask YouTube about demo ids
        return vid in sp.client().ai_labelled
    return await ailabels.fetch_label(http, vid)


accounts = Accounts(config.SERVER_DB)
spaces = Spaces(accounts, _fetch_ai_label)

# First-time setup: until the root account exists, anyone who can reach the server could claim it.
# So setup asks for a code that's only printed in the server's log (or the old DEEPCUT_PASSWORD).
SETUP_CODE = "" if config.DEMO else "-".join(secrets.token_hex(2).upper() for _ in range(3))


def _announce_setup():
    if accounts.count() == 0 and SETUP_CODE:
        log.warning("\n\n    First-time setup: open Claude de Loon and enter this setup code: %s\n", SETUP_CODE)


@asynccontextmanager
async def lifespan(_app):
    _announce_setup()
    stop = threading.Event()
    if not config.DEMO:
        threading.Thread(target=_auto_sync_loop, args=(stop,), daemon=True, name="auto-sync").start()
    yield
    stop.set()
    await http.aclose()


def _auto_sync_loop(stop: threading.Event):
    """Keep everyone's library fresh without anyone pressing Sync: library daily, everything weekly."""
    if stop.wait(120):  # let the server settle after a (re)start
        return
    while True:
        for u in accounts.all():
            if u["disabled"]:
                continue
            try:
                sp = spaces.get(u)
                if sp.connected:
                    _auto_sync_tick(sp)
            except Exception:
                log.warning("automatic sync check failed for %s", u["username"], exc_info=True)
        if stop.wait(1800):
            return


def _auto_sync_tick(sp: Space, now: float | None = None) -> str | None:
    """One check for one account: start whichever sync is due. Returns "full", "library" or None."""
    s = sp.settings()
    now = now or time.time()
    db = sp.db
    recently_tried = now - (db.get("last_auto_attempt") or 0) < 6 * 3600  # don't hammer a failing sync
    if not s["auto_sync"] or sp.syncer.status["running"] or recently_tried or sp.client() is None:
        return None
    kind = ytm.due_sync(now, db.get("last_sync"), db.get("last_full_sync"))
    if kind:
        db.put("last_auto_attempt", now)
        log.info("automatic %s sync for account %s", kind, sp.uid)
        sp.syncer.start(s, full=kind == "full")
    return kind


app = FastAPI(title="Claude de Loon", docs_url=None, redoc_url=None, lifespan=lifespan)


@app.exception_handler(AccountError)
async def _account_error(_request, e: AccountError):
    return JSONResponse({"detail": str(e)}, status_code=400)


# ---------------------------------------------------------------------------
# signing in
# ---------------------------------------------------------------------------

def _stream_key(u: dict) -> str:
    """Unlocks /api/stream for one account. Cast devices fetch audio themselves, without the
    sign-in cookie. Changing the password changes the key."""
    sig = hmac.new(config.SECRET.encode(), f"stream:{u['id']}:{u['pw']}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{u['id']}.{sig}"


def _stream_user(k: str) -> dict | None:
    uid, _, _sig = (k or "").partition(".")
    if not uid.isdigit():
        return None
    u = accounts.get(int(uid))
    if not u or u["disabled"]:
        return None
    return u if hmac.compare_digest(k, _stream_key(u)) else None


PUBLIC = {"login", "setup", "manifest.webmanifest", "icon.svg", "favicon-32.png", "icon-180.png", "icon-192.png", "icon-512.png"}

PAGE = """<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Claude de Loon</title><link rel=icon href=icon.svg><style>
body{{background:#0c1019;color:#efe6d8;font:16px system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0}}
form{{display:grid;gap:12px;width:min(300px,88vw)}}input,button{{font:inherit;padding:12px;border-radius:10px;border:1px solid #3a342c;background:#1a1816;color:inherit}}
button{{background:#e8a33d;color:#1a1208;border:0;font-weight:600;cursor:pointer}}h2{{margin:0;text-align:center;font-style:italic}}
.lead{{margin:0;color:#b9ad9c;font-size:14px;line-height:1.45}}.err{{margin:0;color:#ff8a7a;font-size:14px}}label.rm{{display:flex;gap:8px;align-items:center;font-size:14px;color:#b9ad9c}}
label.rm input{{width:auto;padding:0}}code{{background:#1a1816;padding:1px 5px;border-radius:5px}}</style>
<form method=post action="{action}"><img src=icon.svg alt="" width=64 height=58 style="margin:0 auto">
<h2>claude de <span style="color:#e0473a">loon</span></h2>{body}</form></html>"""


def _login_page(error: str = "", username: str = "") -> str:
    body = (f"<p class=err role=alert>{html.escape(error)}</p>" if error else "") + f"""
<input name=username placeholder=Username autocomplete=username required autofocus value="{html.escape(username)}" aria-label=Username>
<input type=password name=password placeholder=Password autocomplete=current-password required aria-label=Password>
<label class=rm><input type=checkbox name=remember value=1 checked> Remember me for 30 days</label><button>Sign in</button>"""
    return PAGE.format(action="login", body=body)


def _setup_page(error: str = "", username: str = "") -> str:
    code = "" if not SETUP_CODE else """
<input name=code placeholder="Setup code" autocomplete=off required aria-label="Setup code">"""
    hint = "" if not SETUP_CODE else (
        " To prove this is your server, enter the <b>setup code</b> from its log (on Unraid: <b>Docker</b> → the container's icon → <b>Logs</b>)."
        + (" The old <code>DEEPCUT_PASSWORD</code> works too." if config.PASSWORD else "")
    )
    body = f"""<p class=lead>Welcome! Create the <b>root</b> account: the server's owner, who can add everyone else.{hint}</p>
{f"<p class=err role=alert>{html.escape(error)}</p>" if error else ""}
<input name=username placeholder=Username autocomplete=username required autofocus value="{html.escape(username)}" aria-label=Username>
<input type=password name=password placeholder="Password (8+ characters)" autocomplete=new-password required aria-label=Password>
<input type=password name=password2 placeholder="Password again" autocomplete=new-password required aria-label="Password again">{code}
<button>Create root account</button>"""
    return PAGE.format(action="setup", body=body)


def _secure(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"


def _sign_in(request: Request, uid: int, remember: bool) -> Response:
    token, life = accounts.new_session(uid, remember)
    resp = RedirectResponse("./", status_code=303)
    resp.set_cookie(COOKIE, token, max_age=life if remember else None, httponly=True, samesite="lax", secure=_secure(request))
    return resp


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if "/api/" not in path and path.rstrip("/").rsplit("/", 1)[-1] in PUBLIC:
        return await call_next(request)
    user = await run_in_threadpool(accounts.session_user, request.cookies.get(COOKIE))
    if user is None and "/api/stream/" in path:
        user = await run_in_threadpool(_stream_user, request.query_params.get("k", ""))
    if user:
        request.state.user = user
        return await call_next(request)
    if "/api/" in path:
        return JSONResponse({"detail": "Signed out"}, status_code=401)
    return HTMLResponse(_setup_page() if accounts.count() == 0 else _login_page())


@app.middleware("http")
async def fresh_after_updates(request: Request, call_next):
    """The page, its script and its styles: browsers check for a newer copy on every visit (a quick
    "not modified" when nothing changed), so an updated container shows up straight away instead
    of after the browser's own guess at how long its saved copy stays good."""
    resp = await call_next(request)
    p = request.url.path
    if (p == "/" or p.startswith("/static/") or p.endswith(".webmanifest")) and "cache-control" not in resp.headers:
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.post("/login")
async def login(request: Request):
    form = await request.form()
    username = str(form.get("username", ""))[:64]
    try:
        u = await run_in_threadpool(
            accounts.authenticate, username, str(form.get("password", ""))[:256], request.client.host if request.client else ""
        )
    except AccountError as e:
        return HTMLResponse(_login_page(str(e), username), status_code=401)
    return _sign_in(request, u["id"], form.get("remember") == "1")


_setup_lock = threading.Lock()


@app.post("/setup")
async def setup_root(request: Request):
    form = await request.form()
    username, pw = str(form.get("username", ""))[:64], str(form.get("password", ""))[:256]
    code = str(form.get("code", "")).strip()

    def make():
        with _setup_lock:
            if accounts.count():
                raise AccountError("This server is already set up. Sign in instead.")
            if SETUP_CODE and not (
                hmac.compare_digest(code.upper(), SETUP_CODE) or (config.PASSWORD and hmac.compare_digest(code, config.PASSWORD))
            ):
                raise AccountError("That setup code isn't right. It's in the server's log, and changes each time the server restarts.")
            if pw != str(form.get("password2", "")):
                raise AccountError("The two passwords don't match.")
            return accounts.create(username, pw, "root")

    try:
        u = await run_in_threadpool(make)
    except AccountError as e:
        if accounts.count():
            return RedirectResponse("./", status_code=303)
        return HTMLResponse(_setup_page(str(e), username), status_code=400)
    log.info("root account %s created", u["username"])
    return _sign_in(request, u["id"], True)


@app.post("/logout")
def logout(request: Request):
    accounts.end_session(request.cookies.get(COOKIE))
    resp = RedirectResponse("./", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


def _me(request: Request) -> Space:
    return spaces.get(request.state.user)


def _admin(request: Request) -> dict:
    u = request.state.user
    if u["role"] not in ("root", "admin"):
        raise HTTPException(403, "Only admins can manage accounts.")
    return u


Me = Annotated[Space, Depends(_me)]
Admin = Annotated[dict, Depends(_admin)]


# ---------------------------------------------------------------------------
# your account
# ---------------------------------------------------------------------------

def _me_info(u: dict) -> dict:
    return {"id": u["id"], "username": u["username"], "role": u["role"], "can_change_password": u["role"] != "guest"}


@app.get("/api/me")
def me(request: Request):
    return _me_info(request.state.user)


class PasswordIn(BaseModel):
    current: str
    new: str


@app.post("/api/me/password")
def change_password(request: Request, body: PasswordIn):
    u = request.state.user
    if u["role"] == "guest":
        raise HTTPException(403, "Guest accounts can't change their password. Ask an admin.")
    from .accounts import check_password

    if not check_password(body.current, u["pw"]):
        raise HTTPException(400, "Your current password isn't right.")
    accounts.update(u["id"], password=body.new)
    accounts.end_sessions(u["id"], keep=request.cookies.get(COOKIE))  # sign out everywhere else
    return {"ok": True, "stream_key": _stream_key(accounts.get(u["id"]))}


# ---------------------------------------------------------------------------
# accounts (admins)
# ---------------------------------------------------------------------------

def _user_row(u: dict) -> dict:
    sp_dir = config.CONFIG_DIR / u["data_dir"] if u["data_dir"] else config.CONFIG_DIR
    out = public(u)
    out.pop("data_dir", None)
    return {**out, "connected": config.DEMO or (sp_dir / "browser.json").exists() or (sp_dir / "cookies.txt").exists()}


@app.get("/api/users")
def users_list(actor: Admin):
    return {"users": [_user_row(u) for u in accounts.all()], "roles": [r for r in ROLES if r != "root"]}


class UserIn(BaseModel):
    username: str
    password: str
    role: str = "user"


@app.post("/api/users")
def users_add(actor: Admin, body: UserIn):
    if body.role not in ("admin", "user", "guest"):
        raise HTTPException(400, "New accounts can be admin, user or guest.")
    u = accounts.create(body.username, body.password, body.role)
    log.info("%s added account %s (%s)", actor["username"], u["username"], u["role"])
    return _user_row(u)


class UserEdit(BaseModel):
    username: str | None = None
    role: str | None = None
    disabled: bool | None = None
    password: str | None = None


@app.put("/api/users/{uid}")
def users_edit(uid: int, actor: Admin, body: UserEdit):
    target = accounts.get(uid)
    if not target:
        raise HTTPException(404, "No such account.")
    if target["role"] == "root" and actor["role"] != "root":
        raise HTTPException(403, "Only the root account can change the root account.")
    if uid == actor["id"] and (body.role not in (None, actor["role"]) or body.disabled):
        raise HTTPException(400, "You can't change your own account type or disable yourself.")
    u = accounts.update(uid, username=body.username, role=body.role, disabled=body.disabled, password=body.password)
    if body.password is not None and uid != actor["id"]:
        accounts.end_sessions(uid)  # a reset password signs them out everywhere
    return _user_row(u)


@app.delete("/api/users/{uid}")
def users_delete(uid: int, actor: Admin):
    """Delete an account and everything in it: its library copy, plays, tunings and settings.
    (Their YouTube Music account itself isn't touched.)"""
    target = accounts.get(uid)
    if not target:
        raise HTTPException(404, "No such account.")
    if uid == actor["id"]:
        raise HTTPException(400, "You can't delete your own account.")
    if target["role"] == "root":
        raise HTTPException(403, "The root account can't be deleted.")
    if target["role"] == "admin" and actor["role"] != "root":
        raise HTTPException(403, "Only the root account can delete an admin.")
    sp = spaces.get(target)
    if sp.syncer.status["running"]:
        raise HTTPException(409, "That account is syncing. Try again in a minute.")
    accounts.delete(uid)
    spaces.remove(target)
    log.info("%s deleted account %s", actor["username"], target["username"])
    return {"ok": True}


# ---------------------------------------------------------------------------
# status / connecting YouTube Music / sync
# ---------------------------------------------------------------------------

@app.get("/api/status")
def status(request: Request, sp: Me):
    c = sp.db.q(
        """SELECT SUM(in_library) lib, SUM(liked) liked, SUM(upload) uploads, COUNT(*) total,
                  (SELECT COUNT(*) FROM artists WHERE in_library=1) artists,
                  (SELECT COUNT(*) FROM plays WHERE imported=0) plays,
                  SUM(ai=1) ai_hidden
           FROM tracks"""
    )[0]
    u = request.state.user
    return {
        "connected": sp.connected,
        "sync_via": sp.sync_via(),
        "demo": config.DEMO,
        "sync": sp.syncer.status,
        "counts": dict(c),
        "settings": sp.settings(),
        "stream_key": _stream_key(u),
        "me": _me_info(u),
        "cookies": _cookie_info(sp),
        "version": config.VERSION,
    }


class SetupIn(BaseModel):
    headers: str


def _need_secure_upload(request: Request, what: str):
    """Sign-ins (headers, cookies.txt) only travel encrypted, or within the home network."""
    if not cookies.upload_allowed(request.url.scheme, request.client.host if request.client else "", request.headers):
        raise HTTPException(
            403, f"For your safety, {what} can only be added over a secure (https://) connection, "
            "or from a device on the same home network as the server.",
        )


@app.post("/api/setup")
def setup(request: Request, sp: Me, body: SetupIn):
    from ytmusicapi import YTMusic, setup as yt_setup

    _need_secure_upload(request, "YouTube Music headers")

    # Write to a scratch file and prove the headers work before replacing ones that might.
    tmp = sp.auth_file.with_suffix(".new")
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
    tmp.replace(sp.auth_file)
    sp.db.put("headers_signed_out", None)  # fresh headers get a fresh start
    sp.reset_client()
    return {"ok": True, "account": account}


class CookiesIn(BaseModel):
    text: str = Field(max_length=cookies.MAX_BYTES)


def _cookie_info(sp: Space) -> dict:
    return cookies.info(sp.cookies_file, sp.db.get("cookies_added"), sp.db.get("cookies_problem"))


@app.post("/api/cookies")
def cookies_add(request: Request, sp: Me, body: CookiesIn):
    """Add (or replace) this account's cookies.txt. Only a summary ever comes back, never the cookies."""
    _need_secure_upload(request, "a cookies.txt")
    try:
        content, n = cookies.clean(body.text)
    except cookies.CookieError as e:
        raise HTTPException(400, str(e))
    cookies.save(sp.cookies_file, content)
    sp.db.put("cookies_added", time.time())
    sp.db.put("cookies_problem", None)  # a fresh file gets a fresh start
    sp.reset_client()  # it may be what syncs
    log.info("account %s added a cookies.txt (%d cookies)", sp.uid, n)
    return {"ok": True, "cookies": _cookie_info(sp)}


@app.delete("/api/cookies")
def cookies_remove(sp: Me):
    sp.cookies_file.unlink(missing_ok=True)
    sp.db.put("cookies_added", None)
    sp.db.put("cookies_problem", None)
    sp.reset_client()
    log.info("account %s removed its cookies.txt", sp.uid)
    return {"ok": True, "cookies": _cookie_info(sp)}


class SyncIn(BaseModel):
    full: bool = True


@app.post("/api/sync")
def sync(sp: Me, body: SyncIn):
    started = sp.syncer.start(sp.settings(), full=body.full)
    return {"started": started, "sync": sp.syncer.status}


@app.put("/api/settings")
def put_settings(sp: Me, body: dict):
    s = sp.settings()
    for k, v in body.items():
        if k in config.DEFAULT_SETTINGS:
            s[k] = type(config.DEFAULT_SETTINGS[k])(v)
    sp.db.put("settings", s)
    return s


# ---------------------------------------------------------------------------
# profiles
# ---------------------------------------------------------------------------

@app.get("/api/profiles")
def profiles(sp: Me):
    saved = {r["name"]: {**normalize_profile(json.loads(r["data"])), "name": r["name"]} for r in sp.db.q("SELECT * FROM profiles")}
    out = {p["name"]: {**normalize_profile(p), "preset": True} for p in PRESETS}
    for name, p in saved.items():
        out[name] = {**p, "preset": name in out, "custom": True}
    return {"profiles": list(out.values()), "active": sp.db.get("active_profile", PRESETS[0]["name"])}


@app.put("/api/profiles/{name}")
def save_profile(sp: Me, name: str, body: dict):
    p = normalize_profile({**body, "name": name})
    p.pop("preset", None), p.pop("custom", None)
    sp.db.x("INSERT OR REPLACE INTO profiles(name,data) VALUES(?,?)", (name, json.dumps(p)))
    sp.db.put("active_profile", name)
    return p


@app.delete("/api/profiles/{name}")
def delete_profile(sp: Me, name: str):
    sp.db.x("DELETE FROM profiles WHERE name=?", (name,))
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
def set_active(sp: Me, name: str):
    sp.db.put("active_profile", name)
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
    blend: int | None = None  # another account's id: mix in songs from their library


def _blend_friend(sp: Space, uid: int) -> tuple[dict, Space]:
    """The account you want to blend with, if they've allowed it."""
    u = accounts.get(uid)
    if not u or u["disabled"] or uid == sp.uid:
        raise HTTPException(404, "No such account to blend with.")
    fsp = spaces.get(u)
    if not fsp.settings()["blend_ok"]:
        raise HTTPException(403, f"{u['username']} hasn't switched on Blend.")
    return u, fsp


@app.post("/api/queue")
async def queue(sp: Me, body: QueueIn):
    st = sp.settings()
    hide_ai, fresh_days = bool(st["hide_ai"]), float(st["release_days"])
    n = min(body.n, 100)
    friend = _blend_friend(sp, body.blend) if body.blend else None

    def build():
        mine = sp.engine.build_queue(
            body.profile, n, exclude=set(body.exclude), recent_artists=body.recent_artists or None,
            seed=None if friend else body.seed, hide_ai=hide_ai, fresh_days=fresh_days,
        )
        if not friend or not n:
            return mine
        p = normalize_profile(body.profile)
        theirs = blend.friend_picks(
            sp.db, friend[1].db, friend[0]["username"], n, exclude=set(body.exclude) | {t["video_id"] for t in mine},
            hide_ai=hide_ai, temperature=p["temperature"], cooldown_hours=p["cooldown_hours"],
        )
        blend.remember(sp.db, theirs)
        return blend.merge(mine, theirs, n, int(p["artist_spacing"]))

    q = await run_in_threadpool(build)
    if hide_ai:
        # Check the picks against YouTube's AI label; if any are labelled, the engine now knows
        # to skip them, so pick again (a few rounds at most), then drop any that are left.
        hidden: set[str] = set()
        for attempt in range(3):
            flagged = await sp.ai_labels.check([t["video_id"] for t in q])
            hidden |= flagged
            if not flagged or attempt == 2:
                break  # every pick in q has now been checked
            q = await run_in_threadpool(build)
        q = [t for t in q if t["video_id"] not in hidden]
    pools = await run_in_threadpool(sp.engine.pool_sizes, body.profile, hide_ai, fresh_days)
    return {"queue": q, "pools": pools}


class SeedIn(BaseModel):
    video_id: str | None = None
    artist_id: str | None = None


@app.post("/api/seed")
def seed(sp: Me, body: SeedIn):
    """Start a session around a track or artist. For a track we also pull its YT Music radio."""
    db = sp.db
    out = {"video_id": body.video_id, "artist_id": body.artist_id, "label": None}
    if body.video_id:
        t = db.track(body.video_id)
        if not t:
            raise HTTPException(404, "unknown track")
        out["artist_id"] = t["artist_id"]
        out["label"] = f"{t['title']} — {t['artist']}"
        yt = sp.client()
        if yt is not None and not db.q("SELECT 1 FROM edges WHERE src=? LIMIT 1", (body.video_id,)):
            sp.syncer.radio_for(yt, body.video_id)
    elif body.artist_id:
        a = db.q("SELECT name FROM artists WHERE id=?", (body.artist_id,))
        out["label"] = a[0]["name"] if a else body.artist_id
    return out


@app.get("/api/search")
def search(sp: Me, q: str):
    like = f"%{q.strip()}%"
    tracks = [
        track_dict(r)
        for r in sp.db.q(
            "SELECT * FROM tracks WHERE title LIKE ? OR artist LIKE ? ORDER BY in_library DESC, liked DESC LIMIT 25",
            (like, like),
        )
    ]
    artists = [dict(r) for r in sp.db.q("SELECT id,name,in_library,thumb,blocked FROM artists WHERE name LIKE ? ORDER BY in_library DESC LIMIT 10", (like,))]
    return {"tracks": tracks, "artists": artists}


# ---------------------------------------------------------------------------
# feedback
# ---------------------------------------------------------------------------

class EventIn(BaseModel):
    video_id: str
    listened: float
    duration: float
    skipped: bool
    pool: str | None = Field(None, max_length=20)  # where it came from: a pool, 'manual' or 'blend'
    profile: str | None = Field(None, max_length=80)  # the tuning that picked it


def _report_history(sp: Space, vid: str):
    try:
        yt = sp.client()
        yt.add_history_item(yt.get_song(vid))
    except Exception:
        log.warning("history report failed for %s", vid, exc_info=True)


@app.post("/api/event")
def event(sp: Me, body: EventIn):
    if body.listened < 3:  # a mis-tap, not a judgement
        return {"ok": True, "ignored": True}
    sp.db.record_play(body.video_id, body.listened, body.duration, body.skipped, pool=body.pool or None, profile=body.profile or None)
    if not body.skipped and sp.settings()["report_history"] and sp.client() is not None:
        threading.Thread(target=_report_history, args=(sp, body.video_id), daemon=True).start()
    return {"ok": True}


class RateIn(BaseModel):
    video_id: str
    rating: int  # 1, 0, -1


@app.post("/api/rate")
def rate(sp: Me, body: RateIn):
    r = max(-1, min(1, body.rating))
    # 0 = no opinion: un-liking (or undoing a thumbs down) is not the same as a thumbs down.
    # Anything but a like also clears the like you made in YouTube Music, as YTM does.
    sp.db.x("UPDATE tracks SET rating=?, liked=CASE WHEN ?<1 THEN 0 ELSE liked END WHERE video_id=?", (r, r, body.video_id))
    if sp.settings()["sync_ratings"] and sp.sync_via():
        if r == 1:  # liking it in YTM puts it in Liked Music, i.e. your library
            sp.db.x("UPDATE tracks SET liked=1, in_library=1 WHERE video_id=?", (body.video_id,))
        # Tell YouTube Music in the background: the rating is already saved here, and a slow or
        # signed-out YouTube shouldn't make the thumbs look broken.
        threading.Thread(target=_sync_rating, args=(sp, body.video_id, r), daemon=True).start()
    return {"ok": True, "rating": r}


def _sync_rating(sp: Space, vid: str, r: int):
    try:
        yt = sp.client()
        if yt is not None:
            yt.rate_song(vid, {1: "LIKE", -1: "DISLIKE", 0: "INDIFFERENT"}[r])
    except Exception as e:
        log.warning("rate sync failed: %s", e)


# ---------------------------------------------------------------------------
# playlists (Save to playlist)
# ---------------------------------------------------------------------------

def _yt_or_400(sp: Space):
    yt = sp.client()
    if yt is None:
        raise HTTPException(400, "Connect your YouTube Music account in Settings first.")
    return yt


@app.get("/api/playlists")
def playlists_list(sp: Me):
    yt = _yt_or_400(sp)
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
def playlist_add(sp: Me, playlist_id: str, body: PlaylistAddIn):
    yt = _yt_or_400(sp)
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
def playlist_new(sp: Me, body: PlaylistNewIn):
    yt = _yt_or_400(sp)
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
def snooze(sp: Me, body: SnoozeIn):
    """'Not now': keep a song out of queues for a while, without the permanence of 👎."""
    until = time.time() + body.days * 86400 if body.days > 0 else None
    sp.db.x("UPDATE tracks SET snoozed_until=? WHERE video_id=?", (until, body.video_id))
    return {"ok": True, "until": until}


@app.get("/api/snoozed")
def snoozed(sp: Me):
    rows = sp.db.q(
        "SELECT video_id, title, artist, snoozed_until FROM tracks WHERE snoozed_until>? ORDER BY snoozed_until",
        (time.time(),),
    )
    return {"tracks": [dict(r) for r in rows]}


@app.get("/api/session")
def session_get(sp: Me):
    """The queue and the song you're on, so another device can carry on where this one left off."""
    return sp.db.get("session") or {}


@app.put("/api/session")
async def session_put(sp: Me, request: Request):
    raw = await request.body()
    if len(raw) > 512_000:
        raise HTTPException(413, "Session too large.")
    data = json.loads(raw or b"{}")
    data["saved"] = time.time()
    sp.db.put("session", data)
    return {"saved": data["saved"]}


@app.get("/api/finds")
def finds(sp: Me):
    """Songs Deepcut brought in from outside your library (artist catalogues, related artists,
    radio, new releases) that you played here and then liked or saved."""
    rows = sp.db.q(
        """SELECT t.video_id, t.title, t.artist, t.album, t.duration, t.thumb, t.source, t.liked, t.in_library,
                  MIN(p.ts) first_played, COUNT(p.id) plays
           FROM tracks t JOIN plays p ON p.video_id=t.video_id AND p.imported=0
           WHERE t.source IN ('artist','related','radio','release','blend') AND t.upload=0
             AND (t.liked=1 OR t.in_library=1 OR t.rating=1)
           GROUP BY t.video_id ORDER BY first_played DESC LIMIT 300"""
    )
    return {"tracks": [dict(r) for r in rows]}


@app.get("/api/releases")
def releases(sp: Me):
    """Albums, EPs and singles out in the last `release_days` days: by your artists, and from
    YouTube Music's own New releases shelf. Each comes with its songs, in album order."""
    db = sp.db
    st = sp.settings()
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
def release_hide(sp: Me, release_id: str, body: HideIn):
    """Hide a release from New releases; its songs also stop counting as new in queues."""
    r = sp.db.q("SELECT released FROM releases WHERE id=?", (release_id,))
    if not r:
        raise HTTPException(404, "No such release")
    sp.db.x("UPDATE releases SET hidden=? WHERE id=?", (1 if body.hidden else 0, release_id))
    sp.db.x("UPDATE tracks SET released=? WHERE release_id=?", (None if body.hidden else r[0]["released"], release_id))
    return {"ok": True}


def _loudness(sp: Space, vid: str) -> float | None:
    """dB above YouTube's target, from this account's copy, the server's shared copy, or YouTube."""
    row = sp.db.q("SELECT loudness, upload FROM tracks WHERE video_id=?", (vid,))
    if row and row[0]["loudness"] is not None:
        return row[0]["loudness"]
    if row and row[0]["upload"]:
        return None  # private uploads can't be looked up anonymously
    value = (accounts.facts([vid]).get(vid) or {}).get("loudness")
    if value is None:
        value = fetch_loudness(vid)
        if value is not None:
            accounts.put_fact(vid, loudness=value)
    if value is not None:
        sp.db.x("UPDATE tracks SET loudness=? WHERE video_id=?", (value, vid))
    return value


@app.get("/api/loudness/{vid}")
async def loudness(sp: Me, vid: str):
    """How far above YouTube's loudness target a song is, so the player can turn it down."""
    if config.DEMO:
        return {"db": None}
    return {"db": await run_in_threadpool(_loudness, sp, vid)}


LYRICS_KEEP = 30 * 86400  # lyrics rarely change
NO_LYRICS_KEEP = 3 * 86400  # but songs without any may get them


def _lyrics(sp: Space, vid: str) -> dict:
    row = sp.db.q("SELECT data, fetched FROM lyrics WHERE video_id=?", (vid,))
    if row:
        data = json.loads(row[0]["data"])
        if time.time() - row[0]["fetched"] < (NO_LYRICS_KEEP if data["kind"] == "none" else LYRICS_KEEP):
            return data
    yt = sp.client()
    if yt is None:
        return {"kind": "none", "reason": "Connect your YouTube Music account in Settings to see lyrics."}
    try:
        data = ytm.fetch_lyrics(yt, vid)
    except Exception as e:
        log.info("lyrics for %s: %s", vid, e)
        if row:  # an old copy beats none
            return json.loads(row[0]["data"])
        raise HTTPException(502, "Couldn't get the lyrics from YouTube Music just now.")
    sp.db.x("INSERT OR REPLACE INTO lyrics(video_id, data, fetched) VALUES(?,?,?)", (vid, json.dumps(data), time.time()))
    return data


@app.get("/api/lyrics/{vid}")
async def lyrics(sp: Me, vid: str):
    """The song's lyrics, timed when YouTube Music has them that way (for the Lyrics tab)."""
    if not re.fullmatch(r"[\w-]{6,20}", vid):
        raise HTTPException(400, "That isn't a song id.")
    return await run_in_threadpool(_lyrics, sp, vid)


@app.put("/api/artist/{artist_id}/block")
def block(sp: Me, artist_id: str, body: dict):
    sp.db.x(
        "INSERT INTO artists(id,blocked) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET blocked=excluded.blocked",
        (artist_id, 1 if body.get("blocked") else 0),
    )
    return {"ok": True}


@app.get("/api/stats")
def stats(sp: Me):
    db = sp.db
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


@app.get("/api/insights")
def insights_get(sp: Me, days: float = 30):
    """The Stats page."""
    return insights.stats(sp.db, max(0.0, min(days, 3650)))


class SuggestIn(BaseModel):
    profile: dict


@app.post("/api/suggestions")
def suggestions(sp: Me, body: SuggestIn):
    """Tuning changes your last month of listening points to, for the tuning you're using."""
    return {"suggestions": insights.suggestions(sp.db, body.profile)}


@app.post("/api/suggestions/{sid}/dismiss")
def suggestion_dismiss(sp: Me, sid: str):
    insights.dismiss(sp.db, sid[:60])
    return {"ok": True}


@app.get("/api/artist/{artist_id}")
async def artist_page(sp: Me, artist_id: str):
    """An artist's songs (most popular first, so the deep cuts are at the bottom), their new
    releases and related artists. Their catalogue is fetched from YouTube Music the first time."""
    db = sp.db
    row = db.q("SELECT * FROM artists WHERE id=?", (artist_id,))
    yt = sp.client()
    if yt is not None and not artist_id.startswith(ytm.NAME_PREFIX) and not (row and row[0]["fetched"]):
        depth = int(sp.settings()["catalog_depth"])
        try:
            await run_in_threadpool(sp.syncer._fetch_artist, yt, artist_id, depth, None, bool(row and row[0]["in_library"]))
        except Exception as e:
            log.info("artist page %s: couldn't fetch from YouTube Music: %s", artist_id, e)
        row = db.q("SELECT * FROM artists WHERE id=?", (artist_id,))
    tracks = db.q(
        f"""SELECT t.*, COUNT(p.id) plays, SUM(p.skipped) skips, MAX(p.ts) last_played
            FROM tracks t LEFT JOIN plays p ON p.video_id=t.video_id
            WHERE t.artist_id=? AND t.rating>=0 {"AND COALESCE(t.ai,0)=0" if sp.settings()["hide_ai"] else ""}
            GROUP BY t.video_id
            ORDER BY t.artist_rank IS NULL, t.artist_rank, t.in_library DESC, t.title""",
        (artist_id,),
    )
    if not row and not tracks:
        raise HTTPException(404, "Unknown artist")
    a = dict(row[0]) if row else {"id": artist_id, "name": tracks[0]["artist"], "in_library": 0, "thumb": None,
                                    "related": "[]", "blocked": 0}
    rel_ids = json.loads(a.get("related") or "[]")
    names = {r["id"]: dict(r) for r in db.q(
        f"SELECT id, name, thumb, in_library, blocked FROM artists WHERE id IN ({','.join('?' * len(rel_ids))})", rel_ids
    )} if rel_ids else {}
    since = time.time() - float(sp.settings()["release_days"]) * 86400
    releases = db.q("SELECT id, title, kind, year, thumb, released FROM releases WHERE artist_id=? AND hidden=0 AND released>=? ORDER BY released DESC",
                    (artist_id, since))
    out_tracks = []
    for t in tracks:
        d = track_dict(t)
        for k in ("plays", "skips", "last_played"):
            d[k] = t[k] or 0
        out_tracks.append(d)
    return {
        "id": artist_id, "name": a.get("name") or "Unknown artist", "thumb": a.get("thumb"),
        "in_library": bool(a.get("in_library")), "blocked": bool(a.get("blocked")),
        "on_ytm": not artist_id.startswith(ytm.NAME_PREFIX),
        "tracks": out_tracks,
        "played": sum(1 for t in out_tracks if t["plays"]),
        "related": [names[i] for i in rel_ids if i in names and names[i]["name"] and not names[i]["blocked"]][:12],
        "releases": [dict(r) for r in releases],
    }


@app.get("/api/blend/people")
def blend_people(sp: Me):
    """Everyone on this server who has switched on Blend (you can mix their library into yours)."""
    out = []
    for u in accounts.all():
        if u["id"] == sp.uid or u["disabled"]:
            continue
        try:
            if spaces.get(u).settings()["blend_ok"]:
                out.append({"id": u["id"], "username": u["username"]})
        except Exception:
            log.warning("blend: couldn't read %s's settings", u["username"], exc_info=True)
    return {"people": out, "me_ok": bool(sp.settings()["blend_ok"])}


# ---------------------------------------------------------------------------
# audio
# ---------------------------------------------------------------------------

@app.get("/api/stream/{vid}")
async def stream(sp: Me, vid: str, request: Request):
    if config.DEMO:
        from .demo import tone_wav

        data = tone_wav(vid)
        m = re.fullmatch(r"bytes=(\d+)-(\d*)", request.headers.get("range", ""))
        if not m:
            return Response(data, media_type="audio/wav", headers={"accept-ranges": "bytes"})
        start = int(m.group(1))  # answer ranges too, so the demo can seek like the real thing
        end = min(int(m.group(2) or len(data) - 1), len(data) - 1)
        if start > end:
            return Response(status_code=416, headers={"content-range": f"bytes */{len(data)}"})
        return Response(data[start:end + 1], status_code=206, media_type="audio/wav",
                        headers={"accept-ranges": "bytes", "content-range": f"bytes {start}-{end}/{len(data)}"})

    private = _is_upload(sp, vid)
    for attempt in (1, 2):
        try:
            r = await run_in_threadpool(sp.resolver.resolve, vid, private)
        except Exception as e:
            if private:
                log.warning(
                    "upload %s failed: %s — uploads play with your account's cookies: re-paste your headers "
                    "in Settings, or add a cookies.txt there", vid, e,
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
            sp.resolver.invalidate(vid)
            continue
        out = {k: upstream.headers[k] for k in ("content-length", "content-range", "accept-ranges") if k in upstream.headers}
        out.setdefault("accept-ranges", "bytes")
        out["cache-control"] = "no-store"
        return StreamingResponse(
            upstream.aiter_raw(), status_code=upstream.status_code, media_type=r.mime, headers=out,
            background=BackgroundTask(upstream.aclose),
        )
    raise HTTPException(502, "Upstream refused the stream")


def _is_upload(sp: Space, vid: str) -> bool:
    return bool(sp.db.q("SELECT 1 FROM tracks WHERE video_id=? AND upload=1", (vid,)))


@app.post("/api/prefetch/{vid}")
def prefetch(sp: Me, vid: str):
    """Resolve the next track while this one plays, so skipping doesn't mean ~7s of silence."""
    if not config.DEMO:
        def warm():
            try:
                sp.resolver.resolve(vid, _is_upload(sp, vid))
                _loudness(sp, vid)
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
