# Aurora Spotify

![Aurora Spotify](screenshot.jpg)

A lightweight, native Linux Spotify client built with **GTK3** and **Spotify Soloist**, styled after the **Aurora** Spicetify theme.

Designed to replace the ~2 GB official Electron client with something fast, predictable, and leak-free:
* **~85 MB RAM** with the full 3-column UI (~57 MB GUI + ~27 MB Soloist)
* **~27 MB RAM** in Headless mode (phone remote control)
* **0 MB RAM** when closed (closing the window kills `soloist` cleanly—no hidden background processes)

---

## Features

### 1. Headless Mode (~27 MB RAM)
Control music from Spotify on your phone without keeping a desktop UI open:
* Click **Headless** in the top bar—the GTK3 window closes (~57 MB freed) while `soloist` keeps playing at **~27 MB**.
* Reopen **Aurora Spotify** anytime to reattach to the running `soloist` session.
* Normal close (`X`) always shuts down `soloist` completely (`0 MB` left behind).
* Also supports CLI flags and dock right-click actions:
  * `light_spotify_app --headless` — launch straight into audio-only Connect mode
  * `light_spotify_app --stop` — stop any running headless `soloist` process

### 2. Pinned Playlists + Weekly Auto-Reset (Discover Weekly Workaround)
Spotify's Web API blocks third-party apps from reading algorithmic `owner: Spotify` playlists like **Discover Weekly** and **Release Radar**. Aurora Spotify works around this:
* Click **`+ Pin`** in **Your Library** and paste any Spotify playlist link or URI.
* Clicking **Play** on a pinned playlist temporarily forces linear playback (`shuffle off`), captures the current track + upcoming `soloist ctl queue` tracks, and caches them locally for the current ISO week (`YYYY-Www`).
* **Automatic Monday reset:** Whenever the ISO week rolls over on Monday, the cache clears automatically so your new week's tracks get captured fresh.
* **Smart delta-skipping:** Double-clicking any track inside a pinned playlist calculates the offset from the currently playing song and steps forward/backward (`next`/`prev`) so you stay inside the real playlist context without restarting from track 1.
* Right-click any pinned playlist in the sidebar to **Unpin** it.

### 3. Aurora Theme + Spicetify `color.ini` Support
* Ships with the **Aurora** palette (`#02040a` midnight background, `#0c1a24` cards, `#4dffc3` mint, `#8a7dff` violet) in `~/.config/light_spotify_app/color.ini`.
* Swap in any Spicetify `color.ini` file to retheme the GTK3 CSS.
* Animated Cairo/Pango linear-gradient hero titles (`AuroraHeroLabel`).

### 4. LoopyLoop (A–B Section Looping)
* Set loop markers **A** and **B** right from the bottom player bar and toggle **Loop** to repeat any section of a track automatically.
* Uses timestamp interpolation (`anchor_ms + elapsed * speed`) on Soloist's playback state for accurate live tracking and seeking.

### 5. Library, Safe Like/Unlike & Queue
* **3-column layout:** Library sidebar, Center Home/Playlist/Search view, Right Now Playing + 2-line **Up Next** queue.
* **Recent-play sorting:** Playlists move to the top of your library when you actually play from them (not just when browsing).
* **Safe Like / Unlike:** Liking a track is 1-click (`♡ Like` → `♥ Liked`), while unliking requires a confirmation dialog so you don't lose liked songs by accident.
* **Add to Playlist:** Add the currently playing track to any of your playlists via **`+ Playlist`**.
* **Clean UX:** Single-click selects tracks, double-click plays; deduplicated Recently Played list; fixed-width player controls so long track names never shift buttons.

---

## Comparison

| Feature | Aurora Spotify (UI) | Aurora Spotify (Headless) | Official Desktop App | Spotify Web Player |
| :--- | :--- | :--- | :--- | :--- |
| **RAM Usage** | ~85 MB | ~27 MB | ~1.5–2.0 GB | ~273 MB (+ browser) |
| **Zero Background Leech** | Yes (0 MB on close) | On `--stop` | Often stays in tray | Tied to browser |
| **Lossless FLAC (24-bit/44.1 kHz)** | Yes (via Soloist*) | Yes (via Soloist*) | Yes | No (256 kbps AAC max) |
| **Offline Downloads** | No | No | Yes | No |
| **LoopyLoop (A–B)** | Built-in | — | Requires Spicetify | No |
| **Phone Remote (Connect)** | Yes | Yes | Yes | Limited |

*\*Spotify Soloist supports up to 24-bit/44.1 kHz FLAC on qualifying Premium accounts and manages stream bitrate automatically (`audio.play_bitrate_non_metered_migrated=true`), without a manual quality toggle in the phone Connect menu.*

---

## Requirements & Setup

1. **Spotify Premium** (required by Spotify Soloist).
2. **Spotify Soloist (`x86_64` Linux):**
   * Download `soloist_release_x86_64.tar.gz` and generate a Soloist API key from [developer.spotify.com/documentation/soloist](https://developer.spotify.com/documentation/soloist).
   * Place the `soloist` binary at `~/.local/bin/soloist`. *(Note: Soloist binaries expire every 90 days and need periodic updates.)*
3. **Spotify Developer App (for Library, Search, Art & Playlist edits):**
   * Create an app on [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard) with Redirect URI `http://127.0.0.1:8989/login`.
4. **System dependencies:** `python3`, `python3-gi`, `gir1.2-gtk-3.0`, `python3-cairo`.
5. **Run:**
   ```bash
   light_spotify_app
   ```
   Enter your Soloist API key and Developer Client ID in **Setup** on first launch, then pair once from your phone's Spotify Connect menu (`light_spotify_app`).
