import asyncio
import time

from app.ailabels import RECHECK, AILabels, is_ai_labelled
from app.db import DB

# Trimmed from real YouTube web `next` responses (Dec 2026).
BADGE = {"contents": {"videoPrimaryInfoRenderer": {"badges": [{"metadataBadgeRenderer": {
    "icon": {"iconType": "INFO"}, "style": "BADGE_STYLE_TYPE_SIMPLE", "label": "AI",
    "accessibilityData": {"label": "AI: Content was made with AI"}}}]}}}
HOW_MADE = {"engagementPanels": [{"items": [{"howThisWasMadeSectionViewModel": {
    "sectionTitle": {"content": "How this was made"}, "bodyHeader": {"content": "Made with AI"}}}]}]}


def test_parser_finds_either_marker_and_nothing_else():
    assert is_ai_labelled(BADGE) and is_ai_labelled(HOW_MADE)
    explicit = {"badges": [{"metadataBadgeRenderer": {"label": "Explicit", "accessibilityData": {"label": "Explicit"}}}]}
    altered = {"howThisWasMadeSectionViewModel": {"bodyHeader": {"content": "Altered or synthetic content"}}}
    assert not is_ai_labelled(explicit) and not is_ai_labelled(altered) and not is_ai_labelled({})
    assert not is_ai_labelled({"description": "Made with AIRWAVES"})  # word match only, in the right place


def test_checks_are_cached_rechecked_and_failures_retried(tmp_path):
    db = DB(tmp_path / "t.db")
    for v in ("ai1", "ok1", "flaky"):
        db.upsert_track({"video_id": v, "title": v})
    asked = []

    async def fetch(v):
        asked.append(v)
        return {"ai1": True, "ok1": False}.get(v)  # "flaky" -> None: couldn't tell

    labels = AILabels(db, fetch)
    assert asyncio.run(labels.check(["ai1", "ok1", "flaky", "ai1"])) == {"ai1"}
    assert sorted(asked) == ["ai1", "flaky", "ok1"]  # each asked once
    asked.clear()
    asyncio.run(labels.check(["ai1", "ok1", "flaky"]))
    assert asked == ["flaky"]  # answers are remembered; unknowns are retried
    db.x("UPDATE tracks SET ai_checked=? WHERE video_id='ok1'", (time.time() - RECHECK - 1,))
    asked.clear()
    asyncio.run(labels.check(["ok1"]))
    assert asked == ["ok1"]  # unlabelled songs are re-asked after a month
