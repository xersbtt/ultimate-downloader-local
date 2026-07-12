# Changelog

All notable changes to Ultimate Downloader Local will be documented in this file.

## v3.1.0 (2026-07-12)

**Theme: TMDB Metadata Matching & TorBox Share Links (parity with Colab v6.3)**

### ✨ New Features

- **TMDB Metadata Matching** - Filenames are matched against TMDB at resolve time for canonical
  show/movie names, automatic year detection, and correct Plex folder naming
  - **Absolute-episode → season mapping**: high-count anime episodes (e.g. `One Piece - 1085`)
    are converted to the correct `SxxEyy` using TMDB per-season episode counts — only when the
    filename has no explicit season marker
  - Romaji anime titles matched via TMDB alternative titles (e.g. "Ore dake Level Up na Ken" → "Solo Leveling")
  - GUI queue annotates matched files (`→ Show Name (Year)`); match count is logged
  - **Manual match correction (GUI)**: a "🎬 Fix Match" row under the queue lets you correct or
    clear the auto-match per item — select rows, then paste a TMDB URL / `tv:12345` / `movie:12345`,
    or type a title to search. Corrections persist across stop/resume (saved with the session)
  - Persistent query cache (`tmdb_cache.json`, capped at 500 entries) avoids repeat API calls
  - Configure via `TMDB_API_KEY` in `.env` / `--tmdb-key` (CLI) / Settings (GUI); toggle with the
    "TMDB matching" checkbox. Fully optional — no key means pure filename parsing, and Force Name always wins
- **TorBox Share Links** - Paste a `torbox.app/download?id=...&type=...` link (the TorBox site's
  "Copy JDownloader Folder Links" button) and the queue expands it into every file in the torrent
  with real filenames. Works for torrents, usenet, and web downloads
- **TorBox CDN Links** - Bare `store-*.tb-cdn.io/dld/<uuid>` links download directly and are named
  from the server's `Content-Disposition` header instead of the opaque UUID
- **Parallel Cached TorBox Downloads** - When a TorBox item is already cached, its per-file direct
  links are pre-fetched and the files join the parallel aria2 pool instead of downloading one-by-one
- **Stop a Running Batch** - New 🛑 Stop button (GUI) and Ctrl+C (CLI) stop cleanly: active
  aria2/megadl processes are terminated, not-yet-started items stay pending, and the session is
  saved so resume picks up where you left off
- **Auto Retry** - New "Auto Retry" field (GUI) / `--auto-retry N` (CLI): a batch that ends with
  failures automatically re-runs the failed items, up to N extra passes. Each pass starts with a
  5-second cancellable countdown. A user-initiated stop always ends the chain

### 🐛 Bug Fixes

- **Episode-range pack names mapped every file to episode 1**: Filenames like
  `Show.EP01-70.2160p...` (episode-range in the pack name, files named `01.mp4`…`70.mp4`) matched
  the range's `EP01` as the episode for *every* file. Ranges (`EP01-70`, `E01-E24`) are now
  recognised as pack markers: per-file numbers drive episode detection, and the range still
  anchors the show-name split
- **CLI batch episode detection**: `ud-local download` now runs the same batch episode analysis
  as the GUI (previously CLI multi-file batches fell back to single-file heuristics)

### 🧹 Not Ported (Colab-specific)

- v6.1 per-download ipywidget progress bars (local already has rich/GUI progress)
- v6.3 opt-in Drive mover thread (local disk moves are fast; no FUSE bottleneck)

## v3.0.0 (2026-07-05)

**Theme: Full Feature Parity with Colab v6.0**

### ✨ New Features

- **TorBox Debrid Support** - TorBox as a full alternative to Real-Debrid
  - New Debrid selector (None / Real-Debrid / TorBox) in Settings (GUI) and `--debrid` CLI flag
  - Magnet links routed through TorBox's torrents API with per-file download support
  - Premium file hosts (35+, MediaFire/1fichier/Rapidgator/etc.) routed through TorBox Web Downloads
  - MEGA links tried via TorBox first, falling back to `megadl` if TorBox fails
- **Real-Debrid Magnet File Selection** - Choose individual files from a torrent before downloading
  - Resolved files appear as removable rows in the queue so unwanted files can be dropped first
- **FShare VIP Support** - Download from fshare.vn with a VIP account
  - Single file and folder links; folder files list instantly, download links resolve at Start Download
  - Persistent session caching (logs in once and reuses across a batch)
- **OK.ru Support** - Downloads via yt-dlp's native Odnoklassniki extractor
- **Year Field** - New Year input appends `(YYYY)` to the destination folder name (file names unchanged)
- **Queue Sort** - "Sort A-Z/Z-A" button in the GUI queue to sort resolved links alphabetically
- **Shared Download Pipeline** - New `ud_local/pipeline.py` centralises download orchestration so the CLI and GUI no longer run divergent copies of the same logic

### 🔍 Episode Detection Improvements

- **NNxNN Format** - Detects `01x05`, `1x03`, `02x15` season×episode naming (single-file and batch)
- **Version Suffix** - `S01E01v2` fansub re-releases now correctly detected as S01E01
- **Season 00 → Specials** - `S00Exx` episodes now go into a `Specials` folder, matching Plex/media server conventions
- **4-Digit Space-Separated Episodes** - Space-separated patterns now support 4-digit episode numbers (e.g. `Show 0724 [Tag]`)
- **Part-Suffix Fix** - `(Part 1)` on an already-unique `SxxExx` filename no longer incorrectly appends `-pt1`
- Episode/season/show-name parsing extracted into a pure `detect_episode_info()` function for direct testability

### 🐛 Bug Fixes & Reliability

- **Honest Download Status** - Downloads use a `DUPLICATE_SKIP` sentinel so files already present at the destination are marked "skipped" instead of silently re-attempted or misreported as failed
- **Hostname-Based URL Routing** - Link routing compares parsed hostnames instead of substring matching, so `evil.com/?x=mega.nz` can no longer masquerade as a supported host
- **Renamed-File Recovery** - `download_with_aria2` now recovers files aria2 saved under a different name (common with URL-encoded filenames) instead of treating the download as failed
- **RD Magnet Rate Limiting** - Adaptive pacing and exponential backoff when Real-Debrid returns `too_many_requests`
- **Resume Includes In-Progress Tasks** - Tasks with `downloading` status (active when the app closed) are now included on resume, not just `pending`/`failed`
- **MEGA Folder/File Links** - `mega.nz/folder/.../file/...` URLs are auto-converted to folder-only URLs for `megadl` compatibility, with post-download validation to catch silent no-op downloads

### ⚡ Performance

- **Single-Pass Archive Extraction** - Archives are extracted with one `unrar`/`7z` invocation instead of one process per file (per-file extraction re-decompressed solid RAR archives from the start each time)
- **Concurrent Link Resolution** - Independent resolvers (Gofile, Pixeldrain, and MediaFire/1fichier when no debrid service is active) run in a thread pool during Resolve Links
- **Large File Transfer Progress** - `move_with_progress` shows periodic progress for large cross-disk moves instead of blocking silently

### 🔒 Security

- **No Plaintext Tokens on Disk** - `session.json` no longer stores Gofile/RD/TorBox tokens. Tokens are always re-read from `.env`/environment variables on resume

### 🧹 Maintainability

- `DownloadTask.retry_count` (unused) removed
- `RD_SUPPORTED_HOSTS` renamed to `DEBRID_SUPPORTED_HOSTS`, shared by both RD and TorBox routing

## v2.0.0 (2026-02-03)

**Theme: Feature Parity with Colab v5.0**

### ✨ New Features

- **Quick Download Button** - Download immediately without queue preview
  - Bypass the resolve → queue → start flow for minimal friction
  - Uses batch episode detection automatically
- **Category Override** - Force Movie or Series classification
  - "Auto": Detect from filename (default)
  - "Movie": Force as movie regardless of episode patterns
  - "Series": Force as series (uses S01E01 if no episode found)
- **Anime Mode Toggle** - Switch between Movies/TV and Anime folder structures
  - Movies/TV: Uses "TV Shows" and "Movies" folders
  - Anime: Uses "Anime Series" and "Anime Movies" folders
- **Auto-Organize Toggle** - Enable/disable smart file organization
  - When disabled, files go to "Downloads" folder without renaming
- **Archive.org Support** - Download from Internet Archive
  - `/details/` pages use yt-dlp for stream selection
  - `/download/` direct links use aria2 for parallel downloads
- **Settings Persistence** - Category, media type, and paths saved to settings.json
  - Settings survive restarts and session changes
- **Configurable Paths** - Custom directories for TV, Movies, Anime, YouTube, Downloads

### 🔍 Episode Detection Improvements

- **Batch Episode Detection** - Analyzes all files together to find episode patterns
  - Identifies varying numbers (e.g., `[01]`, `[02]`) vs constants (e.g., `[1080P]`)
  - Much more reliable than single-file heuristics
- **Fansub Bracket Pattern** - Detects `[01]`, `[02]` style episode numbers
  - Skips resolution and codec tags like `[1080P]`, `[HEVC-10b]`
- **International Episode Patterns**
  - Japanese: 第1085話 (supports 4-digit episodes)
  - Portuguese: Episodio X
  - Korean: X화

- **Underscore-Dash Format** - Detects `_-_01_` and `- 1042` patterns
- **Space-Separated Format** - Detects `Show 01 Title` patterns
- **Part X Exclusion** - "Part 2" no longer falsely detected as episode
- **Dynamic Episode Padding** - E01 for <100, E001 for 100-999, E1042 for 1000+

### 💻 CLI Improvements

- New `-c, --category-override` option (auto/movie/series)
- New `-m, --media-type` option (movies-tv/anime)
- New `--no-organize` flag to disable auto-organization
- New `-q, --quick` flag for quick download mode

### 🏠 Session & State

- Session version updated to 2.0
- Subtitle language selection now persists across sessions
- Settings stored in `settings.json` with hot-reload support

---

## v1.0.0 (2025-12-XX)

**Initial Release**

### Features
- Multi-source downloads: Gofile, Pixeldrain, Mega.nz, YouTube, Twitch, Vimeo
- 35+ premium hosts via Real-Debrid integration
- Parallel downloads with aria2 (up to 5 concurrent)
- Session resume for interrupted downloads
- Smart media sorting with Plex-compatible folder structure
- Archive extraction with space-efficient per-file processing
- GUI and CLI interfaces
- Download history and session management
