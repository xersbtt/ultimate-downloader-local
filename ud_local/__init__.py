"""Ultimate Downloader Local package."""
from .models import (
    DownloadTask, load_session, save_session, clear_session, session_exists,
    task_from_dict, SEQUENTIAL_LINK_TYPES, DUPLICATE_SKIP,
)
from .config import DOWNLOAD_BASE, TEMP_DIR, get_token

__version__ = "3.1.0"
__all__ = [
    "DownloadTask",
    "load_session",
    "save_session",
    "clear_session",
    "session_exists",
    "task_from_dict",
    "SEQUENTIAL_LINK_TYPES",
    "DUPLICATE_SKIP",
    "DOWNLOAD_BASE",
    "TEMP_DIR",
    "get_token",
]
