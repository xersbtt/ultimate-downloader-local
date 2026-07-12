# Ultimate Downloader Local

A command-line tool for downloading media from multiple sources directly to your PC with automatic Plex-friendly organization.

**Local port of [Ultimate Downloader Colab](https://github.com/xersbtt/ultimate-downloader-colab) — now at feature parity with Colab v6.3!**

## ✨ Features

### Core Downloads
- **Multi-Source Downloads**: Gofile, Pixeldrain, Mega.nz, YouTube, Twitch, Vimeo, OK.ru, Archive.org, and more
- **Debrid Services**: Real-Debrid or TorBox for 35+ premium hosts (MediaFire, 1fichier, Rapidgator, etc.) and magnet links
- **Magnet File Selection**: Pick individual files from a torrent before downloading (RD and TorBox)
- **TorBox Share Links**: Paste `torbox.app/download?id=...` folder links or `tb-cdn.io` CDN links directly; cached items download in parallel
- **FShare VIP**: Download from fshare.vn with a VIP account (single files and folders)
- **Parallel Downloads**: Up to 5 concurrent downloads with aria2
- **Session Resume**: Automatically resume interrupted downloads, including ones that were active when the app closed
- **Stop & Auto Retry**: 🛑 Stop button (GUI) / Ctrl+C (CLI) stops cleanly with the session saved; optional Auto Retry re-runs failed items up to N extra passes
- **Quick Download**: One-click download without queue preview (GUI)
- **No Plaintext Tokens**: API tokens are never written to session.json — always re-read from `.env`/environment on resume

### TMDB Metadata Matching (optional)
- Filenames matched against TMDB at resolve time for canonical names, years, and Plex folder naming
- **Absolute-episode mapping**: `One Piece - 1085` → the correct `SxxEyy` via TMDB per-season episode counts
- Romaji anime titles matched via TMDB alternative titles
- Manual **Fix Match** in the GUI queue (TMDB URL, `tv:12345`/`movie:12345`, or title search); corrections persist across stop/resume
- Set `TMDB_API_KEY` in `.env` to enable; without a key behaviour is pure filename parsing

### Smart Organization
- **Plex-Compatible Folders**: TV Shows, Movies, Anime Series, Anime Movies, with a `Specials` folder for `S00`
- **Category Override**: Force Movie or Series classification regardless of filename
- **Anime Mode**: Toggle between Movies/TV and Anime folder structures
- **Auto-Organize Toggle**: Disable smart sorting when needed
- **Year Field**: Append `(YYYY)` to the destination folder name
- **Archive Extraction**: RAR, ZIP, 7Z in a single extraction pass (no more re-decompressing solid archives per file)

### Episode Detection (v3.0)
- **Batch Analysis**: Analyzes files together to detect episode patterns, including `NNxNN` (e.g. `01x05`)
- **Fansub Brackets**: `[01]`, `[02]` style (skips resolution tags)
- **International**: 第1085話 (Japanese, 4-digit), Episodio X, X화 (Korean)
- **Version Suffixes**: `S01E01v2` fansub re-releases
- **Smart Filters**: Ignores "Part 2" (movie sequel) except when it genuinely splits an episode, years, resolutions

## 📦 Prerequisites

### Required Tools

| Tool | Install Command | Purpose |
|------|-----------------|---------|
| **aria2** | `winget install aria2.aria2` | Multi-connection HTTP downloads |
| **ffmpeg** | `winget install ffmpeg` | Video merging for YouTube |
| **7-Zip** | `winget install 7zip.7zip` | Archive extraction |

Optional:
- **megatools** - For Mega.nz downloads (https://megatools.megous.com/)

## 🚀 Quick Start

### 1. Install Dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure (Optional)

Copy `.env.example` to `.env` and set your tokens:

```env
UD_DOWNLOAD_BASE=E:\Downloads\Media
GOFILE_TOKEN=your_gofile_token
RD_TOKEN=your_realdebrid_token
TB_TOKEN=your_torbox_token
FSHARE_EMAIL=your_fshare_email
FSHARE_PASSWORD=your_fshare_password
TMDB_API_KEY=your_tmdb_api_key
```

### 3. Download!

```bash
# Single URL
python main.py "https://youtube.com/watch?v=dQw4w9WgXcQ"

# Multiple URLs
python main.py "https://gofile.io/d/xxx" "https://pixeldrain.com/u/yyy"

# From file with anime organization
python main.py download -f links.txt -m anime

# Force as movie (ignore episode-like numbers)
python main.py download -c movie "https://example.com/Dragon.Ball.1.mkv"

# Magnet link via TorBox
python main.py download --debrid tb "magnet:?xt=urn:btih:..."

# Premium host via Real-Debrid, with a year appended to the folder
python main.py download --debrid rd --year 2010 "https://rapidgator.net/file/xxx"

# GUI Mode
python main.py gui
```

## 📋 Commands

```bash
python main.py download [URLs]     # Download URLs
python main.py gui                 # Launch GUI
python main.py resume              # Resume previous session
python main.py history             # Show download history
python main.py config              # Show current configuration
```

### Download Options

| Option | Description |
|--------|-------------|
| `-f, --file FILE` | Read URLs from file |
| `-s, --show-name NAME` | Override show name for TV organization |
| `-p, --parallel N` | Max concurrent downloads (default: 3) |
| `-c, --category-override` | Force category: `auto`, `movie`, `series` (persists in settings.json) |
| `-m, --media-type` | Folder type: `movies-tv`, `anime` (persists in settings.json) |
| `--no-organize` | Disable auto-organization (persists in settings.json) |
| `--year YYYY` | Append a year to the destination folder name (persists in settings.json) |
| `--debrid` | Debrid service for magnets/premium hosts: `none`, `rd`, `tb` (default: `none`) |
| `--rd-token`, `--torbox-token` | Real-Debrid / TorBox API token (or set `RD_TOKEN`/`TB_TOKEN` in `.env`) |
| `--fshare-email`, `--fshare-password` | FShare VIP credentials (or set `FSHARE_EMAIL`/`FSHARE_PASSWORD` in `.env`) |
| `--tmdb-key` | TMDB API key for metadata matching (or set `TMDB_API_KEY` in `.env`) |
| `--auto-retry N` | Auto re-run failed downloads up to N extra passes (default: 0 = off) |
| `-q, --quick` | Quick download (CLI always downloads immediately; accepted for compatibility) |
| `--playlist RANGE` | YouTube playlist range (e.g., `1,3,5-10`) |
| `--subs-only` | Download subtitles only |
| `--subtitles LANGS` | Subtitle languages (e.g., `en,vi,ja`) |

## 📁 Output Structure

```
E:\Downloads\Media\
├── TV Shows/
│   └── Show Name/
│       ├── Season 01/
│       │   ├── Show Name - S01E01.mkv
│       │   └── Show Name - S01E02.mkv
│       └── Specials/          # S00Exx episodes
│           └── Show Name - S00E01.mkv
├── Movies/
│   └── Movie Name (2024)/
│       └── Movie Name (2024).mkv
├── Anime Series/
│   └── One Piece/
│       └── Season 01/
│           └── One Piece - S01E1085.mkv
├── Anime Movies/
├── YouTube/
├── Downloads/          # When auto-organize is off
└── Ultimate Downloader/
    ├── session.json
    ├── settings.json   # Persistent settings
    └── history.json
```

## 🎬 Episode Detection

Recognized patterns (in priority order):
- `S01E05`, `S01E05v2` → Season 01, Episode 05 (fansub version suffixes ignored)
- `01x05` → Season 01, Episode 05 (`NNxNN` format)
- `[01]`, `[02]` → Fansub bracket format
- `EP01`, `Episode 1`, `Episodio 5` → Season 01, Episode N
- `第1085話`, `第5集` (Japanese/Chinese) → Season 01, Episode N
- `5화` (Korean) → Season 01, Episode 05
- `_-_01_`, `- 1042` → Underscore-dash format
- `S00E03` → Routed to a `Specials` folder instead of `Season 00`

**Batch Detection**: When downloading multiple files, patterns are analyzed together to find varying numbers (episodes) vs constants (resolution/codec) — this is what correctly handles `NNxNN` batches.

## 📜 License

MIT License
