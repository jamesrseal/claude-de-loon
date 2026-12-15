# Contributing to Claude de Loon

Thanks for helping! Bug reports, ideas, shared tunings, docs fixes and code are all welcome.

## Getting set up
You don't need a YouTube Music account: demo mode runs everything against a made-up library, offline.

```bash
git clone https://github.com/jamesrseal/claude-de-loon.git
cd claude-de-loon
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt pytest
pytest                                               # about a minute
DEEPCUT_DEMO=1 DEEPCUT_CONFIG=./config uvicorn app.main:app --reload --port 8077
```
Open http://localhost:8077, create the root account (demo mode needs no setup code) and press play. Delete `./config` to start over.

## How the code is laid out
- `app/engine.py` is the algorithm: pools, scores, sampling and the "why" line. Start here for anything about what plays next.
- `app/ytm.py` syncs from YouTube Music, and `app/stream.py` turns a song into audio.
- `app/accounts.py` and `app/spaces.py` hold accounts, and each account's own data.
- `app/main.py` has the HTTP routes. Every `/api/` route acts on the signed-in account's space (`sp: Me`).
- `app/static/` is the whole front end: plain HTML, CSS and JavaScript, with no build step and no framework. Please keep it that way.
- `app/demo.py` is the fake YouTube Music account used by demo mode and the tests. If you use a new ytmusicapi call, add it there too.

## Making a change
1. For anything bigger than a small fix, open an issue or discussion first, so we can agree on the approach before you spend time on it.
2. Add or update tests. API behaviour goes in `tests/test_api.py`, accounts in `tests/test_accounts.py`, the algorithm in `tests/test_engine.py`.
3. Run `pytest` and try the change in demo mode, on a phone-sized window as well as a wide one.
4. Update the README if you changed something people see.
5. Open a pull request saying what changed and why. CI runs the tests on every pull request.

## Guidelines
- **Keep people's data separate.** Anything personal belongs in the account's own database, never in `server.db`. Only facts about songs that are the same for everyone (like YouTube's AI label) are shared.
- **Treat anything from outside as untrusted.** That includes share codes, pasted headers, and whatever YouTube returns.
- **Be gentle with YouTube.** Space out API calls (see `PAUSE` in `ytm.py`), cache what you can, and never make one account's library or cookies serve another.
- **No new dependencies** without a good reason. The image should stay small and quick to rebuild.
- **Plain words in the interface.** Say what a control does and what turning it up does, like the existing slider hints.

By contributing, you agree that your contributions are licensed under the project's [GPL-3.0 license](LICENSE).

## Releases
Maintainers tag releases as `vX.Y.Z`. CI then publishes `ghcr.io/jamesrseal/claude-de-loon:X.Y.Z` and `:X.Y`, and every push to `main` publishes `:latest`.
