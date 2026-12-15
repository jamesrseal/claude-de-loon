"""cookies.txt uploaded in Settings: checked, trimmed to YouTube and Google, and stored privately.

The file is someone's sign-in, so it's handled with care:
- only YouTube and Google cookies are kept (an "export all cookies" file holds every site's sign-in);
- it's written readable by the server only, and never sent back to a browser;
- the upload is refused over an unencrypted connection unless it comes straight from the home
  network (see `upload_allowed`).
"""

import ipaddress
import os
import time
from pathlib import Path

MAX_BYTES = 512 * 1024
KEEP = ("youtube.com", "google.com")
# Any one of these means the file carries a signed-in session.
SIGN_IN = {"SID", "SAPISID", "__Secure-1PSID", "__Secure-3PSID", "__Secure-1PAPISID", "__Secure-3PAPISID", "LOGIN_INFO"}
HEADER = "# Netscape HTTP Cookie File\n# Added in Claude de Loon's Settings. Only YouTube and Google cookies were kept.\n"


class CookieError(ValueError):
    pass


def _kept(domain: str) -> bool:
    d = domain.lower().lstrip(".")
    return any(d == k or d.endswith("." + k) for k in KEEP)


def clean(text: str, now: float | None = None) -> tuple[str, int]:
    """Check a Netscape cookies.txt and return (file to save, cookies kept). Raises CookieError."""
    if len(text.encode("utf-8", "replace")) > MAX_BYTES:
        raise CookieError("That file is too big to be a cookies.txt.")
    s = text.lstrip("﻿").strip()
    if s.startswith(("[", "{")):
        raise CookieError("That's the JSON format. Export it again and choose Netscape.")
    now = time.time() if now is None else now
    kept, signed_in, live = [], False, False
    for line in s.splitlines():
        line = line.rstrip("\r")
        if line.startswith("#HttpOnly_"):  # a cookie line, despite the #
            body = line[len("#HttpOnly_"):]
        elif not line.strip() or line.startswith("#"):
            continue
        else:
            body = line
        f = body.split("\t")
        if len(f) != 7:
            raise CookieError("That isn't a Netscape-format cookies.txt. Export it again and choose Netscape.")
        domain, _, _, _, expires, name, _ = f
        if not _kept(domain):
            continue
        kept.append(line)
        if name in SIGN_IN and domain.lower().lstrip(".").endswith("youtube.com"):
            signed_in = True
            try:
                exp = int(float(expires))
            except ValueError:
                exp = 0
            live = live or exp == 0 or exp > now  # 0 = lasts the browser session
    if not kept:
        raise CookieError("There are no YouTube cookies in that file. Export it while you're on music.youtube.com.")
    if not signed_in:
        raise CookieError("Those cookies aren't signed in. Sign in at music.youtube.com, then export again.")
    if not live:
        raise CookieError("Those cookies have expired. Export a fresh copy.")
    return HEADER + "\n".join(kept) + "\n", len(kept)


def save(path: Path, content: str):
    """Write it readable by the server only, replacing any older file in one step."""
    tmp = path.with_name(".cookies.txt.new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def info(path: Path, added: float | None = None, problem: dict | None = None) -> dict:
    """What Settings shows: never the cookies themselves. `added` is when it was added in Settings
    (unknown for a file copied in by hand); `refreshed` is when it last changed, which includes
    yt-dlp saving YouTube's renewed cookies back into it as songs play."""
    try:
        st = path.stat()
    except OSError:
        return {"present": False}
    try:
        n = sum(1 for l in path.read_text(encoding="utf-8", errors="replace").splitlines()
                if l.strip() and (not l.startswith("#") or l.startswith("#HttpOnly_")))
    except OSError:
        n = None
    return {"present": True, "added": added, "refreshed": st.st_mtime, "count": n, "problem": problem}


def _private(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "testclient"  # FastAPI's test client
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local


def upload_allowed(scheme: str, client_host: str, headers) -> bool:
    """Sign-in files only travel encrypted: over HTTPS (directly, or through a reverse proxy that
    says so), or straight from a device on the home network to the server. A proxied request
    that arrived over plain HTTP is refused, since it may have crossed the internet unencrypted."""
    proxied = any(h in headers for h in ("x-forwarded-for", "x-real-ip", "forwarded", "x-forwarded-proto"))
    if proxied:
        return headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
    return scheme == "https" or _private(client_host)
