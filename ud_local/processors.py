"""
Ultimate Downloader Local - File Processors
"""
import os
import shutil
import subprocess
import time
from pathlib import Path
from threading import Lock
from typing import Optional

from rich.console import Console

from .config import TEMP_DIR, MIN_FILE_SIZE_MB, KEEP_EXTENSIONS
from .models import log_download, get_setting
from .utils import sanitize_filename, is_safe_path, determine_destination_path

console = Console()
print_lock = Lock()


def move_with_progress(src: Path, dest: Path):
    """Move a file, with progress output for large cross-filesystem transfers.

    When moving across filesystems shutil.move does a full copy+delete. This
    wrapper uses a buffered copy with periodic progress prints so the user can
    see the transfer happening. For same-filesystem moves, falls back to
    os.replace (instant).
    """
    src, dest = Path(src), Path(dest)
    try:
        # Instant for same filesystem
        os.replace(src, dest)
        return
    except OSError:
        pass  # Different filesystems — need to copy+delete

    file_size = src.stat().st_size
    size_mb = file_size / (1024 * 1024)

    # For small files (<100MB), just use shutil.move silently
    if size_mb < 100:
        shutil.move(str(src), str(dest))
        return

    # Large file: buffered copy with progress
    chunk_size = 8 * 1024 * 1024  # 8MB chunks
    copied = 0
    last_report = 0
    report_interval = 500 * 1024 * 1024  # Print every 500MB
    start_time = time.time()

    with print_lock:
        console.print(f"      📤 Transferring: {size_mb:.0f} MB...")

    try:
        with open(src, 'rb') as fsrc, open(dest, 'wb') as fdst:
            while True:
                buf = fsrc.read(chunk_size)
                if not buf:
                    break
                fdst.write(buf)
                copied += len(buf)

                if copied - last_report >= report_interval:
                    elapsed = time.time() - start_time
                    speed = (copied / (1024 * 1024)) / elapsed if elapsed > 0 else 0
                    pct = (copied / file_size) * 100
                    with print_lock:
                        console.print(f"         {pct:.0f}% ({copied / (1024*1024):.0f}/{size_mb:.0f} MB) @ {speed:.1f} MB/s")
                    last_report = copied

        elapsed = time.time() - start_time
        speed = size_mb / elapsed if elapsed > 0 else 0
        with print_lock:
            console.print(f"      ✅ Transfer complete: {size_mb:.0f} MB in {elapsed:.0f}s ({speed:.1f} MB/s)")

        os.remove(src)
    except Exception:
        # If copy failed, clean up partial destination and re-raise
        if dest.exists():
            try:
                os.remove(dest)
            except Exception:
                pass
        raise


def handle_file_processing(
    file_path: Path,
    source: str = "generic",
    show_name_override: Optional[str] = None,
    playlist_index: Optional[int] = None,
    category_override: Optional[str] = None,
    media_type: Optional[str] = None,
    auto_organize: Optional[bool] = None,
    year: Optional[str] = None
):
    """Process a downloaded file: extract archives or move to destination.

    Args:
        file_path: Path to the downloaded file
        source: Source type (gofile, youtube, etc.)
        show_name_override: Force a specific show name
        playlist_index: Playlist position for fallback episode numbering
        category_override: "Auto", "Movie", or "Series" (uses settings if None)
        media_type: "Movies/TV" or "Anime" (uses settings if None)
        auto_organize: Whether to organize files (uses settings if None)
        year: Optional year to append to the destination folder name (uses settings if None)
    """
    if not file_path or not file_path.exists():
        return

    # Get settings if parameters not provided
    if category_override is None:
        category_override = get_setting("category_override", "Auto")
    if media_type is None:
        media_type = get_setting("media_type", "Movies/TV")
    if auto_organize is None:
        auto_organize = get_setting("auto_organize", True)
    if year is None:
        year = get_setting("year", "")

    filename = file_path.name
    ext = file_path.suffix.lower()

    # Handle non-archive files
    if ext not in ['.rar', '.zip', '.7z']:
        processing_name = filename
        if ext == '.srt':
            parts = filename.split('.')
            if len(parts) >= 3 and len(parts[-2]) in [2, 3]:
                processing_name = ".".join(parts[:-2]) + ext

        final_dest, cat = determine_destination_path(
            processing_name, source,
            show_name_override=show_name_override,
            playlist_index=playlist_index,
            category_override=category_override,
            media_type=media_type,
            auto_organize=auto_organize,
            year=year
        )

        if ext == '.srt':
            parts = filename.split('.')
            lang = parts[-2] if len(parts) >= 3 and len(parts[-2]) in [2, 3] else ""
            base = final_dest.parent / final_dest.stem
            final_dest = Path(f"{base}.{lang}.srt" if lang else f"{base}.srt")

        if final_dest.exists():
            # Subtitles are cheap and re-downloading them is an explicit user action - refresh.
            # Anything else: keep the existing copy, consistent with duplicate skipping.
            if ext in KEEP_EXTENSIONS:
                os.remove(final_dest)
            else:
                size_mb = file_path.stat().st_size / (1024 * 1024)
                console.print(f"   ⏭️  Already exists (kept existing): {final_dest.name}")
                os.remove(file_path)
                log_download(final_dest.name, source, size_mb, str(final_dest), status="skipped")
                return

        final_dest.parent.mkdir(parents=True, exist_ok=True)
        size_mb = file_path.stat().st_size / (1024 * 1024)
        move_with_progress(file_path, final_dest)
        console.print(f"   ✨ Moved to {cat}: {final_dest.name}")
        log_download(final_dest.name, source, size_mb, str(final_dest))
        return

    # Handle archive files
    console.print(f"   📦 Archive Detected: {filename}")
    extract_temp = TEMP_DIR / "temp_extract"
    if extract_temp.exists():
        shutil.rmtree(extract_temp)
    extract_temp.mkdir(parents=True, exist_ok=True)

    archive_files = []
    try:
        if '.rar' in ext:
            res = subprocess.run(['unrar', 'lb', str(file_path)], capture_output=True, text=True)
            if res.returncode == 0:
                archive_files = res.stdout.strip().splitlines()
        else:
            res = subprocess.run(['7z', 'l', '-ba', '-slt', str(file_path)], capture_output=True, text=True)
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    if line.strip().startswith('Path = '):
                        archive_files.append(line.split(' = ', 1)[1])
    except FileNotFoundError:
        console.print("[red]❌ 7z/unrar not found! Please install 7-Zip.[/red]")
        return
    except Exception as e:
        console.print(f"   [red]❌ Failed to read archive: {str(e)[:80]}[/red]")
        return

    # Filter the listing to extractable, safe entries
    wanted = []
    excluded = False
    for f_path in archive_files:
        if f_path.endswith(('/', '\\')) or '__MACOSX' in f_path:
            excluded = True
            continue
        if not is_safe_path(str(extract_temp), f_path):
            console.print(f"      ⚠️ SKIPPING UNSAFE PATH: {f_path}")
            excluded = True
            continue
        wanted.append(f_path)

    if not wanted:
        console.print("   ⚠️ No extractable files found in archive")
        shutil.rmtree(extract_temp, ignore_errors=True)
        return

    # Extract in a single pass - per-file extraction re-decompresses solid RAR archives
    # from the start each time (O(N^2)). Pass an explicit file list only when some
    # entries were excluded above; otherwise extract everything.
    total_files = len(wanted)
    console.print(f"   📄 Extracting {total_files} files...")
    if '.rar' in ext:
        cmd = ['unrar', 'x', '-o+', str(file_path)] + (wanted if excluded else []) + [str(extract_temp) + os.sep]
    else:
        cmd = ['7z', 'x', '-y', str(file_path), f'-o{extract_temp}'] + (wanted if excluded else [])
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if res.returncode != 0:
        console.print(f"      ⚠️ Extractor exited with code {res.returncode} - some files may be missing")

    processed_count = 0
    for idx, f_path in enumerate(wanted, 1):
        extracted_full = extract_temp / f_path
        if not extracted_full.exists() or extracted_full.is_dir():
            continue
        if extracted_full.stat().st_size < MIN_FILE_SIZE_MB * 1024 * 1024 and extracted_full.suffix.lower() not in KEEP_EXTENSIONS:
            os.remove(extracted_full)
            continue

        final_dest, cat = determine_destination_path(
            f_path, source,
            show_name_override=show_name_override,
            playlist_index=playlist_index,
            category_override=category_override,
            media_type=media_type,
            auto_organize=auto_organize,
            year=year
        )

        if final_dest.exists():
            console.print(f"      -> ⚠️ Duplicate (kept existing): {final_dest.name}")
            os.remove(extracted_full)
            continue

        final_dest.parent.mkdir(parents=True, exist_ok=True)
        size_mb = extracted_full.stat().st_size / (1024 * 1024)
        move_with_progress(extracted_full, final_dest)
        console.print(f"      [{idx}/{total_files}] -> {final_dest.name}")
        log_download(final_dest.name, source, size_mb, str(final_dest))
        processed_count += 1

    shutil.rmtree(extract_temp, ignore_errors=True)
    if processed_count == 0 and res.returncode != 0:
        console.print(f"   ❌ Extraction failed - archive kept for manual retry: {file_path}")
    else:
        os.remove(file_path)
        console.print(f"   ✅ Extraction complete: {processed_count} files processed")
