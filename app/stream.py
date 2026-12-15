"""Audio: resolve a videoId to a direct audio URL with yt-dlp, then proxy it to the browser.

Proxying (instead of handing the googlevideo URL to the browser) matters because those URLs
are tied to the IP that requested them, i.e. your server — your phone on LTE couldn't use them.
Range requests are passed straight through so seeking and iOS Safari both work.
"""

import logging
import threading
import time
from dataclasses import dataclass

log = logging.getLogger("deepcut.stream")

TTL = 4 * 3600  # googlevideo URLs live ~6h


@dataclass
class Resolved:
    url: str
    headers: dict
    mime: str
    expires: float
    available_at: float = 0  # some clients' URLs 403 until a few seconds after they're issued


class Resolver:
    def __init__(self, cookies_file=None):
        self.cookies_file = cookies_file
        self.cache: dict[str, Resolved] = {}
        self.lock = threading.Lock()

    def invalidate(self, vid: str):
        with self.lock:
            self.cache.pop(vid, None)

    def resolve(self, vid: str) -> Resolved:
        with self.lock:
            r = self.cache.get(vid)
            if r and r.expires > time.time():
                return r
        from yt_dlp import YoutubeDL

        opts = {
            # m4a/AAC first: it plays everywhere, including iOS Safari's lock screen.
            "format": "bestaudio[ext=m4a]/bestaudio[acodec^=mp4a]/bestaudio/best",
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": True,
            # yt-dlp only enables deno by default; also accept node for installs outside Docker.
            "js_runtimes": {"deno": {}, "node": {}},
        }
        if self.cookies_file and self.cookies_file.exists():
            opts["cookiefile"] = str(self.cookies_file)
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://music.youtube.com/watch?v={vid}", download=False)
        ext = info.get("audio_ext") or info.get("ext") or "m4a"
        mime = {"m4a": "audio/mp4", "mp4": "audio/mp4", "webm": "audio/webm", "opus": "audio/ogg"}.get(ext, "audio/mp4")
        r = Resolved(
            info["url"], dict(info.get("http_headers") or {}), mime, time.time() + TTL, info.get("available_at") or 0
        )
        with self.lock:
            self.cache[vid] = r
        return r
