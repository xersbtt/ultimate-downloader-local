"""
Ultimate Downloader Local - Shared Download Pipeline

Centralises the download orchestration used by both the CLI (main.py) and the
GUI (gui.py), so the two entry points never drift out of sync on how parallel,
YouTube, Mega, and debrid (RD/TorBox) downloads are sequenced and reported.
"""
import time
from typing import Any, List, Optional, Tuple

from .cancellation import cancel_requested, stop_active_downloads, reset_cancel_state
from .models import DownloadTask, save_session, SEQUENTIAL_LINK_TYPES
from .downloaders import (
    run_parallel_downloads, process_youtube_link, process_mega_link,
    process_rd_link, process_tb_link, process_magnet_file_tasks, process_tb_magnet_file_tasks,
)
from .resolvers import (
    _get_fshare_web_session, _fshare_web_get_download_link, convert_tb_tasks_to_parallel,
)
from .tmdb import tmdb_is_enabled, analyze_batch_metadata, apply_tmdb_overrides, _tmdb_match_cache


def resolve_pending_fshare(
    parallel_tasks: List[DownloadTask],
    fshare_email: str,
    fshare_password: str
) -> List[DownloadTask]:
    """Resolve deferred FShare single-file download links before the parallel phase.

    FShare folder links are listed instantly during Resolve Links, but the actual
    download link for each file is only resolved here (right before downloading)
    so the user can review/remove unwanted files first and save their daily quota.
    """
    fshare_unresolved = [
        t for t in parallel_tasks
        if t.link_type == 'fshare' and 'fshare.vn/file/' in t.url
    ]
    if not fshare_unresolved:
        return parallel_tasks

    if not fshare_email or not fshare_password:
        return parallel_tasks

    session = _get_fshare_web_session(fshare_email, fshare_password)
    if not session:
        print("   ❌ FShare login failed — skipping FShare downloads")
        return [t for t in parallel_tasks if t.link_type != 'fshare']

    total_fshare = len(fshare_unresolved)
    print(f"🔄 Resolving {total_fshare} FShare download link(s)...")
    print(f"   ⚠️ Each resolved link counts toward your daily FShare download limit")
    resolved_count = 0
    limit_reached = False
    consecutive_failures = 0
    for i, task in enumerate(fshare_unresolved, 1):
        if cancel_requested():
            break
        print(f"   [{i}/{total_fshare}] {task.filename[:60]}{'...' if len(task.filename) > 60 else ''}")
        dl_link = _fshare_web_get_download_link(task.url, session)
        if dl_link == "FSHARE_LIMIT_REACHED":
            print(f"   🛑 FShare download policy restriction — stopping resolution")
            print(f"   💡 Try again later or check your FShare account status")
            task.status = "failed"
            task.error = "FShare policy restriction"
            for remaining in fshare_unresolved[i:]:
                remaining.status = "failed"
                remaining.error = "FShare policy restriction"
            limit_reached = True
            break
        elif dl_link:
            task.url = dl_link
            resolved_count += 1
            consecutive_failures = 0
            print(f"   ✅ Resolved")
        else:
            print(f"   ⚠️ Could not resolve — will skip")
            task.status = "failed"
            task.error = "Could not resolve FShare download link"
            consecutive_failures += 1
            if consecutive_failures >= 3:
                print(f"   🛑 3 consecutive failures — stopping resolution")
                print(f"   💡 FShare may be temporarily blocking requests")
                for remaining in fshare_unresolved[i:]:
                    remaining.status = "failed"
                    remaining.error = "Skipped (consecutive failures)"
                limit_reached = True
                break
        time.sleep(1)  # Rate limiting

    parallel_tasks = [t for t in parallel_tasks if t.status != "failed"]
    if limit_reached:
        print(f"   📊 {resolved_count}/{total_fshare} resolved before limit was reached\n")
    else:
        print(f"   📊 {resolved_count}/{total_fshare} FShare links resolved\n")
    return parallel_tasks


def _partition_tasks(tasks: List[DownloadTask]):
    """Split tasks by processor: (parallel, youtube_urls, mega_urls, debrid_urls,
    magnet_file_tasks, tb_magnet_file_tasks). Everything without a dedicated
    sequential processor goes parallel (partition by exclusion)."""
    parallel = [t for t in tasks if t.link_type not in SEQUENTIAL_LINK_TYPES]
    youtube_urls = [t.url for t in tasks if t.link_type == 'youtube']
    mega_urls = [t.url for t in tasks if t.link_type == 'mega']
    debrid_urls = [t.url for t in tasks if t.link_type == 'magnet']
    magnet_file_tasks = [t for t in tasks if t.link_type == 'magnet_file']
    tb_magnet_file_tasks = [t for t in tasks if t.link_type == 'tb_magnet_file']
    return parallel, youtube_urls, mega_urls, debrid_urls, magnet_file_tasks, tb_magnet_file_tasks


def run_download_pipeline(
    *,
    all_tasks: List[DownloadTask],
    parallel_tasks: List[DownloadTask],
    youtube_urls: List[str],
    mega_urls: List[str],
    debrid_urls: List[str],
    mode: str,
    gofile_token: str,
    rd_key: str,
    tb_key: str = "",
    max_workers: int = 3,
    magnet_file_tasks: Optional[List[DownloadTask]] = None,
    tb_magnet_file_tasks: Optional[List[DownloadTask]] = None,
    show_name: str = "",
    year: str = "",
    playlist_range: str = "",
    subtitle_langs: Optional[List[str]] = None,
    media_type: str = "Movies/TV",
    category_override: str = "Auto",
    fshare_email: str = "",
    fshare_password: str = "",
    cookies_file: Optional[str] = None,
    cookies_browser: Optional[str] = None,
    auto_retry: int = 0,
    progress_callback: Optional[Any] = None
) -> Tuple[int, int]:
    """
    Shared download orchestration for the CLI and GUI.

    auto_retry: after a pass ends with failures, automatically re-run the failed/
    pending tasks up to this many extra passes (0 = off). Each retry pass starts
    with a 5-second cancellable countdown. A user-initiated stop always ends the
    chain.

    Returns: (total_success, total_failed) counts.
    """
    yt_success_cumulative = 0
    yt_fail_cumulative = 0
    reset_cancel_state()

    # TMDB matching for entry points that skipped a queue preview (Quick Download,
    # CLI, resume). Manual overrides stored on tasks are re-applied on top so
    # corrections survive stop/resume.
    if tmdb_is_enabled():
        if not _tmdb_match_cache:
            filenames = [t.filename for t in all_tasks if t.filename]
            matched = analyze_batch_metadata(filenames, show_name_override=show_name,
                                             category_override=category_override)
            if matched:
                print(f"   🎬 TMDB: matched {matched} of {len(filenames)} file(s)")
        apply_tmdb_overrides(all_tasks)

    def save_progress():
        save_session(
            all_tasks, gofile_token=gofile_token, rd_token=rd_key, tb_token=tb_key,
            show_name=show_name, year=year, playlist_range=playlist_range,
            yt_success=yt_success_cumulative, yt_fail=yt_fail_cumulative,
            subtitle_langs=subtitle_langs, media_type=media_type,
            category_override=category_override
        )

    def run_pass(parallel_tasks, youtube_urls, mega_urls, debrid_urls,
                 magnet_file_tasks, tb_magnet_file_tasks):
        nonlocal yt_success_cumulative, yt_fail_cumulative

        # Cached TorBox items: pre-fetch per-file direct links so they join the
        # parallel aria2 pool. Uncached items stay sequential (caching is polled there).
        if tb_magnet_file_tasks and tb_key:
            ready, tb_magnet_file_tasks = convert_tb_tasks_to_parallel(tb_magnet_file_tasks, tb_key)
            if ready:
                print(f"   ⚡ {len(ready)} cached TorBox file(s) moved to the parallel pool")
                parallel_tasks = list(parallel_tasks) + ready

        # --- PARALLEL DOWNLOADS ---
        if parallel_tasks and not cancel_requested():
            parallel_tasks = resolve_pending_fshare(parallel_tasks, fshare_email, fshare_password)

        if parallel_tasks and not cancel_requested():
            total_parallel = len(parallel_tasks)
            print(f"⚡ Starting {total_parallel} parallel downloads (max {max_workers} concurrent)...")
            parallel_tasks = run_parallel_downloads(parallel_tasks, max_workers, gofile_token, progress_callback)
            for result in parallel_tasks:
                for i, t in enumerate(all_tasks):
                    if t.id == result.id:
                        all_tasks[i] = result
                        break
            save_progress()
            print(f"✅ Parallel downloads complete!")

        # --- YOUTUBE ---
        if youtube_urls and not cancel_requested():
            print(f"\n▶️ Processing {len(youtube_urls)} YouTube links...")
            for i, url in enumerate(youtube_urls, 1):
                if cancel_requested():
                    break
                print(f"   [{i}/{len(youtube_urls)}] {url[:60]}...")
                s, f, _ = process_youtube_link(
                    url,
                    mode=mode,
                    subtitle_langs=subtitle_langs,
                    playlist_items=playlist_range,
                    show_name_override=show_name or None,
                    cookies_file=cookies_file,
                    cookies_browser=cookies_browser,
                    progress_callback=progress_callback
                )
                yt_success_cumulative += s
                yt_fail_cumulative += f
                for task in all_tasks:
                    if task.url == url and task.link_type == 'youtube':
                        task.status = "done" if f == 0 else "failed"
                        break
                save_progress()

            if yt_fail_cumulative > 0:
                print(f"   📊 YouTube: {yt_success_cumulative} succeeded, {yt_fail_cumulative} failed")
            else:
                print(f"   📊 YouTube: {yt_success_cumulative} succeeded")

        # --- MEGA ---
        if mega_urls and not cancel_requested():
            print(f"\n☁️ Processing {len(mega_urls)} Mega links...")
            for i, url in enumerate(mega_urls, 1):
                if cancel_requested():
                    break
                print(f"   [{i}/{len(mega_urls)}] {url[:60]}...")
                success = process_mega_link(url)
                for t in all_tasks:
                    if t.url == url and t.link_type == 'mega':
                        t.status = "done" if success else "failed"
                        break
                save_progress()

        # --- DEBRID (generic RD/TorBox) LINKS ---
        if debrid_urls and not cancel_requested():
            if rd_key:
                print(f"\n🔓 Processing {len(debrid_urls)} RD links...")
                for i, url in enumerate(debrid_urls, 1):
                    if cancel_requested():
                        break
                    print(f"   [{i}/{len(debrid_urls)}] {url[:60]}...")
                    ok = process_rd_link(url, rd_key)
                    for t in all_tasks:
                        if t.url == url and t.link_type == 'magnet':
                            t.status = "done" if ok else "failed"
                            break
                    save_progress()
            elif tb_key:
                print(f"\n🔓 Processing {len(debrid_urls)} TorBox links...")
                for i, url in enumerate(debrid_urls, 1):
                    if cancel_requested():
                        break
                    print(f"   [{i}/{len(debrid_urls)}] {url[:60]}...")
                    ok = process_tb_link(url, tb_key)
                    for t in all_tasks:
                        if t.url == url:
                            t.status = "done" if ok else "failed"
                            break
                    save_progress()

        # --- MAGNET FILE TASKS (RD) --- (process_* sets each task's status per file)
        if magnet_file_tasks and rd_key and not cancel_requested():
            print(f"\n🧲 Processing {len(magnet_file_tasks)} selected magnet files (RD)...")
            process_magnet_file_tasks(magnet_file_tasks, rd_key)

        # --- MAGNET FILE TASKS (TorBox) ---
        if tb_magnet_file_tasks and tb_key and not cancel_requested():
            print(f"\n🧲 Processing {len(tb_magnet_file_tasks)} selected magnet files (TorBox)...")
            process_tb_magnet_file_tasks(tb_magnet_file_tasks, tb_key)

    # First pass uses the caller's partition (it may exclude already-done tasks)
    try:
        run_pass(parallel_tasks, youtube_urls, mega_urls, debrid_urls,
                 magnet_file_tasks or [], tb_magnet_file_tasks or [])

        # --- AUTO RETRY ---
        retries_left = max(0, int(auto_retry or 0))
        total_budget = retries_left
        while retries_left > 0 and not cancel_requested():
            retry_tasks = [t for t in all_tasks if t.status in ('pending', 'failed', 'downloading')]
            if not retry_tasks:
                break
            retries_left -= 1
            attempt = total_budget - retries_left
            print(f"\n🔁 Auto Retry {attempt}/{total_budget} starting in 5s — press Ctrl+C (or Stop) to cancel...")
            try:
                for _ in range(5):
                    if cancel_requested():
                        break
                    time.sleep(1)  # 1s steps so a stop lands promptly
            except KeyboardInterrupt:
                stop_active_downloads()
                print("\n🛑 Auto Retry cancelled — session kept, use resume to continue manually.")
                break
            if cancel_requested():
                break
            for t in retry_tasks:
                if t.status in ('failed', 'downloading'):
                    t.status, t.error = 'pending', None
            run_pass(*_partition_tasks(retry_tasks))
    except KeyboardInterrupt:
        # Ctrl+C in the CLI — stop cleanly and keep the session for resume.
        stop_active_downloads()
        print(f"\n🛑 Stopped by user. Progress saved — use resume to continue.")

    # --- SUMMARY ---
    save_progress()  # Final state must always hit disk
    if cancel_requested():
        print(f"\n🛑 Batch stopped — completed work saved; resume retries the rest.")
    done_count = sum(1 for t in all_tasks if t.status == 'done')
    failed_count = sum(1 for t in all_tasks if t.status == 'failed')

    # Adjust for YouTube individual counts (playlist expansion isn't 1:1 with task entries)
    total_success = done_count - len([t for t in all_tasks if t.link_type == 'youtube' and t.status == 'done']) + yt_success_cumulative
    total_failed = failed_count - len([t for t in all_tasks if t.link_type == 'youtube' and t.status == 'failed']) + yt_fail_cumulative

    return total_success, total_failed
