"""
Ultimate Downloader Local - Configuration
"""
import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env file if it exists
load_dotenv()

# --- PATHS ---
TEMP_DIR = Path(os.getenv("UD_TEMP_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "ud_local")))
DOWNLOAD_BASE = Path(os.getenv("UD_DOWNLOAD_BASE", r"E:\Downloads\Media"))

# Category directories (configurable via environment, relative or absolute)
TV_PATH = os.getenv("UD_TV_PATH", "TV Shows")
MOVIE_PATH = os.getenv("UD_MOVIE_PATH", "Movies")
YOUTUBE_PATH = os.getenv("UD_YOUTUBE_PATH", "YouTube")  # Also used for misc
ANIME_SERIES_PATH = os.getenv("UD_ANIME_SERIES_PATH", "Anime Series")
ANIME_MOVIE_PATH = os.getenv("UD_ANIME_MOVIE_PATH", "Anime Movies")
DOWNLOADS_PATH = os.getenv("UD_DOWNLOADS_PATH", "Downloads")  # For files when auto-organize is off

# Resolve full paths (if relative, under DOWNLOAD_BASE)
def get_category_path(category_path: str) -> Path:
    """Get full path for a category, handling relative/absolute paths."""
    p = Path(category_path)
    if p.is_absolute():
        return p
    return DOWNLOAD_BASE / p

TV_FULL_PATH = get_category_path(TV_PATH)
MOVIE_FULL_PATH = get_category_path(MOVIE_PATH)
YOUTUBE_FULL_PATH = get_category_path(YOUTUBE_PATH)
ANIME_SERIES_FULL_PATH = get_category_path(ANIME_SERIES_PATH)
ANIME_MOVIE_FULL_PATH = get_category_path(ANIME_MOVIE_PATH)
DOWNLOADS_FULL_PATH = get_category_path(DOWNLOADS_PATH)

CONFIG_DIR = DOWNLOAD_BASE / "Ultimate Downloader"

# Ensure directories exist
TEMP_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_DIR.mkdir(parents=True, exist_ok=True)

# --- SESSION AND SETTINGS FILES ---
SESSION_FILE = CONFIG_DIR / "session.json"
HISTORY_FILE = CONFIG_DIR / "history.json"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
YT_ARCHIVE_FILE = CONFIG_DIR / "yt_history.txt"
COOKIES_FILE = CONFIG_DIR / "cookies.txt"  # YouTube cookies for Premium/auth
FSHARE_COOKIES_FILE = CONFIG_DIR / "fshare_cookies.json"
TMDB_CACHE_FILE = CONFIG_DIR / "tmdb_cache.json"

# --- FILE HANDLING ---
MIN_FILE_SIZE_MB = 10
KEEP_EXTENSIONS = {'.srt', '.ass', '.sub', '.vtt'}
MAX_CONCURRENT_DEFAULT = 3

# --- MISC CONSTANTS ---
REQUEST_TIMEOUT = 30
GOFILE_WEBSITE_TOKEN = "4fd6sg89d7s6"  # Website token for Gofile API - update if authentication fails
TORBOX_API_BASE = "https://api.torbox.app/v1/api"
TMDB_API_BASE = "https://api.themoviedb.org/3"  # TMDB v3 API (metadata matching)
TMDB_MATCH_THRESHOLD = 0.60  # Minimum title similarity to accept a search result
TMDB_QUERY_CACHE_MAX = 500   # Persistent query cache cap (oldest dropped first)
TMDB_CLEARED = {'cleared': True}  # DownloadTask.tmdb_override value meaning "force regex, no TMDB"
KNOWN_RESOLUTIONS = {360, 480, 540, 720, 1080, 1440, 2160, 4320}
YEAR_RANGE = range(1900, 2100)
STREAMING_HOSTS = ('youtube.com', 'youtu.be', 'vimeo.com', 'twitch.tv', 'ok.ru')

# --- API TOKENS (from environment) ---
def get_token(key: str, default: str = "") -> str:
    """Get API token from environment variable."""
    return os.getenv(key, default)

# --- DEBRID (REAL-DEBRID / TORBOX) SUPPORTED HOSTS ---
DEBRID_SUPPORTED_HOSTS = {
    '1fichier.com', '4shared.com', 'alfafile.net', 'clicknupload.org', 'ddownload.com',
    'dailymotion.com', 'dropbox.com', 'filefactory.com', 'hexupload.net', 'hitfile.net',
    'k2s.cc', 'keep2share.cc', 'mediafire.com', 'mega.nz', 'mixdrop.co', 'nitroflare.com',
    'oboom.com', 'rapidgator.net', 'redtube.com', 'scribd.com', 'sendspace.com',
    'solidfiles.com', 'soundcloud.com', 'streamtape.com', 'turbobit.net', 'ulozto.net',
    'upload.ee', 'uploaded.net', 'uptobox.com', 'userscloud.com', 'vidoza.net',
    'vimeo.com', 'wetransfer.com', 'wipfiles.net', 'worldbytez.com', 'youporn.com',
}

# --- ARCHIVE.ORG DOMAINS ---
ARCHIVE_ORG_DOMAINS = {'archive.org', 'web.archive.org'}

# --- SUBTITLE LANGUAGES ---
DEFAULT_SUBTITLE_LANGS = ['en', 'vi']
AVAILABLE_SUBTITLE_LANGS = {
    'en': 'English', 'vi': 'Vietnamese', 'zh': 'Chinese', 'ja': 'Japanese',
    'ko': 'Korean', 'th': 'Thai', 'id': 'Indonesian', 'es': 'Spanish',
    'fr': 'French', 'de': 'German', 'pt': 'Portuguese', 'ru': 'Russian'
}

# --- DEFAULT SETTINGS ---
DEFAULT_SETTINGS = {
    "auto_organize": True,
    "media_type": "Movies/TV",  # or "Anime"
    "category_override": "Auto",  # "Auto", "Movie", or "Series"
    "subtitle_langs": DEFAULT_SUBTITLE_LANGS,
    "tv_path": TV_PATH,
    "movie_path": MOVIE_PATH,
    "youtube_path": YOUTUBE_PATH,
    "anime_series_path": ANIME_SERIES_PATH,
    "anime_movie_path": ANIME_MOVIE_PATH,
    "downloads_path": DOWNLOADS_PATH,
    "year": "",
    "debrid_service": "None",  # "None", "Real-Debrid", or "TorBox"
    "tmdb_enabled": True,  # TMDB matching active when this is on AND TMDB_API_KEY is set
    "auto_retry": "",  # "" = off; "N" = auto re-run failed batches up to N extra passes
}
