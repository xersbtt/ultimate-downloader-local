"""
Ultimate Downloader Local - Data Models
"""
import json
import os
from dataclasses import dataclass, field, asdict, fields
from datetime import datetime
from typing import Optional, List, Dict, Any
from uuid import uuid4

from .config import SESSION_FILE, HISTORY_FILE, SETTINGS_FILE, DEFAULT_SETTINGS


@dataclass
class DownloadTask:
    """Represents a single download task.

    link_type values in use: gofile, pixeldrain, direct, youtube, mega, rd, tb,
    tb_host, magnet, magnet_file, tb_magnet_file, fshare, transfer, archive,
    mediafire, 1fichier.
    """
    url: str  # Direct download URL (may be resolved API URL)
    filename: str
    source: str
    link_type: str
    id: str = field(default_factory=lambda: str(uuid4()))  # Unique ID for tracking
    status: str = "pending"  # pending, downloading, done, failed, skipped
    error: Optional[str] = None
    cookie: Optional[str] = None
    original_url: Optional[str] = None  # Original user-provided URL (for re-resolving on resume)
    tmdb_override: Optional[dict] = None  # Manual TMDB correction (persisted); {'cleared': True} forces regex


_TASK_FIELDS = {f.name for f in fields(DownloadTask)}

# Link types with dedicated sequential processors. Every other link type (gofile,
# pixeldrain, direct, rd, tb, fshare, mediafire, 1fichier, ...) downloads through
# the parallel aria2 pool - partitioning by exclusion so new resolver types are
# never silently dropped.
SEQUENTIAL_LINK_TYPES = {'youtube', 'mega', 'magnet', 'magnet_file', 'tb_magnet_file'}

# Sentinel returned by download_with_aria2 when the file already exists at the
# destination (a skip, not a failure). Callers must check `is DUPLICATE_SKIP`
# before treating a falsy result as failed, so resume doesn't retry forever.
DUPLICATE_SKIP = "__duplicate_skip__"


def task_from_dict(data: Dict[str, Any]) -> DownloadTask:
    """Build a DownloadTask from a session dict, ignoring unknown keys from older versions."""
    return DownloadTask(**{k: v for k, v in data.items() if k in _TASK_FIELDS})


# --- SETTINGS MANAGEMENT ---
def load_settings() -> Dict[str, Any]:
    """Load settings from disk, returning defaults if not found."""
    try:
        if SETTINGS_FILE.exists():
            with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
                stored = json.load(f)
                # Merge with defaults (in case new settings were added)
                settings = DEFAULT_SETTINGS.copy()
                settings.update(stored)
                return settings
    except Exception as e:
        print(f"⚠️ Could not load settings: {e}")
    return DEFAULT_SETTINGS.copy()


def save_settings(settings: Dict[str, Any]):
    """Persist settings to disk."""
    try:
        with open(SETTINGS_FILE, 'w', encoding='utf-8') as f:
            json.dump(settings, f, indent=2)
    except Exception as e:
        print(f"⚠️ Could not save settings: {e}")


def get_setting(key: str, default: Any = None) -> Any:
    """Get a single setting value."""
    settings = load_settings()
    return settings.get(key, default)


def set_setting(key: str, value: Any):
    """Set a single setting value and save."""
    settings = load_settings()
    settings[key] = value
    save_settings(settings)


# --- SESSION MANAGEMENT ---
def load_session() -> Optional[Dict[str, Any]]:
    """Load previous session from disk if it exists."""
    try:
        if SESSION_FILE.exists():
            with open(SESSION_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception as e:
        print(f"⚠️ Could not load session: {e}")
    return None


def save_session(
    tasks: List[DownloadTask],
    gofile_token: str = "",
    rd_token: str = "",
    show_name: str = "",
    playlist_range: str = "",
    yt_success: int = 0,
    yt_fail: int = 0,
    subtitle_langs: Optional[List[str]] = None,
    media_type: str = "Movies/TV",
    category_override: str = "Auto",
    year: str = "",
    tb_token: str = ""
):
    """Persist current download state to disk.

    API tokens are never written to disk (security) - they are re-read from
    the environment/widgets on resume. The gofile_token/rd_token/tb_token
    parameters are accepted for call-site compatibility but ignored on write.
    """
    try:
        session = {
            "version": "3.0",
            "started_at": datetime.now().isoformat(),
            "gofile_token": "",
            "rd_token": "",
            "tb_token": "",
            "show_name_override": show_name,
            "year": year,
            "playlist_range": playlist_range,
            "yt_success": yt_success,
            "yt_fail": yt_fail,
            "subtitle_langs": subtitle_langs or ['en', 'vi'],
            "media_type": media_type,
            "category_override": category_override,
            "tasks": [asdict(t) for t in tasks]
        }
        with open(SESSION_FILE, 'w', encoding='utf-8') as f:
            json.dump(session, f, indent=2)
    except Exception as e:
        print(f"⚠️ Could not save session: {e}")


def clear_session():
    """Delete session file after successful completion."""
    try:
        if SESSION_FILE.exists():
            os.remove(SESSION_FILE)
    except Exception:
        pass


def session_exists() -> bool:
    """Check if a resumable session exists."""
    return SESSION_FILE.exists()


# --- DOWNLOAD HISTORY ---
def log_download(filename: str, source: str, size_mb: float, destination: str, status: str = "success"):
    """Append download to persistent history log."""
    try:
        history = []
        if HISTORY_FILE.exists():
            with open(HISTORY_FILE, 'r', encoding='utf-8') as f:
                history = json.load(f)
        
        entry = {
            "timestamp": datetime.now().isoformat(),
            "filename": filename,
            "source": source,
            "size_mb": round(size_mb, 2),
            "destination": str(destination),
            "status": status
        }
        history.insert(0, entry)  # Newest first
        history = history[:500]   # Keep last 500 entries
        
        with open(HISTORY_FILE, 'w', encoding='utf-8') as f:
            json.dump(history, f, indent=2)
    except Exception:
        pass  # Silent fail for logging


def get_history(limit: int = 10) -> List[Dict[str, Any]]:
    """Get recent download history."""
    try:
        if HISTORY_FILE.exists():
            with open(HISTORY_FILE, 'r', encoding='utf-8') as f:
                history = json.load(f)
                return history[:limit]
    except Exception:
        pass
    return []


def clear_history():
    """Delete history file."""
    try:
        if HISTORY_FILE.exists():
            os.remove(HISTORY_FILE)
    except Exception:
        pass


def clear_yt_archive():
    """Delete YouTube archive file."""
    from .config import YT_ARCHIVE_FILE
    try:
        if YT_ARCHIVE_FILE.exists():
            os.remove(YT_ARCHIVE_FILE)
    except Exception:
        pass
