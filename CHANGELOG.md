# Changelog

## Unreleased
- **Accounts for friends and family**, modelled on audiobookshelf: root, admin, user and guest accounts. Each account connects its own YouTube Music account and has its own library, plays, tunings and settings. Admins add, edit, disable and delete accounts in Settings.
- **First-time setup** creates the root account, using a setup code from the server log. The first account keeps an existing install's data. The old shared `DEEPCUT_PASSWORD` is replaced by accounts and works as the setup code when upgrading.
- Images are now published as `ghcr.io/jamesrseal/claude-de-loon` (the old `deepcut` name still updates), for amd64 and arm64, with version tags for releases.
- The version is shown at the bottom of Settings.

## Earlier
- Share tunings between servers with a link or a `LOON1.` code.
- **New** tab: new albums, EPs and singles from your artists and YouTube Music's suggestions, plus a New Releases profile.
- Thumbs up toggles off.
- Auto-sync, gapless playback and crossfade, loudness levelling, sleep timer, snooze, continue on another device, casting, Finds.
- Uploads, the AI-music filter, the "Why this track?" radar, volume, repeat, keyboard shortcuts and Save to playlist.
