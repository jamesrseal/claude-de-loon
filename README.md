# Claude de Loon

<img src="app/static/icon.svg" width="96" alt="">

*(Codename Deepcut: the code, environment variables and Docker image still use `deepcut`.)*

A self-hosted YouTube Music player built on [ytmusicapi](https://github.com/sigma67/ytmusicapi) and yt-dlp. You set the discovery rules yourself. YouTube Music's algorithm keeps playing your most-played songs. Deepcut does the opposite by default and leans toward the songs in your library you never get to.

Runs as one Docker container, works as a phone web app with lock-screen controls, and stores everything in a single SQLite file.

## How the algorithm works

Each queue slot is filled in two steps. A **profile** controls both, and you can change every number on the **Tune** tab.

**1. Pick a pool** (the `mix` percentages)

| Pool | What's in it |
|---|---|
| **Library** | Songs you saved or liked, plus your [uploads](https://music.youtube.com/library/uploads) |
| **Your artists, unsaved** | The full catalogue (up to 100 songs, ranked by popularity) of artists already in your library |
| **New artists** | Songs by related artists and YT Music radio finds you've never saved |

**2. Score every track in that pool, then sample one**

| Feature | 0 → 1 means… | Default weight |
|---|---|---|
| Unheard lately | days since last play ÷ "stale after" days (never played = 1) | 1.0 |
| Few plays | 1 / (1 + play count) | 1.6 |
| Deep cut | how far down the artist's popularity list it is | 0.8 |
| Liked | you liked it or thumbed it up | 0.2 |
| Artist fatigue *(penalty)* | your recent plays of this artist, relative to your most-played artist | 1.0 |
| Skip penalty *(penalty)* | how often you skip it | 1.2 |
| Near the seed | only in a "session around…": radio neighbours, same artist, related artists | 1.5 |
| New release | from an album, EP or single that came out recently: 1 on release day, falling to 0 at the end of the new-release window | 1.0 |

`score = Σ weight × feature`, and the pick is sampled with probability ∝ `exp(score / adventure)`. Adventure 0 always plays the top-scored song. Higher values loosen it up.

Hard rules sit on top of the scores. Thumbs-down songs and blocked artists never play. (Press a lit thumb again to take it back. Pressing a lit thumbs up un-likes the song, in YouTube Music too, without counting as a thumbs down.) Songs inside the cooldown window are skipped. One artist can't repeat within *artist spacing* slots.

Every queued song shows a **why** line (e.g. *Library · never played · deep cut #23*). On the Now Playing screen, the **Why this track?** button under the album art flips it over to a radar plot that breaks the score down feature by feature. Tap a point for the details.

Six presets are included: **Deep Cuts** (the default), **Never Played**, **Artist Deep Dive**, **Explorer**, **New Releases** (only songs from new releases) and **Comfort Food**. Change any of them and **Save as…** to keep your own version.

### Sharing a tuning
A tuning (any profile, including unsaved tweaks) can be shared with anyone running their own Claude de Loon. On the **Tune** tab press **Share this tuning…** and copy the link or the code. The code starts with `LOON1.` and is about 400 characters. The other person presses **Import a shared tuning…** on their own server and pastes the link or the code. The link only opens straight into the import screen on *your* server, so on theirs they paste it. They see a preview first, then either **Add to my tunings** or **Just try it** without saving.

A code holds only the sliders and toggles: nothing about your library, your listening or your server. Codes from other people are treated as untrusted. Only known settings are read, and each one is clamped to the range its slider allows.

### Feedback the algorithm learns from
- **Skips**: pressing next before you've heard half the song counts as a skip. Skipped songs sink.
- **Full plays** feed play count, staleness and artist fatigue.
- **👍** marks a song as liked, and with *sync ratings* on it is also liked in YouTube Music, which puts it in your library. **👎** means never play it again.
- **Less of this artist** blocks the artist. You can undo it in Settings.
- **Not now** (in the ⋮ menu) snoozes a song for a month: it skips without counting as a skip, then stays out of your queues until the month is up. It sits between a skip and 👎. Snoozed songs are listed in Settings, where you can wake them early.
- **Session around this** builds a queue that stays near one song or artist. It pulls that song's YT Music radio the first time.

Your YT Music history is imported on each sync as a rough "last played" for songs Deepcut hasn't played itself. YT Music only reports *Today / This week / March 2026*, so Deepcut's own play log takes over from there.

### Player controls
- **Volume and mute** sit under the play button and are remembered between visits. iPhones and iPads don't let web pages set the volume, so there you use the hardware buttons and the slider is hidden.
- **Keyboard shortcuts** (on a computer): **Space** play/pause, **J** next song, **K** previous song, **H / L** jump 10 seconds back / ahead, **M** mute. They're ignored while you're typing in search.
- **Repeat one** replays the current song until you turn it off or skip. Each full listen counts as a play.
- **⋮** opens **Save to playlist** (one of your YouTube Music playlists, or a new private one), **Open in YouTube Music** and **Copy link**.
- **Sleep timer** (in the ⋮ menu): stop after 15, 30, 45 or 60 minutes (with a gentle fade), or at the end of the current song (the next one is left ready to play). A ☾ badge shows the time left.
- **Gapless playback and crossfade**: the next song loads in the background during the last ~25 seconds of the current one, so songs follow on with no gap. Set **Crossfade** in Settings → Playback to overlap and fade them instead. Not on iPhone or iPad, which don't let web pages change the volume.
- **Even out loudness** (Settings → Playback, on by default): YouTube measures every song's loudness, and Deepcut turns loud songs down to YouTube's target level, as YouTube does. That matters more here, because Deepcut mixes old recordings with modern masters. Quiet songs are left alone. Not on iPhone or iPad.
- **Continue on another device**: your queue and position are saved on the server as you listen. Open Deepcut on another device and it picks up where you left off. Reloading the page also resumes from the same spot.
- **Cast**: a cast button appears next to ⋮ when your browser finds a Chromecast (Chrome) or an AirPlay device (Safari). On iPhone you can also use AirPlay from Control Center. While casting, songs change without crossfades. If you've set a password, cast devices get a key that unlocks the audio and nothing else. Open the app by IP address rather than `tower`, because a speaker may not know the `tower` name.
- **If songs stop playing** (usually after YouTube changes something), a banner asks you to update the container. After three failures in a row Deepcut stops, rather than skipping through your whole queue.
- **Finds** (Settings): songs from outside your library (artist catalogues, related artists, radio, new releases) that Deepcut played you and you went on to like or save, with **Save all to a playlist**.
- In the Queue tab's search, a song result has three actions. Tap the song itself to start a session around it. **Play next** puts it at the top of the queue. **Add to queue** puts it after the other songs you've added, ahead of Deepcut's own picks. Songs you add stay when you Reshuffle or apply a new profile.

## Run it

### Unraid / Docker
1. Push this folder to a GitHub repo. The included workflow (`.github/workflows/docker.yml`) runs the tests and publishes `ghcr.io/jamesrseal/deepcut:latest`. It also rebuilds weekly, because yt-dlp has to keep up with YouTube changes.
   Because the repo is private, the image on ghcr.io is private too, so Unraid has to sign in once before it can pull it:
   - On GitHub, open **Settings → Developer settings → Personal access tokens (classic)** and create a token with only the `read:packages` scope.
   - In the Unraid terminal, run `docker login ghcr.io -u jamesrseal` and paste the token as the password. Unraid keeps the login, so updates pull normally after that.
2. On Unraid, add a container from that image. The easiest way is to install the template from `unraid/claude-de-loon.xml`. Unraid reads user templates from its flash drive, so open the Unraid terminal (the `>_` icon, top right) and paste this block. It's the same XML as `unraid/claude-de-loon.xml`, and it prints nothing if it worked:
   ```bash
   mkdir -p /boot/config/plugins/dockerMan/templates-user
   cat > /boot/config/plugins/dockerMan/templates-user/my-claude-de-loon.xml <<'EOF'
   <?xml version="1.0"?>
   <Container version="2">
     <Name>claude-de-loon</Name>
     <Repository>ghcr.io/jamesrseal/deepcut:latest</Repository>
     <Network>bridge</Network>
     <WebUI>http://[IP]:[PORT:8077]/</WebUI>
     <Icon>http://192.168.1.207:8077/static/icon-192.png</Icon>
     <Overview>YouTube Music player with a discovery algorithm you tune yourself.</Overview>
     <Category>MediaServer:Music</Category>
     <Config Name="WebUI" Target="8077" Default="8077" Mode="tcp" Type="Port" Display="always" Required="true">8077</Config>
     <Config Name="Config" Target="/config" Default="/mnt/user/appdata/deepcut" Mode="rw" Type="Path" Display="always" Required="true">/mnt/user/appdata/deepcut</Config>
     <Config Name="Password" Target="DEEPCUT_PASSWORD" Default="" Type="Variable" Display="always" Required="false" Mask="true"></Config>
     <Config Name="Demo mode" Target="DEEPCUT_DEMO" Default="0" Type="Variable" Display="advanced" Required="false">0</Config>
   </Container>
   EOF
   ```
   Then go to the **Docker** tab → **Add Container**, pick **claude-de-loon** under **User templates** in the **Template** dropdown, optionally set a **Password** (worth it if the app is reachable from outside your LAN), and click **Apply**.

   **The loon icon:** the template's Icon URL points at the icon the app serves itself (the repo is private, so Unraid can't fetch it from GitHub). It assumes your server is at `192.168.1.207`, so change that address if yours is different. Unraid tries to fetch the icon before the container is running, then keeps whatever it saved. If the Docker tab shows a generic icon, wait until the container is running, delete Unraid's saved copy, and hard-refresh the Docker tab (Ctrl+F5). In the command, replace `claude-de-loon` with your container's name if you named it something else:
   ```bash
   rm -f /var/lib/docker/unraid/images/claude-de-loon-icon.png /usr/local/emhttp/state/plugins/dynamix.docker.manager/images/claude-de-loon-icon.png
   ```

   To set it up by hand instead, click **Add Container**, set Name to `claude-de-loon` and Repository to `ghcr.io/jamesrseal/deepcut:latest`, and use **Add another Path, Port, Variable…** to add:
   - port `8077` → `8077`
   - path `/config` → `/mnt/user/appdata/deepcut`
   - variable `DEEPCUT_PASSWORD` (optional)
   - under **Advanced View**, Icon URL `http://<your-server-ip>:8077/static/icon-192.png`
3. Open `http://tower:8077` (use your server's name or IP if it isn't `tower`, or click the Deepcut icon on the Docker tab → **WebUI**). Go to **Settings → Connect your account** and paste your headers (steps below). The first full sync starts automatically.

To try it before connecting your account, set `DEEPCUT_DEMO=1`. You get a made-up 60-artist library, and every track plays a short chime.

**Behind Nginx Proxy Manager with a sub-path** (e.g. `/deepcut`): every URL in the app is relative, so a location like the one below works. Keep the trailing slashes.
```
location /deepcut/ { proxy_pass http://192.168.1.207:8077/; proxy_buffering off; }
```
`proxy_buffering off` lets audio start right away and makes seeking responsive.

### Without Docker
```bash
pip install -r requirements.txt          # needs deno or node on PATH for yt-dlp
DEEPCUT_CONFIG=./config uvicorn app.main:app --port 8077
```

### Connecting YouTube Music (browser headers)
This is ytmusicapi's [browser authentication](https://ytmusicapi.readthedocs.io/en/stable/setup/browser.html):
1. On a computer, open music.youtube.com while signed in. Firefox is the easiest browser for this.
2. Open DevTools → **Network**, filter for `browse`, then click **Library**.
3. Right-click a POST `browse?…` request → **Copy → Copy request headers**.
4. Paste the headers into Deepcut's Settings. They're saved to `/config/browser.json` and stay valid until you sign out of that browser session.

**Optional:** if YouTube starts asking yt-dlp to sign in, or you want Premium audio quality, export a `cookies.txt` (Netscape format) from the same browser and put it at `/config/cookies.txt`.

### Your uploads
Songs you uploaded to YouTube Music are synced as library songs and labelled **Your upload** in the queue. They're private to your account, so Deepcut plays them using the cookies from the headers you pasted, and uses those cookies for uploads only. Everything else streams without your account. If you've added a `cookies.txt`, that's used instead.

An uploaded song by an artist YouTube Music knows counts as that artist, for artist spacing, fatigue and blocking. Uploads don't get *deep cut* ranks or YT Music radio.

If uploads won't play, paste fresh headers in Settings, or add a `cookies.txt`. The server log explains which upload failed.

## Sync settings (Settings tab)
| Setting | Default | What it controls |
|---|---|---|
| Library artists to explore | 40 | How many of your top artists get their full catalogue pulled |
| Songs per artist catalogue | 100 | How deep into each catalogue to go |
| Related artists per artist | 3 | New artists explored per library artist |
| Radio seeds per sync | 10 | Random library songs whose YT Music radio gets sampled |
| New release window (days) | 60 | How long an album or single counts as new |

API calls are paced, and artist data is cached for 14 days, so syncing again is quick.

**Sync automatically** (on by default) keeps things fresh without pressing anything: a library-only sync daily and a full sync weekly, in the background. If an automatic sync fails, for example because your headers expired, it waits 6 hours before trying again, and the error shows in Settings.

### New releases
The **New** tab lists albums, EPs and singles that came out within the new-release window, newest first:

- **From your artists**: every artist in your library, which includes the artists of songs you've liked. Each sync looks at the albums and singles on their artist pages, checking each artist every 3 days.
- **Suggested by YouTube Music**: YouTube Music's own **New releases** shelf from the Home page, which is personalised to your account. Releases on it by your artists go in the first list.

Each release has **Play**, **Queue** and **✕** (hide it; its songs also stop counting as new). Tap a release to see its songs, and tap a song to play it next. **Shuffle them all** switches to the **New Releases** profile and starts playing. A badge on the tab counts releases by your artists found since you last looked.

New songs also turn up in your everyday queues: the **New release** weight lifts them in every profile.

How dates work: YouTube Music only gives a release's year, so for anything from this year (or last year, early in January) Deepcut looks up when YouTube published its songs, which is the release date. That costs a few calls per release, so the first check of a big library can take ten minutes or more. Later checks are much quicker. The first look at an artist records what's already out. Anything that appears on a later look counts as new even if YouTube can't date it, unless its year says it's an old album added late.

### Hiding AI music
**Hide songs YouTube labels as AI-generated** is on by default. It uses the [label YouTube added in Oct 2026](https://blog.youtube/news-and-events/youtube-music-ai-labels/) for songs made primarily with generative AI. YouTube Music's own data doesn't include the label yet, but the YouTube watch page does, so Deepcut checks each song there just before it's queued. If a song is labelled, Deepcut picks another.

- Each check takes about half a second. Up to 6 run at once, and answers are remembered. Unlabelled songs are checked again after 30 days, because labels can be added later.
- If a check fails, the song is allowed and checked again next time.
- It only catches songs YouTube has labelled. Plenty of AI music isn't labelled (yet).
- Songs you pick yourself from search still play. The setting applies to the queues Deepcut builds.

## Layout
```
app/
  main.py      FastAPI routes, optional password, audio proxy
  engine.py    pools, scoring, sampling, explanations, presets
  ailabels.py  YouTube's AI label: lazy per-song check before queueing
  ytm.py       ytmusicapi sync: library, likes, history, artist catalogues, related artists, radio
  stream.py    yt-dlp resolver (m4a first so iOS lock-screen playback works)
  db.py        SQLite schema
  demo.py      fake account for DEEPCUT_DEMO=1 and tests
  static/      the player (plain HTML/CSS/JS, no build step)
tests/         engine + API tests (run: pytest)
```

## Caveats
- ytmusicapi and yt-dlp are both unofficial. Playing audio this way is meant for personal use and isn't sanctioned by YouTube. Expect occasional breakage after YouTube changes, which the weekly image rebuild usually fixes.
- The googlevideo audio URLs only work from the IP that requested them, so all audio is proxied through your server.
- The first track after opening the app takes ~8 seconds to start: yt-dlp needs a few seconds to resolve it, and YouTube's audio URLs only become valid a few seconds after they're issued. The player resolves the next track while the current one plays, so skips and track changes are near-instant after that.
