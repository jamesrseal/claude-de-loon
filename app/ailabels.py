"""YouTube's "AI" label for songs made primarily with generative AI.

Announced in Oct 2026 (https://blog.youtube/news-and-events/youtube-music-ai-labels/). YouTube
Music's own API responses don't carry the label yet, but the main YouTube watch page does, as
both an "AI" badge under the title and a "How this was made: Made with AI" section. So we ask
YouTube's web "next" endpoint about each song, lazily, right before it would be queued, and
remember the answer.
"""

import asyncio
import logging
import re
import time

log = logging.getLogger("deepcut.ai")

RECHECK = 30 * 86400  # labels can be added after release, so re-ask about unlabelled songs monthly
CONCURRENCY = 6
_AI_WORD = re.compile(r"\bAI\b")


def is_ai_labelled(data) -> bool:
    """True if a YouTube web `next` response carries the AI label (requested with hl=en)."""
    stack = [data]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            badge = o.get("metadataBadgeRenderer")
            if isinstance(badge, dict):
                aria = ((badge.get("accessibilityData") or {}).get("label")) or ""
                if badge.get("label") == "AI" or aria.startswith("AI:"):
                    return True
            made = o.get("howThisWasMadeSectionViewModel")
            if isinstance(made, dict) and _AI_WORD.search(((made.get("bodyHeader") or {}).get("content")) or ""):
                return True
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
    return False


async def fetch_label(http, vid: str) -> bool | None:
    """Ask YouTube whether a song is AI-labelled. None if we couldn't tell (try again later)."""
    body = {
        "context": {"client": {"clientName": "WEB", "clientVersion": time.strftime("2.%Y%m%d.00.00", time.gmtime()), "hl": "en", "gl": "US"}},
        "videoId": vid,
    }
    try:
        r = await http.post("https://www.youtube.com/youtubei/v1/next?prettyPrint=false", json=body, timeout=15)
        r.raise_for_status()
        return is_ai_labelled(r.json())
    except Exception as e:
        log.info("AI label check failed for %s: %s", vid, e)
        return None


class AILabels:
    def __init__(self, db, fetch, shared=None):
        self.db = db
        self.fetch = fetch  # async (vid) -> bool | None
        self.shared = shared  # optional: answers other accounts on this server already got

    def needs_check(self, vids: list[str], now: float | None = None) -> list[str]:
        if not vids:
            return []
        since = (now or time.time()) - RECHECK
        marks = ",".join("?" * len(vids))
        fresh = {
            r["video_id"]
            for r in self.db.q(f"SELECT video_id FROM tracks WHERE video_id IN ({marks}) AND ai IS NOT NULL AND ai_checked>?", (*vids, since))
        }
        return [v for v in vids if v not in fresh]

    async def check(self, vids: list[str]) -> set[str]:
        """Check the songs not checked recently; return the ones that are AI-labelled."""
        todo = self.needs_check(list(dict.fromkeys(vids)))
        if not todo:
            return set()
        flagged = set()
        if self.shared is not None:  # someone else on this server may have asked already
            since = time.time() - RECHECK
            for v, f in self.shared.facts(todo).items():
                if f["ai"] is not None and (f["ai_checked"] or 0) > since:
                    self.db.x("UPDATE tracks SET ai=?, ai_checked=? WHERE video_id=?", (f["ai"], f["ai_checked"], v))
                    if f["ai"]:
                        flagged.add(v)
                    todo.remove(v)
        sem = asyncio.Semaphore(CONCURRENCY)

        async def one(v):
            async with sem:
                return v, await self.fetch(v)

        now = time.time()
        for v, ai in await asyncio.gather(*(one(v) for v in todo)):
            if ai is None:
                continue  # unknown: let it play, ask again next time
            self.db.x("UPDATE tracks SET ai=?, ai_checked=? WHERE video_id=?", (1 if ai else 0, now, v))
            if self.shared is not None:
                self.shared.put_fact(v, ai=1 if ai else 0, ai_checked=now)
            if ai:
                flagged.add(v)
        if flagged:
            log.info("hid %d AI-labelled song(s)", len(flagged))
        return flagged
