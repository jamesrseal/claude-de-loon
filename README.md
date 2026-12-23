# Claude de Loon

<img src="app/static/icon.svg" width="96" alt="">

*(Codename Deepcut: environment variables such as `DEEPCUT_DEMO`, and parts of the code, still use `deepcut`.)*

A self-hosted YouTube Music player built on [ytmusicapi](https://github.com/sigma67/ytmusicapi) and yt-dlp. You set the discovery rules yourself. YouTube Music's algorithm keeps playing your most-played songs. Deepcut does the opposite by default and leans toward the songs in your library you never get to.

Runs as one Docker container and works as a phone web app with lock-screen controls. One server can host [friends and family](#friends-and-family), each with their own account and their own YouTube Music library.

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

### Your stats, and suggestions
**Settings → Your listening → See all your stats** shows the last 7 days, 30 days, 90 days, year or all time:

- Plays, listening time, how often you skipped, and how many songs and artists you heard for the first time.
- **Where your songs came from**: each pool's plays and skip rate. For the pools outside your library, how many of the songs you heard you went on to keep (liked or saved). That's how you tell whether the discovery is working.
- **Your tunings**: plays and skip rate for each tuning, so you can compare one before and after a change. A tuning you've tweaked without saving shows as *(tweaked)*.
- Top artists (tap one for their page) and top songs.

Every play remembers the pool its song came from and the tuning that picked it. Plays from before this feature are sorted into pools by where each song came from.

**Suggestions** appear at the top of the **Tune** tab when your last 30 days point to a change for the tuning you're on. For example, *You skipped 65% of the songs from New artists this month… Move 10 points of the mix to Your library*. They cover the mix, deep cuts, adventure, artist fatigue and new releases, and only appear once there's enough listening to go on. **Apply** tries it at once, as an unsaved tweak (**Save as…** keeps it). **Dismiss** hides it for a month.

### Player controls
- **Volume and mute** sit under the play button and are remembered between visits. iPhones and iPads don't let web pages set the volume, so there you use the hardware buttons and the slider is hidden.
- **Keyboard shortcuts** (on a computer): **Space** play/pause, **J** next song, **K** previous song, **H / L** jump 10 seconds back / ahead, **M** mute. They're ignored while you're typing in search.
- **Repeat** plays the current song once more, then switches itself off (skipping to another song switches it off too). Both full listens count as plays.
- **⋮** opens **Save to playlist** (one of your YouTube Music playlists, or a new private one), **Open in YouTube Music** and **Copy link**.
- **Sleep timer** (in the ⋮ menu): stop after 15, 30, 45 or 60 minutes (with a gentle fade), or at the end of the current song (the next one is left ready to play). A ☾ badge shows the time left.
- **Gapless playback and crossfade**: the next song loads in the background during the last ~25 seconds of the current one, so songs follow on with no gap. Set **Crossfade** in Settings → Playback to overlap and fade them instead. Not on iPhone or iPad, which don't let web pages change the volume.
- **Keeps playing on a locked iPhone or iPad** (iOS 17.1 or later; Settings → Playback, on by default): a locked iPhone won't let a web app start a new song, so there each song's audio is added onto one continuous stream while the one before it plays, and the music never stops between songs. The lock screen, AirPods and car controls work as usual. iOS only allows this with AirPlay off, so while you AirPlay to a speaker Deepcut uses the usual player, and it switches back by itself when the music returns to the iPhone, AirPods or car (or, if the phone is locked then, the next time you open the app). If a song's audio can't go on the stream, Deepcut goes back to the usual way.
- **Even out loudness** (Settings → Playback, on by default): YouTube measures every song's loudness, and Deepcut turns loud songs down to YouTube's target level, as YouTube does. That matters more here, because Deepcut mixes old recordings with modern masters. Quiet songs are left alone. Not on iPhone or iPad.
- **Continue on another device**: your queue and position are saved on the server as you listen. Open Deepcut on another device and it picks up where you left off. Reloading the page also resumes from the same spot.
- **Cast**: a cast button appears next to ⋮ when your browser finds a Chromecast (Chrome) or an AirPlay device (Safari). On iPhone you can also use AirPlay from Control Center. While casting, songs change without crossfades. Cast devices get a key that unlocks your audio and nothing else. Open the app by IP address rather than by the server's name, because a speaker may not know that name.
- **If songs stop playing** (usually after YouTube changes something), a banner asks you to update the container. After three failures in a row Deepcut stops, rather than skipping through your whole queue.
- **Artist pages**: tap the artist's name on the Now Playing screen, an artist in search, or one of your top artists in Stats. You see all their songs Deepcut knows, most popular first so the deep cuts are at the bottom, with your plays of each and **Play next**. The page also shows their new releases and related artists, plus **Session around** them, a link to YouTube Music and **Less of this artist** (or **Unblock**). The first visit to an artist Deepcut hasn't explored fetches their catalogue, which takes a few seconds.
- **Up next, Lyrics and Artist tabs** sit below the player (on a phone, scroll down to them). **Up next** shows the next few songs: click one to play it now, drag ⠿ to reorder (with a finger too, or focus it and use the arrow keys), and ✕ to remove one. **Lyrics** shows YouTube Music's lyrics. Most are timed to the song: the current line lights up, and clicking a line jumps there. **Artist** is a short version of the artist page, with their deep cuts you haven't heard yet, their latest release and related artists. The tab you used last stays open. Lyrics and Artist only load while you can see them, and lyrics are kept on your server for a month, so each song's lyrics are fetched from YouTube Music only once.
- **Keep playing through tunnels** (Settings → Playback, on by default): while a song plays, the next two are downloaded in full, so they play even if your signal drops. It uses a little more data when you skip songs it already downloaded. It's off while casting, and when Chrome finds a Chromecast, because a speaker can't play a copy that's on your phone.
- **Finds** (Settings): songs from outside your library (artist catalogues, related artists, radio, new releases) that Deepcut played you and you went on to like or save, with **Save all to a playlist**.
- In the Queue tab's search, a song result has three actions. Tap the song itself to start a session around it. **Play next** puts it at the top of the queue. **Add to queue** puts it after the other songs you've added, ahead of Deepcut's own picks. Songs you add stay when you Reshuffle or apply a new profile.

## Run it
Claude de Loon is one Docker container. It runs on anything that runs Docker: a NAS, a home server, a Raspberry Pi 4 or 5, or a small cloud server. Images are built for `amd64` and `arm64`.

### Docker
```bash
docker run -d --name claude-de-loon -p 8077:8077 \
  -v /path/to/claude-de-loon:/config --restart unless-stopped \
  ghcr.io/jamesrseal/claude-de-loon:latest
docker logs claude-de-loon    # shows the setup code you need next
```
Or with Docker Compose, using the [`docker-compose.yml`](docker-compose.yml) in this repo: `docker compose up -d`, then `docker compose logs`.

Then open `http://<your-server>:8077` and do the [first-time setup](#first-time-setup).

### Unraid
1. Open the Unraid terminal (the `>_` icon, top right) and install the template:
   ```bash
   mkdir -p /boot/config/plugins/dockerMan/templates-user
   curl -fsSL https://raw.githubusercontent.com/jamesrseal/claude-de-loon/main/unraid/claude-de-loon.xml \
     -o /boot/config/plugins/dockerMan/templates-user/my-claude-de-loon.xml
   ```
2. Go to **Docker** → **Add Container**, pick **claude-de-loon** under **User templates** in the **Template** dropdown, and click **Apply**.
3. Click the loon icon → **Logs** to find the setup code, then click the icon → **WebUI** and do the [first-time setup](#first-time-setup).

If the Docker tab shows a generic icon instead of the loon, delete Unraid's saved copy and hard-refresh the page (Ctrl+F5). Unraid only fetches an icon once:
```bash
rm -f /var/lib/docker/unraid/images/claude-de-loon-icon.png /usr/local/emhttp/state/plugins/dynamix.docker.manager/images/claude-de-loon-icon.png
```

### First-time setup
The first time you open it, Claude de Loon asks you to create the **root** account: the server's owner, who can add everyone else. To prove the server is yours, it also asks for a **setup code**. The code is printed in the container's log when the server starts (a new one each restart, until setup is done), so only someone who can see the log can set the server up.

Then go to **Settings → Connect your account** and [paste your YouTube Music headers](#connecting-youtube-music-browser-headers). The first full sync starts automatically.

To try it before connecting a real account, set `DEEPCUT_DEMO=1`. You get a made-up 60-artist library, and every track plays a short chime. Demo mode skips the setup code.

### Friends and family
One server can serve several people. Accounts work like [audiobookshelf](https://audiobookshelf.org/docs/documentation/server-management/user-management)'s:

| Account type | What it can do |
|---|---|
| **Root** | The owner, made at first-time setup. Everything an admin can do, and no one else can edit or delete it. |
| **Admin** | Add, edit, disable and delete accounts, and reset passwords. Only root can delete an admin. |
| **User** | An ordinary account. |
| **Guest** | Like a user, but can't change their own password. Handy for a shared account, say for the kitchen speaker. |

To add someone, go to **Settings → Accounts → Add an account**. A password is suggested for you, and their sign-in details are copied, ready to send. They sign in, then connect **their own** YouTube Music account in Settings. Everything is per person: their library, plays, thumbs, tunings, settings, new releases and the queue they're playing. Nobody sees anyone else's.

What people share: the server itself, its internet connection, and facts about songs that aren't personal, such as YouTube's AI label and loudness. Those are looked up once for everyone.

**Blend** mixes your picks with songs from someone else's library on the same server. Press **⇄ Blend…** on the Queue tab and pick a person. The queue then alternates between your own picks and theirs: their most-played and liked songs, songs you haven't heard, and songs you both have (marked *In both your libraries*). Your own thumbs-down songs and blocked artists still never play. Press ✕ on the banner to end it.

Nobody can blend with you until you switch on **Settings → Blend → Let others on this server blend with my library**. It's off by default. They hear songs you saved or liked, never your uploads, history or thumbs, and they can't browse your library. Songs from a blend that you go on to like show up in your Finds.

**Disabling** an account signs it out everywhere and keeps its data. **Deleting** an account removes its data from the server for good. It doesn't touch the person's YouTube Music account. Changing or resetting a password signs that account out on every other device.

Signing in: after 8 wrong passwords for a username (or from an address), sign-in is refused for 15 minutes. Passwords are stored as scrypt hashes. "Remember me" lasts 30 days. Otherwise you're signed out when the browser closes.

### Reaching it from outside your home
On your home network you're done. For phones on mobile data, or friends and family elsewhere, pick one of these:

- **Tailscale (easiest and safest).** Install [Tailscale](https://tailscale.com) on the server (on Unraid, the Tailscale plugin) and on each person's phone or computer, and [share the server](https://tailscale.com/kb/1084/sharing) with them. Nothing is exposed to the internet, and the app opens at the server's Tailscale address.
- **A reverse proxy with HTTPS.** For example Nginx Proxy Manager, SWAG, Caddy or Traefik, with a domain name and a Let's Encrypt certificate. Don't expose port 8077 directly: without HTTPS, passwords and sign-in cookies cross the internet unencrypted. Sign-in cookies are marked secure when the proxy sends `X-Forwarded-Proto: https`, which these proxies do by default. Turn off proxy buffering so audio starts right away and seeking stays snappy.

  Nginx example, also under a sub-path (every URL in the app is relative; keep the trailing slashes):
  ```nginx
  location /loon/ {
      proxy_pass http://192.168.1.10:8077/;
      proxy_set_header X-Forwarded-Proto $scheme;
      proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
      proxy_buffering off;
  }
  ```

Keep in mind:
- **Your upload bandwidth.** All audio streams through your server, at about 130–160 kbps per listener. That's fine on most home connections for a handful of people listening at once.
- **YouTube sees one address.** Everyone's audio comes from your server's IP address. A few people are fine. Many listening at once makes YouTube's "confirm you're not a bot" checks more likely, and those stop playback for everyone until they clear.

### Updating
- **Docker:** `docker pull ghcr.io/jamesrseal/claude-de-loon:latest`, then recreate the container (`docker compose pull && docker compose up -d`).
- **Unraid:** **Docker** tab → the container's icon → **Update** (or **Check for Updates**).

The image is rebuilt every week, so yt-dlp keeps up with YouTube changes. When songs stop playing, updating usually fixes it. `latest` follows the main branch. To stay on a release, use its version tag instead, such as `:1.2` for the newest 1.2.x.

### Backing up
Everything lives in the config folder:
```
/config
  server.db        accounts, sign-in sessions, shared song facts
  deepcut.db       the root account's library, plays, tunings and settings
  browser.json     the root account's YouTube Music headers (treat it like a password)
  users/<id>/      everyone else's deepcut.db and browser.json
  .secret          signs audio links for casting
```
Back up the whole folder. Don't share it: the `browser.json` files let anyone use those YouTube accounts.

### Upgrading from a single-person install
Versions before accounts had one optional shared password (`DEEPCUT_PASSWORD`). After upgrading, the first account you create becomes root **and keeps all your existing data**. If `DEEPCUT_PASSWORD` is set, it also works as the setup code. Once root exists you can remove that variable. The old image name, `ghcr.io/jamesrseal/deepcut`, still gets the same updates, so existing containers keep working. New installs should use `claude-de-loon`.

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
4. Paste the headers into Settings. They're saved in your account's data folder (`browser.json`) and stay valid until you sign out of that browser session. Each person does this with their own account.

**Optional: a cookies.txt.** If your uploads won't play, or YouTube starts refusing songs, add a `cookies.txt` in **Settings → YouTube Music → Cookies file**. It's only used when needed: for your uploads, and for songs YouTube won't play without a sign-in (when it asks the server to prove it isn't a bot, or for age-restricted songs). After a bot check it's used for half an hour, then the server tries without it again. Everything else plays without your account, so your sign-in is used as little as possible.
1. Use **Firefox** with the **cookies.txt** extension, and allow it in private windows. Chrome on Windows ties Google sign-ins to your PC, so cookies copied out of it can stop working within a day or two.
2. In a private window, sign in at music.youtube.com, then click the extension → format **Netscape** → **Export**.
3. Close the private window straight away (don't sign out: YouTube refreshes the cookies of an open session), then add the file in Settings.

**A cookies.txt can also do the syncing.** If you haven't pasted headers, or YouTube Music signs them out (the sync would otherwise fail with a "Sign in to listen" page), syncing switches to your cookies.txt on its own, so one file keeps everything connected. Settings then says *Connected through your cookies file*. Pasting fresh headers switches back.

A cookies.txt is a sign-in, so Claude de Loon is careful with it. It's only accepted over HTTPS or from a device on the server's own network, never over plain HTTP from outside. Only its YouTube and Google cookies are kept. It's saved in your account's data folder, readable by the server only. It's never sent back to any browser. Each account has its own. The headers you paste follow the same HTTPS-or-home-network rule.

### Your uploads
Songs you uploaded to YouTube Music are synced as library songs and labelled **Your upload** in the queue. They're private to your account, so Deepcut plays them using the cookies from the headers you pasted, and uses those cookies for uploads only. Everything else streams without your account. If you've added a `cookies.txt`, that's used instead.

An uploaded song by an artist YouTube Music knows counts as that artist, for artist spacing, fatigue and blocking. Uploads don't get *deep cut* ranks or YT Music radio.

If uploads won't play, paste fresh headers in Settings, or add a `cookies.txt` there. The server log explains which upload failed.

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

Each release has **Play**, **Queue** and **✕** (hide it; its songs also stop counting as new). Tap a release to see its songs, and tap a song to play it next. **Shuffle them all** switches to the **New Releases** profile and starts playing. When there are releases by your artists you haven't seen yet, the tab's star turns solid, and a badge counts them. Both clear when you open the tab.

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
  main.py      FastAPI routes, sign-in, audio proxy
  accounts.py  accounts, roles, passwords, sign-in sessions
  spaces.py    each account's own database, YouTube Music client and syncer
  share.py     share codes for tunings
  engine.py    pools, scoring, sampling, explanations, presets
  insights.py  the Stats page, and tuning suggestions drawn from it
  blend.py     Blend: mixing in songs from a friend's library
  ailabels.py  YouTube's AI label: lazy per-song check before queueing
  ytm.py       ytmusicapi sync: library, likes, history, artist catalogues, related artists, radio
  stream.py    yt-dlp resolver (m4a first so iOS lock-screen playback works)
  db.py        SQLite schema
  demo.py      fake account for DEEPCUT_DEMO=1 and tests
  static/      the player (plain HTML/CSS/JS, no build step)
tests/         engine, API and account tests (run: pytest)
```

## Caveats
- ytmusicapi and yt-dlp are both unofficial. Playing audio this way is meant for personal use and isn't sanctioned by YouTube. Expect occasional breakage after YouTube changes, which the weekly image rebuild usually fixes.
- It's built for hosting yourself and the people you know. Each person connects their own YouTube Music account. One account's library is only used by someone else through Blend, which each person has to switch on for themselves. It shouldn't be run as a public service.
- The googlevideo audio URLs only work from the IP that requested them, so all audio is proxied through your server.
- The first track after opening the app takes ~8 seconds to start: yt-dlp needs a few seconds to resolve it, and YouTube's audio URLs only become valid a few seconds after they're issued. The player resolves the next track while the current one plays, so skips and track changes are near-instant after that. While a song loads, a ring spins around the play button and a short note under the seek bar says what's happening.

## Why only YouTube Music?
People ask about Spotify and Apple Music. As of December 2026:

- **Spotify doesn't allow an app like this.** Its [Developer Policy](https://developer.spotify.com/personal/documentation/policy) forbids products integrated with another service's streams, analysing Spotify content, and replacing a core Spotify experience such as choosing what plays next. Its [Developer Terms](https://developer.spotify.com/personal/documentation/terms) forbid keeping a database of Spotify content, which is how Claude de Loon learns your library. Personal apps are also capped at the owner plus 5 users ([access tiers](https://developer.spotify.com/personal/documentation/web-api/concepts/access-tiers)), and Spotify no longer offers related artists or popularity data.
- **Apple Music is possible, but costly and limited.** Everyone hosting it would need their own $99/year Apple Developer membership and HTTPS ([MusicKit](https://developer.apple.com/musickit/), [license agreement](https://developer.apple.com/support/terms/apple-developer-program-license-agreement/)). Apple Music in a web page stops playing when an iPhone locks. There's also no crossfade, no loudness levelling, and only your last 30–50 plays.

If you'd like to take on Apple Music anyway, start a thread in [Discussions](https://github.com/jamesrseal/claude-de-loon/discussions) first.

## Community
- **Questions, ideas and show-and-tell** (including [shared tunings](#sharing-a-tuning)): [Discussions](https://github.com/jamesrseal/claude-de-loon/discussions).
- **Bugs:** [open an issue](https://github.com/jamesrseal/claude-de-loon/issues/new/choose). Include the version from the bottom of Settings.
- **Security problems:** please report them privately. See [SECURITY.md](SECURITY.md).
- **Contributing code:** see [CONTRIBUTING.md](CONTRIBUTING.md). Everything runs offline in demo mode, so you don't need a YouTube Music account to work on it.

## License
[GPL-3.0](LICENSE). You're free to use, study, change and share Claude de Loon. If you share a changed version, share its source under the same license.
