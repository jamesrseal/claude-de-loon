"""Share a tuning (profile) with someone running their own Claude de Loon.

A share code is ``LOON1.`` + base64url(zlib(JSON)). It carries only the tuning, never anything
about your library or listening, so it is safe to post anywhere. Codes from anyone are untrusted:
`portable` keeps only known keys, coerces their types and clamps them to the Tune tab's ranges.
"""

from __future__ import annotations

import base64
import json
import re
import zlib

from .engine import DEFAULT_PROFILE, FEATURES, POOLS

PREFIX = "LOON1."
_CODE = re.compile(r"LOON1\.([A-Za-z0-9_-]{8,4000})")
MAX_JSON = 20_000  # bytes, after decompressing: a tuning is well under 1 KB

# key: (min, max, integer?) — the same ranges as the sliders on the Tune tab
RANGES = {
    "temperature": (0, 1, False),
    "artist_spacing": (0, 10, True),
    "cooldown_hours": (0, 336, False),
    "staleness_days": (5, 365, False),
    "fatigue_days": (1, 60, False),
    "min_duration": (0, 3600, True),
    "max_duration": (0, 7200, True),
}
WEIGHT_RANGE = {k: (-2, 3) if k == "depth" else (0, 3) for k in FEATURES}
FLAGS = ("never_played_only", "fresh_only")


class ShareError(ValueError):
    pass


def _num(v, lo, hi, default, integer=False):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x:  # NaN
        return default
    x = min(hi, max(lo, x))
    return int(round(x)) if integer else round(x, 3)


def _text(v, n, default=""):
    s = " ".join(str(v).split()) if isinstance(v, (str, int, float)) else default
    return s[:n]


def portable(p: dict) -> dict:
    """Just the shareable tuning, with every value checked. Missing values take the defaults."""
    if not isinstance(p, dict):
        raise ShareError("That isn't a tuning.")
    d = DEFAULT_PROFILE
    mix, weights = p.get("mix") if isinstance(p.get("mix"), dict) else {}, p.get("weights") if isinstance(p.get("weights"), dict) else {}
    out = {
        "name": _text(p.get("name"), 40) or "Shared tuning",
        "description": _text(p.get("description"), 200),
        "mix": {k: _num(mix.get(k, d["mix"][k]), 0, 100, d["mix"][k], True) for k in POOLS},
        "weights": {k: _num(weights.get(k, d["weights"][k]), *WEIGHT_RANGE[k], d["weights"][k]) for k in FEATURES},
    }
    for k, (lo, hi, integer) in RANGES.items():
        out[k] = _num(p.get(k, d[k]), lo, hi, d[k], integer)
    if out["max_duration"] < out["min_duration"]:
        out["max_duration"] = out["min_duration"]
    for k in FLAGS:
        out[k] = bool(p.get(k, d[k]))
    if not any(out["mix"].values()):
        out["mix"] = dict(d["mix"])
    return out


def encode(p: dict) -> str:
    raw = json.dumps(portable(p), separators=(",", ":"), ensure_ascii=False).encode()
    return PREFIX + base64.urlsafe_b64encode(zlib.compress(raw, 9)).rstrip(b"=").decode()


def decode(text: str) -> dict:
    """Read a share code, a link with one in it, a message with one in it, or the tuning's JSON."""
    text = (text or "").strip()
    m = _CODE.search(text)
    if m:
        b = m.group(1)
        try:
            z = zlib.decompressobj()
            raw = z.decompress(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)), MAX_JSON)
            if z.unconsumed_tail:
                raise ShareError("That code is too big to be a tuning.")
            data = json.loads(raw)
        except ShareError:
            raise
        except Exception:
            raise ShareError("That code looks damaged. Check you copied all of it.") from None
        return portable(data)
    if text.startswith("{") and len(text) <= MAX_JSON:
        try:
            return portable(json.loads(text))
        except json.JSONDecodeError:
            pass
    raise ShareError("Couldn't find a share code. It starts with LOON1.")
