"""Accounts: roles, signing in, and everyone's data staying their own."""

import asyncio
import os
import tempfile
import time

os.environ.setdefault("DEEPCUT_DEMO", "1")
os.environ.setdefault("DEEPCUT_CONFIG", tempfile.mkdtemp())

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import accounts as acc  # noqa: E402
from app import main  # noqa: E402
from app.ailabels import AILabels  # noqa: E402
from app.db import DB  # noqa: E402

OWNER = {"username": "owner", "password": "correct horse", "password2": "correct horse", "remember": "1"}
root = TestClient(main.app)
root.post("/setup" if main.accounts.count() == 0 else "/login", data=OWNER)


def signed_in(username, password):
    cl = TestClient(main.app)
    r = cl.post("/login", data={"username": username, "password": password, "remember": "1"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return cl


def add(username, role, password="password123"):
    r = root.post("/api/users", json={"username": username, "password": password, "role": role})
    assert r.status_code == 200, r.text
    return r.json()


# -- the accounts store on its own --------------------------------------------------

def test_accounts_store(tmp_path):
    a = acc.Accounts(tmp_path / "s.db")
    assert acc.check_password("hunter22!", acc.hash_password("hunter22!", n=2**10))
    assert not acc.check_password("nope", acc.hash_password("hunter22!", n=2**10))
    owner = a.create("Owner", "long enough", "root")
    assert owner["data_dir"] == ""  # the first account keeps the config folder's existing data
    bob = a.create("bob", "long enough", "user")
    assert bob["data_dir"] == f"users/{bob['id']}"
    for bad in [("BOB", "long enough", "user"), ("x y", "long enough", "user"), ("carol", "short", "user"), ("dave", "long enough", "root")]:
        with pytest.raises(acc.AccountError):
            a.create(*bad)
    assert a.authenticate("OWNER", "long enough")["id"] == owner["id"]  # usernames ignore case
    with pytest.raises(acc.AccountError, match="Wrong"):
        a.authenticate("owner", "wrong password")
    with pytest.raises(acc.AccountError, match="Wrong"):
        a.authenticate("nobody", "whatever")
    with pytest.raises(acc.AccountError):
        a.update(owner["id"], disabled=True)  # root can't be disabled
    with pytest.raises(acc.AccountError):
        a.update(bob["id"], role="root")
    with pytest.raises(acc.AccountError):
        a.delete(owner["id"])


def test_guessing_passwords_locks_the_username(tmp_path):
    a = acc.Accounts(tmp_path / "s.db")
    a.create("bob", "long enough", "user")
    for _ in range(acc.MAX_FAILS):
        with pytest.raises(acc.AccountError, match="Wrong"):
            a.authenticate("bob", "guess", "10.0.0.9")
    with pytest.raises(acc.AccountError, match="Too many"):
        a.authenticate("bob", "long enough", "10.0.0.5")  # even the right password, for a while


def test_sessions(tmp_path):
    a = acc.Accounts(tmp_path / "s.db")
    bob = a.create("bob", "long enough", "user")
    t1, life = a.new_session(bob["id"], remember=True)
    t2, short = a.new_session(bob["id"], remember=False)
    assert life == acc.REMEMBER and short == acc.SHORT
    assert a.session_user(t1)["username"] == "bob" and a.session_user("forged") is None
    assert a.q("SELECT token FROM sessions")[0]["token"] not in (t1, t2)  # only hashes are stored
    a.end_sessions(bob["id"], keep=t1)
    assert a.session_user(t1) and a.session_user(t2) is None
    a.update(bob["id"], disabled=True)
    assert a.session_user(t1) is None
    a.update(bob["id"], disabled=False)
    t3, _ = a.new_session(bob["id"], remember=True)
    a.x("UPDATE sessions SET expires=?", (time.time() - 1,))
    assert a.session_user(t3) is None


def test_ai_labels_are_shared_between_accounts(tmp_path):
    shared = acc.Accounts(tmp_path / "s.db")
    asked = []

    async def fetch(vid):
        asked.append(vid)
        return vid == "aiSong"

    dbs = [DB(tmp_path / f"{i}.db") for i in (1, 2)]
    for d in dbs:
        for v in ("aiSong", "okSong"):
            d.upsert_track({"video_id": v, "title": v})
    assert asyncio.run(AILabels(dbs[0], fetch, shared).check(["aiSong", "okSong"])) == {"aiSong"}
    assert asyncio.run(AILabels(dbs[1], fetch, shared).check(["aiSong", "okSong"])) == {"aiSong"}
    assert sorted(asked) == ["aiSong", "okSong"]  # the second account didn't have to ask YouTube
    assert dbs[1].track("aiSong")["ai"] == 1


# -- through the app ----------------------------------------------------------------

def test_signed_out_people_see_the_sign_in_page():
    anon = TestClient(main.app)
    assert "Sign in" in anon.get("/").text
    assert anon.get("/api/status").status_code == 401
    assert anon.get("/static/app.js").status_code == 200 and "Sign in" in anon.get("/static/app.js").text
    assert anon.get("/static/icon-192.png").headers["content-type"] == "image/png"  # Unraid's icon
    r = anon.post("/login", data={"username": "owner", "password": "nope"})
    assert r.status_code == 401 and "Wrong username or password" in r.text
    # the server is set up already: nobody can make another root account
    r = anon.post("/setup", data={"username": "mallory", "password": "password123", "password2": "password123"}, follow_redirects=False)
    assert r.status_code == 303 and main.accounts.by_name("mallory") is None


def test_everyone_has_their_own_data():
    alice = add("alice", "user")
    a = signed_in("alice", "password123")
    assert a.get("/api/me").json() == {"id": alice["id"], "username": "alice", "role": "user", "can_change_password": True}
    assert a.post("/api/sync", json={"full": True}).json()["started"]
    sp = main.spaces.get(alice["id"])
    for _ in range(600):
        if not sp.syncer.status["running"]:
            break
        time.sleep(0.05)
    assert (main.config.CONFIG_DIR / "users" / str(alice["id"]) / "deepcut.db").exists()

    root.put("/api/profiles/Owner's", json={"temperature": 0.9})
    a.put("/api/profiles/Alice's", json={"temperature": 0.1})
    names = lambda cl: {p["name"] for p in cl.get("/api/profiles").json()["profiles"]}  # noqa: E731
    assert "Owner's" in names(root) and "Owner's" not in names(a)
    assert "Alice's" in names(a) and "Alice's" not in names(root)

    vid = a.post("/api/queue", json={"profile": {}, "n": 1}).json()["queue"][0]["video_id"]
    before = root.get("/api/stats").json()["plays_30d"]
    a.post("/api/event", json={"video_id": vid, "listened": 200, "duration": 210, "skipped": False})
    assert root.get("/api/stats").json()["plays_30d"] == before and a.get("/api/stats").json()["plays_30d"] == 1
    a.put("/api/session", json={"current": {"video_id": vid}, "queue": []})
    assert root.get("/api/session").json().get("current", {}).get("video_id") != vid

    # each account's stream key opens only its own audio
    ka, kr = a.get("/api/status").json()["stream_key"], root.get("/api/status").json()["stream_key"]
    assert ka != kr and ka.startswith(f"{alice['id']}.")


def test_users_cant_manage_accounts_and_guests_cant_change_passwords():
    add("gus", "guest")
    g = signed_in("gus", "password123")
    assert g.get("/api/me").json()["can_change_password"] is False
    assert g.post("/api/me/password", json={"current": "password123", "new": "whatever123"}).status_code == 403
    assert g.get("/api/users").status_code == 403
    assert g.post("/api/users", json={"username": "x", "password": "password123"}).status_code == 403


def test_changing_your_password_signs_you_out_elsewhere():
    add("pat", "user")
    here, there = signed_in("pat", "password123"), signed_in("pat", "password123")
    key = here.get("/api/status").json()["stream_key"]
    assert here.post("/api/me/password", json={"current": "wrong one", "new": "newpassword1"}).status_code == 400
    assert here.post("/api/me/password", json={"current": "password123", "new": "short"}).status_code == 400
    r = here.post("/api/me/password", json={"current": "password123", "new": "newpassword1"})
    assert r.status_code == 200 and r.json()["stream_key"] != key
    assert here.get("/api/me").status_code == 200 and there.get("/api/me").status_code == 401
    signed_in("pat", "newpassword1")


def test_admins_manage_everyone_but_root():
    ada = add("ada", "admin")
    ad = signed_in("ada", "password123")
    bo = add("bo", "user")
    b = signed_in("bo", "password123")
    rows = {u["username"]: u for u in ad.get("/api/users").json()["users"]}
    assert {"owner", "ada", "bo"} <= set(rows) and "pw" not in rows["bo"] and "data_dir" not in rows["bo"]
    owner_id = rows["owner"]["id"]

    assert ad.put(f"/api/users/{owner_id}", json={"password": "takeover123"}).status_code == 403
    assert ad.delete(f"/api/users/{owner_id}").status_code == 403
    assert ad.put(f"/api/users/{ada['id']}", json={"role": "user"}).status_code == 400  # not yourself
    assert ad.put(f"/api/users/{ada['id']}", json={"disabled": True}).status_code == 400
    assert ad.post("/api/users", json={"username": "boss", "password": "password123", "role": "root"}).status_code == 400

    # disabling signs them out at once, and they can't sign back in
    assert ad.put(f"/api/users/{bo['id']}", json={"disabled": True}).json()["disabled"] is True
    assert b.get("/api/me").status_code == 401
    r = TestClient(main.app).post("/login", data={"username": "bo", "password": "password123"})
    assert "disabled" in r.text
    ad.put(f"/api/users/{bo['id']}", json={"disabled": False})

    # a reset password signs them out everywhere, and the new one works
    b = signed_in("bo", "password123")
    ad.put(f"/api/users/{bo['id']}", json={"password": "freshstart1"})
    assert b.get("/api/me").status_code == 401
    signed_in("bo", "freshstart1")

    # only root can delete an admin
    assert ad.delete(f"/api/users/{ada['id']}").status_code == 400  # (yourself)
    other = add("ed", "admin")
    assert ad.delete(f"/api/users/{other['id']}").status_code == 403
    assert root.delete(f"/api/users/{other['id']}").json()["ok"]


def test_deleting_an_account_deletes_its_data():
    cy = add("cy", "user")
    cl = signed_in("cy", "password123")
    cl.put("/api/profiles/Mine", json={})
    folder = main.config.CONFIG_DIR / "users" / str(cy["id"])
    assert (folder / "deepcut.db").exists()
    assert root.delete(f"/api/users/{cy['id']}").json()["ok"]
    assert not folder.exists() and main.config.CONFIG_DIR.exists()
    assert cl.get("/api/me").status_code == 401
    assert (main.config.CONFIG_DIR / "server.db").exists()


def test_first_run_setup_needs_the_code_from_the_log(tmp_path, monkeypatch):
    fresh = acc.Accounts(tmp_path / "server.db")
    monkeypatch.setattr(main, "accounts", fresh)
    monkeypatch.setattr(main, "SETUP_CODE", "AB12-CD34-EF56")
    monkeypatch.setattr(main.config, "PASSWORD", "")
    cl = TestClient(main.app)
    page = cl.get("/").text
    assert "Create root account" in page and "setup code" in page
    form = {"username": "me", "password": "password123", "password2": "password123"}
    r = cl.post("/setup", data={**form, "code": "WRONG"})
    assert r.status_code == 400 and "setup code isn&#x27;t right" in r.text and fresh.count() == 0
    r = cl.post("/setup", data={**form, "password2": "different1", "code": "ab12-cd34-ef56"})
    assert r.status_code == 400 and "don&#x27;t match" in r.text
    r = cl.post("/setup", data={**form, "code": "ab12-cd34-ef56"}, follow_redirects=False)
    assert r.status_code == 303 and fresh.by_name("me")["role"] == "root"


def test_old_password_works_as_the_setup_code(tmp_path, monkeypatch):
    fresh = acc.Accounts(tmp_path / "server.db")
    monkeypatch.setattr(main, "accounts", fresh)
    monkeypatch.setattr(main, "SETUP_CODE", "AB12-CD34-EF56")
    monkeypatch.setattr(main.config, "PASSWORD", "OldSharedPassword")
    r = TestClient(main.app).post(
        "/setup", data={"username": "me", "password": "password123", "password2": "password123", "code": "OldSharedPassword"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and fresh.count() == 1


def test_stream_keys_stay_out_of_the_log():
    import logging

    rec = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("192.168.1.9:5000", "GET", "/api/stream/abc?k=1.9386f688473cc0389ad3c39de0361087&x=1", "1.1", 206), None,
    )
    assert main._HideStreamKeys().filter(rec)
    line = rec.getMessage()
    assert "9386f688" not in line
    assert "/api/stream/abc?k=***&x=1" in line and line.endswith("206")
