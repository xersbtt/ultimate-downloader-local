"""
Ultimate Downloader Local - Download Engines
"""
import os
import re
import subprocess
import time
import requests
from pathlib import Path
from typing import Optional, Tuple, Dict, Any, Union, List
from threading import Lock
from concurrent.futures import ThreadPoolExecutor, as_completed
from uuid import uuid4

from rich.console import Console
from rich.progress import Progress, SpinnerColumn, BarColumn, TextColumn, DownloadColumn, TransferSpeedColumn, TimeRemainingColumn

from .cancellation import cancel_requested, register_proc, unregister_proc
from .config import TEMP_DIR, YT_ARCHIVE_FILE, DEFAULT_SUBTITLE_LANGS, TORBOX_API_BASE
from .models import DownloadTask, save_session, log_download, DUPLICATE_SKIP
from .utils import sanitize_filename, check_duplicate, _strip_size_suffix
from .processors import handle_file_processing
from .resolvers import (
    _reset_progress_bar, _update_torrent_progress, _group_tasks_by_torrent,
    _get_tb_headers, _tb_fetch_item, _tb_progress_pct, _tb_extract_download_url,
    resolve_tb_link, resolve_tb_magnet_files, _TB_REQUESTDL_ID_PARAM,
)

# Thread-safe globals
progress_lock = Lock()
print_lock = Lock()
active_downloads: Dict[str, str] = {}  # task_id -> status string

console = Console()


def find_ffmpeg() -> Optional[str]:
    """Find ffmpeg executable path."""
    import shutil

    # Check if on PATH first
    ffmpeg_path = shutil.which('ffmpeg')
    if ffmpeg_path:
        return ffmpeg_path

    # Common Windows locations
    common_paths = [
        r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files (x86)\ffmpeg\bin\ffmpeg.exe",
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files\Agent\dlls\x64\ffmpeg.exe",  # Common agent location
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg_*\ffmpeg-*\bin\ffmpeg.exe"),
    ]

    for path in common_paths:
        if '*' in path:
            # Handle glob patterns
            import glob
            matches = glob.glob(path)
            if matches:
                return matches[0]
        elif os.path.exists(path):
            return path

    return None


FFMPEG_PATH = find_ffmpeg()


def download_with_aria2(
    url: str,
    filename: str,
    dest_folder: Path,
    cookie: Optional[str] = None,
    task_id: Optional[str] = None,
    progress: Optional[Progress] = None,
    task_progress_id: Optional[int] = None,
    progress_callback: Optional[callable] = None
) -> Union[Path, str, None]:
    """Download file using aria2c with progress tracking.

    Returns the downloaded file's Path, DUPLICATE_SKIP if a file already exists
    at the destination, or None on failure.

    Args:
        progress_callback: Optional callback function(filename, percent, speed_str) for GUI updates
    """
    filename = sanitize_filename(filename)
    if not filename or not filename.strip():
        filename = sanitize_filename(f"download_{int(time.time())}")

    if check_duplicate(filename):
        return DUPLICATE_SKIP

    final_path = dest_folder / filename

    if final_path.exists() and final_path.stat().st_size > 1024 * 1024:
        return final_path

    with print_lock:
        console.print(f"   ⬇️ Downloading: {filename}")

    with progress_lock:
        if task_id:
            active_downloads[task_id] = "starting"

    cmd = [
        'aria2c', url, '-d', str(dest_folder), '-o', filename,
        '-x', '16', '-s', '16', '-k', '1M', '-c',
        '--file-allocation=none', '--user-agent', 'Mozilla/5.0',
        '--connect-timeout=30', '--timeout=60', '--max-tries=3', '--retry-wait=2',
        '--summary-interval=1'  # Update progress every second
    ]
    if cookie:
        cmd.extend(['--header', f'Cookie: accountToken={cookie}'])

    proc_key = task_id or str(uuid4())
    for attempt in range(1, 4):
        if cancel_requested():
            return None
        try:
            dl_start = time.time()
            completed_path: Optional[Path] = None  # Path aria2 itself reported as complete
            process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            )
            register_proc(proc_key, process)
            last_percent = 0
            last_speed = ""
            buffer = ""

            # Read output byte-by-byte to capture \r updates
            while True:
                chunk = process.stdout.read(256)  # Read in small chunks
                if not chunk:
                    break

                try:
                    text = chunk.decode('utf-8', errors='replace')
                except:
                    text = str(chunk)

                buffer += text

                # Process any complete lines (terminated by \n or \r)
                while '\r' in buffer or '\n' in buffer:
                    # Split on either \r or \n
                    split_pos = -1
                    for i, c in enumerate(buffer):
                        if c in '\r\n':
                            split_pos = i
                            break

                    if split_pos == -1:
                        break

                    line = buffer[:split_pos]
                    buffer = buffer[split_pos + 1:]

                    if not line.strip():
                        continue

                    complete_match = re.search(r'Download complete:\s*(\S.*)', line)
                    if complete_match:
                        completed_path = Path(complete_match.group(1).strip())

                    # Try multiple patterns for aria2 progress
                    # Pattern 1: (XX%) in the line
                    match1 = re.search(r'\((\d+)%\)', line)
                    # Pattern 2: DL:XXMiB or DL:XXKiB speed
                    dl_match = re.search(r'DL:(\d+\.?\d*)\s*([KMG]i?B)', line)
                    # Pattern 3: Downloaded/Total - e.g., "1.5MiB/10MiB"
                    size_match = re.search(r'(\d+\.?\d*)\s*([KMG]i?B)/(\d+\.?\d*)\s*([KMG]i?B)', line)

                    try:
                        # Extract percentage
                        if match1:
                            last_percent = int(float(match1.group(1)))
                        elif size_match:
                            # Calculate percentage from downloaded/total
                            def to_bytes(val, unit):
                                val = float(val)
                                if 'G' in unit:
                                    return val * 1024 * 1024 * 1024
                                elif 'M' in unit:
                                    return val * 1024 * 1024
                                elif 'K' in unit:
                                    return val * 1024
                                return val
                            downloaded = to_bytes(size_match.group(1), size_match.group(2))
                            total = to_bytes(size_match.group(3), size_match.group(4))
                            if total > 0:
                                last_percent = int((downloaded / total) * 100)

                        # Extract speed
                        if dl_match:
                            last_speed = f"{dl_match.group(1)}{dl_match.group(2)}/s"

                        # Update progress if we have data
                        if last_percent > 0 or last_speed:
                            with progress_lock:
                                if task_id:
                                    active_downloads[task_id] = f"{last_percent}% ({last_speed})"
                            if progress and task_progress_id is not None:
                                progress.update(task_progress_id, completed=last_percent)
                            # GUI callback
                            if progress_callback:
                                progress_callback(filename, last_percent, last_speed)
                    except Exception:
                        pass

            process.wait()
            unregister_proc(proc_key)
            if cancel_requested():
                return None  # terminated by stop_active_downloads - don't retry
            if process.returncode == 0 and final_path.exists():
                with progress_lock:
                    if task_id:
                        active_downloads[task_id] = "done"
                return final_path
            if process.returncode == 0:
                # aria2 succeeded but saved under a different name (common with URL-encoded names).
                # Most reliable: the path aria2 itself reported as complete.
                if completed_path and completed_path.is_file():
                    with print_lock:
                        console.print(f"      ✓ Found downloaded file: {completed_path.name}")
                    with progress_lock:
                        if task_id:
                            active_downloads[task_id] = "done"
                    return completed_path
                # Fallback: a matching file created by THIS attempt. Files with an .aria2
                # control file belong to another still-running worker - never take those.
                ext = Path(filename).suffix
                for f in os.listdir(dest_folder):
                    candidate = dest_folder / f
                    if not (f.endswith(ext) and candidate.is_file()):
                        continue
                    if Path(str(candidate) + '.aria2').exists():
                        continue  # in-progress download owned by another task
                    if candidate.stat().st_mtime < dl_start:
                        continue  # existed before this attempt started
                    with print_lock:
                        console.print(f"      ✓ Found downloaded file: {f}")
                    with progress_lock:
                        if task_id:
                            active_downloads[task_id] = "done"
                    return candidate
            with print_lock:
                console.print(f"      ⚠️ Retry {attempt}/3 - Download incomplete")
            time.sleep(2**attempt)
        except FileNotFoundError:
            console.print("[red]❌ aria2c not found! Please install aria2.[/red]")
            console.print("   Install: winget install aria2.aria2 OR choco install aria2")
            return None
        except Exception as e:
            unregister_proc(proc_key)
            with print_lock:
                console.print(f"      ❌ Download error (attempt {attempt}/3): {str(e)[:80]}")
            break

    if cancel_requested():
        return None
    with print_lock:
        console.print(f"   ❌ Download failed after 3 attempts")
    with progress_lock:
        if task_id:
            active_downloads[task_id] = "failed"
    return None


def process_youtube_link(
    url: str,
    mode: str = "video",
    subtitle_langs: list = None,
    playlist_items: str = None,
    show_name_override: str = None,
    cookies_file: str = None,
    cookies_browser: str = None,
    progress_callback: Optional[callable] = None
) -> Tuple[int, int, int]:
    """
    Process YouTube link using yt-dlp.
    Returns (success_count, fail_count, total_count).

    Args:
        cookies_file: Path to cookies.txt file (Netscape format)
        cookies_browser: Browser to extract cookies from (chrome, firefox, edge, etc.)
        progress_callback: Optional callback function(filename, percent, speed_str) for GUI updates
    """
    try:
        import yt_dlp
    except ImportError:
        console.print("[red]❌ yt-dlp not installed! Run: pip install yt-dlp[/red]")
        return (0, 1, 1)

    console.print(f"   ▶️ Processing Video: {url}")

    subtitle_langs = subtitle_langs or DEFAULT_SUBTITLE_LANGS
    success_count = 0
    fail_count = 0
    skip_count = 0

    # Refresh PATH on Windows to pick up newly installed tools like Node.js
    if os.name == 'nt':
        import winreg
        def get_reg_path(root, subkey):
            try:
                with winreg.OpenKey(root, subkey) as key:
                    return winreg.QueryValueEx(key, 'Path')[0]
            except Exception:
                return ''
        machine_path = get_reg_path(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment')
        user_path = get_reg_path(winreg.HKEY_CURRENT_USER, r'Environment')
        os.environ['PATH'] = machine_path + ';' + user_path + ';' + os.environ.get('PATH', '')

    ydl_opts = {
        'outtmpl': str(TEMP_DIR / '%(title)s.%(ext)s'),
        'quiet': True, 'no_warnings': True,
        'restrictfilenames': False,
        'ignoreerrors': True,
        'writesubtitles': True,
        'subtitleslangs': [f'{lang}.*' if lang == 'en' else lang for lang in subtitle_langs],
        'subtitlesformat': 'srt',
        'noprogress': False,
        'download_archive': str(YT_ARCHIVE_FILE),
    }

    # Add progress hooks for GUI updates
    if progress_callback:
        def yt_progress_hook(d):
            if d['status'] == 'downloading':
                try:
                    filename = d.get('filename', 'YouTube video')
                    # Extract just filename from path
                    filename = Path(filename).name if filename else 'YouTube video'
                    percent = d.get('_percent_str', '0%').strip().replace('%', '')
                    speed = d.get('_speed_str', '').strip()
                    try:
                        percent_val = int(float(percent))
                    except:
                        percent_val = 0
                    progress_callback(filename, percent_val, speed)
                except Exception:
                    pass
        ydl_opts['progress_hooks'] = [yt_progress_hook]

    # Try to explicitly set JavaScript runtime for YouTube signature solving
    import shutil
    node_path = shutil.which('node')
    if node_path:
        ydl_opts['js_runtimes'] = {'node': {'path': node_path}}

    # Add ffmpeg location if found
    if FFMPEG_PATH:
        ydl_opts['ffmpeg_location'] = os.path.dirname(FFMPEG_PATH)
    else:
        console.print("   [yellow]⚠️ ffmpeg not found - video/audio may not merge[/yellow]")

    # Add cookies - browser extraction is preferred (no file needed)
    if cookies_browser:
        ydl_opts['cookiesfrombrowser'] = (cookies_browser,)
        console.print(f"   🍪 Using cookies from {cookies_browser}")
    elif cookies_file and os.path.exists(cookies_file):
        ydl_opts['cookiefile'] = cookies_file
        console.print(f"   🍪 Using cookies file")

    if playlist_items:
        ydl_opts['playlist_items'] = playlist_items
        console.print(f"   🎯 Playlist filter: {playlist_items}")

    if mode == "video":
        # Use a more flexible format selector that handles edge cases
        # Priority: best video+audio combo, then any combined format, then best available
        ydl_opts['format'] = 'bestvideo*+bestaudio/best'
        ydl_opts['merge_output_format'] = 'mkv'
        # Prefer higher quality, h264 codec for compatibility
        ydl_opts['format_sort'] = ['res:2160', 'vcodec:h264', 'acodec:aac']
        # Ensure FFmpeg post-processor runs to merge
        ydl_opts['postprocessors'] = [{
            'key': 'FFmpegVideoConvertor',
            'preferedformat': 'mkv',
        }]
    else:
        ydl_opts['skip_download'] = True

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            try:
                info = ydl.extract_info(url, download=False)
            except Exception as e:
                console.print(f"   [red]❌ YouTube Error: {str(e)[:100]}[/red]")
                return (0, 1, 1)

            if not info:
                return (0, 1, 1)

            if 'entries' in info:
                raw_entries = list(info['entries'])
                entries = [e for e in raw_entries if e is not None]
                none_count = len(raw_entries) - len(entries)
                if none_count > 0:
                    console.print(f"   ⚠️ {none_count} videos unavailable in playlist")
                    fail_count += none_count
            else:
                entries = [info]

            total_items = len(entries)
            console.print(f"   📜 Processing {total_items} item(s)...")

            for i, entry in enumerate(entries, 1):
                if not entry:
                    fail_count += 1
                    continue

                video_url = entry.get('webpage_url') or entry.get('url') or entry.get('id')
                if not video_url:
                    console.print(f"      [{i}/{total_items}] ⚠️ Skipped: No valid URL found")
                    fail_count += 1
                    continue

                if 'formats' not in entry and 'id' in entry:
                    try:
                        entry = ydl.extract_info(video_url, download=False) or entry
                    except Exception:
                        pass

                title = entry.get('title', 'Unknown')
                ext = 'mkv' if mode == "video" else 'srt'
                temp_filename = f"{title}.{ext}"

                if check_duplicate(temp_filename, source="youtube", playlist_index=i):
                    skip_count += 1
                    continue

                console.print(f"      [{i}/{total_items}] Downloading: {title}")

                try:
                    before = set(os.listdir(TEMP_DIR))
                    ydl.download([entry.get('webpage_url', entry.get('url'))])
                    after = set(os.listdir(TEMP_DIR))
                    new_files = list(after - before)

                    if not new_files:
                        fail_count += 1
                        continue
                    for f in new_files:
                        if f.endswith(('.part', '.ytdl')):
                            continue
                        handle_file_processing(
                            TEMP_DIR / f,
                            source="youtube",
                            show_name_override=show_name_override,
                            playlist_index=i
                        )
                    success_count += 1
                except Exception as e:
                    console.print(f"      [red]❌ Failed to download {title}: {str(e)[:80]}[/red]")
                    fail_count += 1
    except Exception as e:
        console.print(f"   [red]❌ YouTube processing failed: {str(e)[:100]}[/red]")
        return (success_count, fail_count + 1, success_count + fail_count + skip_count + 1)

    total = success_count + fail_count + skip_count
    return (success_count, fail_count, total)


def process_mega_link(url: str) -> bool:
    """Process Mega.nz link using megatools. Returns True on success, False on failure."""
    console.print(f"   ☁️ Processing Mega: {url}")

    # megadl can't handle /folder/.../file/... URLs - strip /file/ID to download the entire folder
    dl_url = url
    folder_file_match = re.match(r'(https?://mega\.nz/folder/[^/]+#[^/]+)/file/.+', url)
    if folder_file_match:
        dl_url = folder_file_match.group(1)
        console.print(f"   📦 Folder/file link detected — downloading entire folder")

    cmd = ['megadl', '--path', str(TEMP_DIR), dl_url]

    # Snapshot files before download to detect silent failures (megadl can exit 0
    # for unsupported folder/file URLs without downloading anything)
    try:
        files_before = set(os.listdir(TEMP_DIR))
    except Exception:
        files_before = set()

    try:
        process = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, universal_newlines=True
        )
        proc_key = f"mega_{str(uuid4())[:8]}"
        register_proc(proc_key, process)

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
            TransferSpeedColumn(),
            console=console
        ) as progress:
            task = progress.add_task("Mega Download", total=100)

            for line in process.stdout:
                match = re.search(r'(\d+\.\d+)%', line)
                if match:
                    try:
                        val = float(match.group(1))
                        progress.update(task, completed=val)
                    except Exception:
                        pass

            process.wait()
            unregister_proc(proc_key)

        if cancel_requested():
            console.print("   🛑 Mega download cancelled")
            return False
        if process.returncode == 0:
            # Verify files were actually downloaded
            try:
                files_after = set(os.listdir(TEMP_DIR))
            except Exception:
                files_after = set()
            new_files = files_after - files_before
            if new_files:
                console.print("   ✅ Mega Download Complete")
                for f in new_files:
                    if not f.startswith('.'):
                        handle_file_processing(TEMP_DIR / f, source="mega")
                return True
            else:
                console.print("   [red]❌ Mega: megadl exited OK but no files were downloaded[/red]")
                console.print("   💡 Tip: Folder/file links may not be supported by megadl. Try using Real-Debrid or TorBox.")
        else:
            console.print(f"   [red]❌ Mega Error (Code {process.returncode})[/red]")
    except FileNotFoundError:
        console.print("[red]❌ megatools not found! Install from https://megatools.megous.com/[/red]")
    except Exception as e:
        console.print(f"   [red]❌ Mega Execution Error: {e}[/red]")

    return False


def process_rd_link(link: str, key: str) -> bool:
    """Download an RD link or magnet. Returns True on success (or duplicate skip),
    False on any error/timeout/failed download so the caller can mark it for retry."""
    h = {"Authorization": f"Bearer {key}"}
    if "magnet:?" in link:
        console.print("   🧲 Resolving Magnet...")
        try:
            r = requests.post(
                "https://api.real-debrid.com/rest/1.0/torrents/addMagnet",
                data={"magnet": link}, headers=h, timeout=30
            ).json()
            if 'error' in r:
                console.print(f"   [red]❌ RD Magnet Error: {r.get('error', 'Unknown')} - Check token or magnet validity[/red]")
                return False
            requests.post(
                f"https://api.real-debrid.com/rest/1.0/torrents/selectFiles/{r['id']}",
                data={"files": "all"}, headers=h, timeout=30
            )

            for poll_count in range(60):  # 2 minutes max (60 * 2s)
                if cancel_requested():
                    return False
                i = requests.get(
                    f"https://api.real-debrid.com/rest/1.0/torrents/info/{r['id']}",
                    headers=h, timeout=30
                ).json()

                progress_pct = i.get('progress', 0)
                status = i.get('status', 'unknown')
                _update_torrent_progress("RD", status, progress_pct,
                                         state_labels={'waiting_files_selection': 'Selecting files...'})

                if status == 'downloaded':
                    console.print(f"   ✅ Torrent cached - {len(i.get('links', []))} file(s)")
                    all_ok = True
                    for idx, l in enumerate(i['links'], 1):
                        console.print(f"   📥 Downloading file {idx}/{len(i['links'])}...")
                        if not process_rd_link(l, key):
                            all_ok = False  # One failed file fails the magnet; retry re-skips the done ones
                    return all_ok
                time.sleep(2)

            console.print("   [red]❌ RD Timeout - Torrent took too long to cache (2 min limit)[/red]")
        except Exception as e:
            console.print(f"   [red]❌ RD Magnet Error: {str(e)[:80]}[/red]")
        finally:
            _reset_progress_bar()
        return False

    # Regular RD link (unrestrict and download)
    try:
        d = requests.post(
            "https://api.real-debrid.com/rest/1.0/unrestrict/link",
            data={"link": link}, headers=h, timeout=30
        ).json()
        if 'error' in d:
            console.print(f"   [red]❌ RD Unrestrict Error: {d.get('error', 'Unknown')} - Check if link is supported[/red]")
            return False

        task_id = f"rd_{str(uuid4())[:8]}"
        f = download_with_aria2(d['download'], d['filename'], TEMP_DIR, task_id=task_id)
        if f is DUPLICATE_SKIP:
            return True  # Already downloaded
        if f:
            handle_file_processing(f)
            return True
        return False
    except Exception as e:
        console.print(f"   [red]❌ RD Error: {str(e)[:80]}[/red]")
        return False


def process_magnet_file_tasks(tasks: List[DownloadTask], rd_key: str) -> int:
    """
    Process magnet_file tasks - select files in RD, wait for cache, download.
    Returns number of successfully downloaded files.
    """
    if not tasks or not rd_key:
        return 0

    h = {"Authorization": f"Bearer {rd_key}"}
    success_count = 0

    # Process each torrent (tasks grouped by torrent_id from original_url)
    for torrent_id, file_list in _group_tasks_by_torrent(tasks).items():
        # Default to failed; upgraded to done/skipped per file below. This way a
        # torrent error or cache timeout leaves the tasks failed (retryable on resume).
        for _fid, task in file_list:
            task.status = "failed"
            task.error = "Not downloaded"
        try:
            file_ids = [fid for fid, _ in file_list]
            console.print(f"\n   🧲 Processing torrent with {len(file_ids)} selected file(s)...")

            # Select only the chosen files
            file_selection = ','.join(file_ids)
            select_resp = requests.post(
                f"https://api.real-debrid.com/rest/1.0/torrents/selectFiles/{torrent_id}",
                data={"files": file_selection}, headers=h, timeout=30
            )

            if select_resp.status_code != 204:
                console.print(f"   ⚠️ File selection may have failed (status {select_resp.status_code})")

            for poll_count in range(120):  # 4 minutes max
                if cancel_requested():
                    break
                info = requests.get(
                    f"https://api.real-debrid.com/rest/1.0/torrents/info/{torrent_id}",
                    headers=h, timeout=30
                ).json()

                status = info.get('status', '')
                progress_pct = info.get('progress', 0)

                _update_torrent_progress("RD", status, progress_pct)

                if status == 'downloaded':
                    links = info.get('links', [])
                    console.print(f"   ✅ Cached! Downloading {len(links)} file(s)...")

                    # Download each link. RD returns links in selected-file order,
                    # so links[k] maps to file_list[k].
                    for idx, link in enumerate(links, 1):
                        if cancel_requested():
                            break
                        # Rate limit: delay between unrestrict calls to avoid RD fair-use blocks
                        if idx > 1:
                            time.sleep(2)
                        task = file_list[idx-1][1] if idx-1 < len(file_list) else None
                        try:
                            d = requests.post(
                                "https://api.real-debrid.com/rest/1.0/unrestrict/link",
                                data={"link": link}, headers=h, timeout=30
                            ).json()

                            if 'download' in d:
                                console.print(f"   📥 [{idx}/{len(links)}] {d.get('filename', 'file')[:50]}")
                                task_id = task.id if task else f"rd_{str(uuid4())[:8]}"
                                f = download_with_aria2(d['download'], d['filename'], TEMP_DIR, task_id=task_id)
                                if f is DUPLICATE_SKIP:
                                    if task: task.status, task.error = "skipped", None
                                    success_count += 1
                                elif f:
                                    handle_file_processing(f, source="magnet")
                                    if task: task.status, task.error = "done", None
                                    success_count += 1
                                else:
                                    if task: task.error = "Download failed"
                            else:
                                if task: task.error = f"Unrestrict error: {d.get('error', 'unknown')}"
                        except Exception as e:
                            console.print(f"   ❌ Failed to download: {str(e)[:60]}")
                            if task: task.error = str(e)[:100]

                    break

                elif status in ['magnet_error', 'error', 'dead']:
                    console.print(f"   ❌ Torrent error: {status}")
                    break

                time.sleep(2)
            else:
                console.print("   ❌ Timeout waiting for torrent to cache (4 min)")

        except Exception as e:
            console.print(f"   ❌ Error processing torrent: {str(e)[:80]}")
        finally:
            _reset_progress_bar()

    return success_count


def process_tb_magnet_file_tasks(tasks: List[DownloadTask], tb_key: str) -> int:
    """Process tb_magnet_file tasks - get download links from TorBox and download.
    Returns number of successfully downloaded files.
    """
    if not tasks or not tb_key:
        return 0

    success_count = 0

    # Process each torrent (tasks grouped by torrent_id from original_url)
    for torrent_id, file_list in _group_tasks_by_torrent(tasks).items():
        # Folder links may reference usenet/webdl items ('endpoint/id');
        # bare ids are torrents (the magnet flow's original format).
        endpoint, _, item_id = torrent_id.rpartition('/')
        endpoint = endpoint or 'torrents'
        id_param = _TB_REQUESTDL_ID_PARAM.get(endpoint, 'torrent_id')
        # Default to failed; upgraded to done/skipped per file below so a torrent
        # error or cache timeout leaves the tasks failed (retryable on resume).
        for _fid, task in file_list:
            task.status = "failed"
            task.error = "Not downloaded"
        try:
            console.print(f"\n   🧲 Downloading {len(file_list)} file(s) from TorBox torrent...")

            for poll_count in range(120):  # 4 minutes max
                if cancel_requested():
                    break
                item = _tb_fetch_item(endpoint, int(item_id), tb_key)
                if not item:
                    time.sleep(2)
                    continue

                status = item.get('download_state', item.get('status', ''))
                progress_pct = _tb_progress_pct(item)

                _update_torrent_progress("TB", status, progress_pct,
                                         downloading_states=('downloading', 'uploading'))

                if status in ['completed', 'cached', 'done']:
                    console.print(f"   ✅ Torrent ready! Downloading files...")

                    # Download each selected file
                    for idx, (file_id, task) in enumerate(file_list, 1):
                        if cancel_requested():
                            break
                        if idx > 1:
                            time.sleep(1)  # Rate limiting
                        try:
                            # Request download link for this specific file
                            dl_params = {"token": tb_key, id_param: int(item_id),
                                         "file_id": int(file_id)}
                            if endpoint == 'webdl':
                                dl_params["web_download_id"] = int(item_id)  # older param name, harmless
                            dl_r = requests.get(f"{TORBOX_API_BASE}/{endpoint}/requestdl",
                                               params=dl_params,
                                               headers=_get_tb_headers(tb_key), timeout=30)
                            dl_data = dl_r.json()
                            download_url = _tb_extract_download_url(dl_data)
                            if download_url:
                                # Clean filename (remove size suffix for actual download)
                                clean_name = _strip_size_suffix(task.filename)
                                console.print(f"   📥 [{idx}/{len(file_list)}] {clean_name[:50]}")
                                f = download_with_aria2(download_url, clean_name, TEMP_DIR, task_id=task.id)
                                if f is DUPLICATE_SKIP:
                                    task.status, task.error = "skipped", None
                                    success_count += 1
                                elif f:
                                    handle_file_processing(f, source="magnet")
                                    task.status, task.error = "done", None
                                    success_count += 1
                                else:
                                    task.error = "Download failed"
                            else:
                                err = dl_data.get('detail', 'Could not get download URL')
                                console.print(f"   ❌ TorBox DL error: {err}")
                                task.error = str(err)[:100]
                        except Exception as e:
                            console.print(f"   ❌ Failed to download: {str(e)[:60]}")
                            task.error = str(e)[:100]

                    break

                elif status in ['error', 'failed', 'dead']:
                    console.print(f"   ❌ Torrent error: {status}")
                    break

                time.sleep(2)
            else:
                console.print("   ❌ Timeout waiting for torrent to cache (4 min)")

        except Exception as e:
            console.print(f"   ❌ Error processing torrent: {str(e)[:80]}")
        finally:
            _reset_progress_bar()

    return success_count


def process_tb_link(link: str, tb_key: str) -> bool:
    """Process a link through TorBox (both magnets and regular links).
    Returns True on success (or duplicate skip), False on any failure."""
    if "magnet:?" in link:
        # For magnets, add to TorBox and download all files
        console.print("   🧲 Processing magnet via TorBox...")
        tasks = resolve_tb_magnet_files(link, tb_key)
        if not tasks:
            return False
        success = process_tb_magnet_file_tasks(tasks, tb_key)
        return success > 0  # At least one file downloaded

    # Regular link - unrestrict via web download
    resolved = resolve_tb_link(link, tb_key)
    if not resolved:
        return False
    all_ok = True
    for dl_url, filename in resolved:
        task_id = f"tb_{str(uuid4())[:8]}"
        f = download_with_aria2(dl_url, filename, TEMP_DIR, task_id=task_id)
        if f is DUPLICATE_SKIP:
            continue  # Already downloaded
        if f:
            handle_file_processing(f)
        else:
            all_ok = False
    return all_ok


def download_worker(task: DownloadTask, gofile_token: str, progress_callback: Optional[callable] = None) -> DownloadTask:
    """Worker function for parallel downloads. Returns updated task."""
    if cancel_requested():
        return task  # Never started - stays "pending" so resume picks it up untouched
    task.status = "downloading"
    try:
        f = download_with_aria2(
            task.url, task.filename, TEMP_DIR, task.cookie,
            task_id=task.id, progress_callback=progress_callback
        )
        if f is DUPLICATE_SKIP:
            task.status = "skipped"
        elif f:
            handle_file_processing(f, source=task.source)
            task.status = "done"
        elif cancel_requested():
            task.status = "failed"
            task.error = "Cancelled by user"
        else:
            task.status = "failed"
            task.error = "Download returned None"
    except Exception as e:
        task.status = "failed"
        task.error = str(e)[:100]
    return task


def run_parallel_downloads(
    tasks: list,
    max_workers: int = 3,
    gofile_token: str = "",
    progress_callback: Optional[callable] = None
) -> list:
    """Run parallel downloads with progress display.

    Args:
        progress_callback: Optional callback function(filename, percent, speed_str) for GUI updates
    """
    console.print(f"\n⚡ Starting {len(tasks)} parallel downloads (max {max_workers} concurrent)...")

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        console=console
    ) as progress:
        overall_task = progress.add_task("Downloading", total=len(tasks))
        completed = 0

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_task = {
                executor.submit(download_worker, task, gofile_token, progress_callback): task
                for task in tasks
            }

            for future in as_completed(future_to_task):
                try:
                    result = future.result()
                    for i, t in enumerate(tasks):
                        if t.id == result.id:
                            tasks[i] = result
                            break
                    completed += 1
                    progress.update(overall_task, completed=completed)
                except Exception as e:
                    console.print(f"   [red]❌ Task failed: {str(e)[:80]}[/red]")

    return tasks
