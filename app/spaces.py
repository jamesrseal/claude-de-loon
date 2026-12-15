"""Everyone's own corner of the server: their YouTube Music connection and their data.

Each account gets a Space: its own database (library, plays, thumbs, tunings, settings, new
releases, the queue it's playing), its own browser.json headers and its own syncer, engine and
audio resolver. The first account's space is the config folder itself, so a one-person install
from before accounts existed carries on as its owner's. Everyone else's lives in users/<id>/.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from pathlib import Path

from . import ailabels, config
from .db import DB
from .engine import Engine
from .stream import Resolver
from .ytm import Syncer, make_client

log = logging.getLogger("deepcut")


class Space:
    def __init__(self, user: dict, fetch_ai_label, shared):
        self.uid = user["id"]
        self.dir: Path = config.CONFIG_DIR / user["data_dir"] if user["data_dir"] else config.CONFIG_DIR
        self.dir.mkdir(parents=True, exist_ok=True)
        self.auth_file = self.dir / "browser.json"  # ytmusicapi headers, pasted in Settings
        self.cookies_file = self.dir / "cookies.txt"  # optional, Netscape format, for yt-dlp
        self.db = DB(self.dir / "deepcut.db")
        self.engine = Engine(self.db)
        self._yt = None
        self._lock = threading.Lock()
        self.syncer = Syncer(self.db, self.client)
        self.resolver = Resolver(self.cookies_file, self.auth_file, self._cookies_result)
        self.ai_labels = ailabels.AILabels(self.db, lambda vid: fetch_ai_label(self, vid), shared)

    def _cookies_result(self, verdict):
        """Remember whether YouTube still takes this person's cookies.txt (shown in Settings)."""
        problem = self.db.get("cookies_problem")
        if verdict is None and problem:
            self.db.put("cookies_problem", None)
            log.info("account %s: cookies.txt works again", self.uid)
        elif verdict and (not problem or problem.get("reason") != verdict):
            self.db.put("cookies_problem", {"reason": verdict, "at": time.time()})
            log.warning("account %s: cookies.txt %s", self.uid,
                        "is no longer accepted by YouTube" if verdict == "rejected" else "didn't get past YouTube's bot check")

    def client(self):
        """This person's YouTube Music client (None until they connect their account)."""
        with self._lock:
            if self._yt is None:
                self._yt = make_client(self.auth_file, config.DEMO)
            return self._yt

    def reset_client(self):
        with self._lock:
            self._yt = None

    @property
    def connected(self) -> bool:
        return config.DEMO or self.auth_file.exists()

    def settings(self) -> dict:
        return {**config.DEFAULT_SETTINGS, **(self.db.get("settings") or {})}

    def close(self):
        with self.db.lock:
            self.db.conn.close()


class Spaces:
    def __init__(self, accounts, fetch_ai_label):
        self.accounts = accounts
        self.fetch_ai_label = fetch_ai_label  # async (space, vid) -> bool | None
        self._spaces: dict[int, Space] = {}
        self._lock = threading.Lock()

    def get(self, user: dict | int) -> Space:
        if isinstance(user, int):
            user = self.accounts.get(user)
        with self._lock:
            sp = self._spaces.get(user["id"])
            if sp is None:
                sp = self._spaces[user["id"]] = Space(user, self.fetch_ai_label, self.accounts)
            return sp

    def all_open(self) -> list[Space]:
        with self._lock:
            return list(self._spaces.values())

    def remove(self, user: dict):
        """Forget an account's space and delete its data folder (never the config folder itself)."""
        with self._lock:
            sp = self._spaces.pop(user["id"], None)
        if sp:
            sp.close()
        if user["data_dir"]:
            d = (config.CONFIG_DIR / user["data_dir"]).resolve()
            if d != config.CONFIG_DIR.resolve() and config.CONFIG_DIR.resolve() in d.parents:
                shutil.rmtree(d, ignore_errors=True)
