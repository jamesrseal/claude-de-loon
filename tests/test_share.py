import base64
import json
import zlib

import pytest

from app import share
from app.engine import PRESETS


def test_round_trip_keeps_the_tuning_only():
    p = {**PRESETS[3], "boost_artists": {"UCx": 1}, "preset": True, "custom": True}
    code = share.encode(p)
    assert code.startswith("LOON1.") and len(code) < 600
    got = share.decode(code)
    assert got["name"] == p["name"] and got["mix"] == p["mix"] and got["weights"] == p["weights"]
    assert got["temperature"] == p["temperature"] and got["fresh_only"] is False
    assert "boost_artists" not in got and "preset" not in got


def test_finds_the_code_in_a_link_or_message():
    code = share.encode(PRESETS[1])
    assert share.decode(f"http://tower:8077/#station={code}")["name"] == "Never Played"
    assert share.decode(f"Try my tuning! {code} it's great")["never_played_only"] is True
    assert share.decode(json.dumps(PRESETS[1]))["name"] == "Never Played"  # the JSON itself


def test_untrusted_values_are_clamped():
    evil = {
        "name": "x" * 500 + "\n<script>", "description": 7,
        "mix": {"library": 1e9, "known_artists": -5, "new_artists": "lots"},
        "weights": {"depth": -99, "rarity": float("nan"), "liked": "2"},
        "temperature": 50, "artist_spacing": 2.7, "cooldown_hours": None,
        "min_duration": 900, "max_duration": 60, "never_played_only": "yes", "sql": "DROP TABLE",
    }
    got = share.portable(evil)
    assert len(got["name"]) == 40 and got["description"] == "7"
    assert got["mix"] == {"library": 100, "known_artists": 0, "new_artists": 10}
    assert got["weights"]["depth"] == -2 and got["weights"]["rarity"] == 1.6 and got["weights"]["liked"] == 2
    assert got["temperature"] == 1 and got["artist_spacing"] == 3 and got["cooldown_hours"] == 72
    assert got["max_duration"] >= got["min_duration"] and got["never_played_only"] is True
    assert "sql" not in got
    assert share.portable({"mix": {"library": 0, "known_artists": 0, "new_artists": 0}})["mix"]["library"] > 0


@pytest.mark.parametrize("text", ["", "hello", "LOON1.notbase64!!!!", "LOON1.aGVsbG8gd29ybGQ", "[1,2]", "{oops"])
def test_junk_is_refused_politely(text):
    with pytest.raises(share.ShareError):
        share.decode(text)


def test_compression_bomb_is_refused():
    bomb = base64.urlsafe_b64encode(zlib.compress(b"{" + b" " * 2_000_000 + b"}", 9)).rstrip(b"=").decode()
    assert len(bomb) < 4000
    with pytest.raises(share.ShareError, match="too big"):
        share.decode("LOON1." + bomb)
