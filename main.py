#!/usr/bin/env python3
"""
Ultimate Downloader Local - CLI Entry Point

Usage:
    ud-local "https://gofile.io/d/xxx" "https://youtube.com/watch?v=yyy"
    ud-local --file links.txt
    ud-local --resume
"""
import argparse
import sys
from pathlib import Path

from rich.console import Console
from rich.panel import Panel

from ud_local.config import (
    DOWNLOAD_BASE, TEMP_DIR, CONFIG_DIR, get_token,
    MAX_CONCURRENT_DEFAULT, DEFAULT_SUBTITLE_LANGS, AVAILABLE_SUBTITLE_LANGS
)
from ud_local.models import (
    DownloadTask, load_session, save_session, clear_session, session_exists, get_history,
    task_from_dict, set_setting, get_setting, SEQUENTIAL_LINK_TYPES
)
from ud_local.resolvers import (
    get_gofile_session, resolve_all_links,
    resolve_gofile, resolve_pixeldrain, resolve_rd_link, resolve_tb_link, resolve_fshare
)
from ud_local.pipeline import run_download_pipeline

console = Console()


def print_banner():
    """Print application banner."""
    console.print(Panel.fit(
        "[bold cyan]Ultimate Downloader Local[/bold cyan] v3.1.0\n"
        f"[dim]Download: {DOWNLOAD_BASE}[/dim]",
        border_style="blue"
    ))


def cmd_download(args):
    """Main download command."""
    import os as _os
    from ud_local.config import COOKIES_FILE

    gofile_token = args.gofile_token or get_token("GOFILE_TOKEN")
    rd_key = args.rd_token or get_token("RD_TOKEN")
    tb_key = getattr(args, 'torbox_token', None) or get_token("TB_TOKEN")
    fshare_email = getattr(args, 'fshare_email', None) or get_token("FSHARE_EMAIL")
    fshare_password = getattr(args, 'fshare_password', None) or get_token("FSHARE_PASSWORD")
    debrid_service = getattr(args, 'debrid', None) or 'none'
    if getattr(args, 'tmdb_key', None):
        _os.environ['TMDB_API_KEY'] = args.tmdb_key  # flag overrides .env for this run
    auto_retry = getattr(args, 'auto_retry', 0) or 0
    max_workers = args.parallel
    show_name = args.show_name or ""
    subtitle_langs = args.subtitles.split(',') if args.subtitles else DEFAULT_SUBTITLE_LANGS

    # Persist auto-organize settings when explicitly provided via CLI (mirrors
    # the GUI's settings panel). Flags left unset fall back to whatever is
    # already persisted in settings.json rather than silently resetting it.
    if getattr(args, 'category_override', None) is not None:
        set_setting("category_override", args.category_override.capitalize())
    if getattr(args, 'media_type', None) is not None:
        set_setting("media_type", {'movies-tv': 'Movies/TV', 'anime': 'Anime'}[args.media_type])
    if getattr(args, 'no_organize', False):
        set_setting("auto_organize", False)
    if getattr(args, 'year', None) is not None:
        set_setting("year", args.year)

    category_override = get_setting("category_override", "Auto")
    media_type = get_setting("media_type", "Movies/TV")
    year = get_setting("year", "")

    # Cookie handling - browser extraction or file
    cookies_browser = getattr(args, 'cookies_browser', None)
    cookies_file = getattr(args, 'cookies', None) or (str(COOKIES_FILE) if COOKIES_FILE.exists() else None)

    # Collect URLs
    urls = list(args.urls) if args.urls else []

    if args.file:
        try:
            with open(args.file, 'r') as f:
                urls.extend([line.strip() for line in f if line.strip()])
        except Exception as e:
            console.print(f"[red]❌ Could not read file: {e}[/red]")
            return 1

    if not urls:
        console.print("[red]❌ No URLs provided![/red]")
        return 1

    console.print(f"\n🔍 Resolving {len(urls)} links...")

    # Create session and resolve links
    session, tokens = get_gofile_session(gofile_token)
    parallel_tasks, youtube_urls, mega_urls, debrid_urls = resolve_all_links(
        urls, session, tokens, rd_key, tb_key, debrid_service, fshare_email, fshare_password
    )

    # Build task list
    all_tasks = parallel_tasks.copy()
    for url in youtube_urls:
        all_tasks.append(DownloadTask(url=url, filename="", source="youtube", link_type="youtube"))
    for url in mega_urls:
        all_tasks.append(DownloadTask(url=url, filename="", source="mega", link_type="mega"))
    for url in debrid_urls:
        if url.startswith("magnet:"):
            all_tasks.append(DownloadTask(url=url, filename="", source="debrid", link_type="magnet"))
        else:
            all_tasks.append(DownloadTask(
                url=url, filename="", source="debrid",
                link_type="tb" if debrid_service == "tb" else "rd"
            ))

    total_parallel = len(parallel_tasks)
    total_sequential = len(youtube_urls) + len(mega_urls) + len(debrid_urls)
    console.print(f"📊 Tasks: {total_parallel} parallel + {total_sequential} sequential\n")

    # Batch episode analysis (varying numbers = episodes, constants = resolution/codec)
    from ud_local.utils import analyze_batch_episodes
    filenames = [t.filename for t in parallel_tasks if t.filename]
    if len(filenames) >= 2:
        analyze_batch_episodes(filenames)

    # Run the shared download pipeline (same orchestration used by the GUI)
    total_success, total_failed = run_download_pipeline(
        all_tasks=all_tasks,
        parallel_tasks=parallel_tasks,
        youtube_urls=youtube_urls,
        mega_urls=mega_urls,
        debrid_urls=debrid_urls,
        mode="subs_only" if args.subs_only else "video",
        gofile_token=gofile_token,
        rd_key=rd_key,
        tb_key=tb_key,
        max_workers=max_workers,
        show_name=show_name,
        year=year,
        playlist_range=args.playlist or "",
        subtitle_langs=subtitle_langs,
        media_type=media_type,
        category_override=category_override,
        fshare_email=fshare_email,
        fshare_password=fshare_password,
        cookies_file=cookies_file,
        cookies_browser=cookies_browser,
        auto_retry=auto_retry,
    )

    if total_failed > 0:
        console.print(f"\n⚠️ Completed: {total_success} success, {total_failed} failed")
        console.print("   Session saved. Use --resume to retry failed downloads.")
        return 1
    else:
        console.print(f"\n[green]✅ All {total_success} downloads completed successfully![/green]")
        clear_session()
        return 0


def cmd_resume(args):
    """Resume previous session."""
    if not session_exists():
        console.print("[yellow]No session to resume.[/yellow]")
        return 0

    session_data = load_session()
    if not session_data:
        console.print("[red]❌ Could not load session.[/red]")
        return 1

    # Tokens are never persisted to disk (security) - always re-read from the environment
    gofile_token = get_token("GOFILE_TOKEN")
    rd_key = get_token("RD_TOKEN")
    tb_key = get_token("TB_TOKEN")
    fshare_email = get_token("FSHARE_EMAIL")
    fshare_password = get_token("FSHARE_PASSWORD")

    show_name = session_data.get('show_name_override', '')
    year = session_data.get('year', '')
    playlist_range = session_data.get('playlist_range', '')
    subtitle_langs = session_data.get('subtitle_langs') or DEFAULT_SUBTITLE_LANGS
    media_type = session_data.get('media_type', get_setting('media_type', 'Movies/TV'))
    category_override = session_data.get('category_override', get_setting('category_override', 'Auto'))

    # Restore auto-organize settings from the session so file placement matches
    # what was configured when the batch was originally started
    set_setting('media_type', media_type)
    set_setting('category_override', category_override)
    if year:
        set_setting('year', year)

    all_tasks = [task_from_dict(t) for t in session_data.get('tasks', [])]
    # Include 'downloading' - tasks that were still active when the app closed/crashed
    pending_tasks = [t for t in all_tasks if t.status in ('pending', 'failed', 'downloading')]

    console.print(f"📂 Resuming {len(pending_tasks)} of {len(all_tasks)} tasks...")

    # Re-resolve links that need fresh API tokens/session state
    session, tokens = get_gofile_session(gofile_token)
    for task in pending_tasks:
        if not task.original_url:
            continue
        try:
            if task.link_type == 'gofile':
                resolved = resolve_gofile(task.original_url, session, tokens)
                if resolved:
                    task.url = resolved[0][0]
                    task.cookie = tokens.get('token')
            elif task.link_type == 'pixeldrain':
                resolved = resolve_pixeldrain(task.original_url, session)
                if resolved:
                    task.url = resolved[0][0]
            elif task.link_type == 'rd' and rd_key:
                resolved = resolve_rd_link(task.original_url, rd_key)
                if resolved:
                    task.url = resolved[0][0]
            elif task.link_type == 'tb' and tb_key:
                resolved = resolve_tb_link(task.original_url, tb_key)
                if resolved:
                    task.url = resolved[0][0]
            elif task.link_type == 'fshare' and fshare_email and fshare_password:
                resolved = resolve_fshare(task.original_url, fshare_email, fshare_password)
                if resolved:
                    task.url = resolved[0][0]
        except Exception as e:
            console.print(f"   [yellow]⚠️ Could not re-resolve {task.filename}: {e}[/yellow]")

    # Separate by type: everything without a sequential processor goes parallel
    parallel_tasks = [t for t in pending_tasks if t.link_type not in SEQUENTIAL_LINK_TYPES]
    youtube_urls = [t.url for t in pending_tasks if t.link_type == 'youtube']
    mega_urls = [t.url for t in pending_tasks if t.link_type == 'mega']
    debrid_urls = [t.url for t in pending_tasks if t.link_type == 'magnet']
    magnet_file_tasks = [t for t in pending_tasks if t.link_type == 'magnet_file']
    tb_magnet_file_tasks = [t for t in pending_tasks if t.link_type == 'tb_magnet_file']

    max_workers = args.parallel

    total_success, total_failed = run_download_pipeline(
        all_tasks=all_tasks,
        parallel_tasks=parallel_tasks,
        youtube_urls=youtube_urls,
        mega_urls=mega_urls,
        debrid_urls=debrid_urls,
        mode="video",
        gofile_token=gofile_token,
        rd_key=rd_key,
        tb_key=tb_key,
        max_workers=max_workers,
        magnet_file_tasks=magnet_file_tasks,
        tb_magnet_file_tasks=tb_magnet_file_tasks,
        show_name=show_name,
        year=year,
        playlist_range=playlist_range,
        subtitle_langs=subtitle_langs,
        media_type=media_type,
        category_override=category_override,
        fshare_email=fshare_email,
        fshare_password=fshare_password,
        auto_retry=getattr(args, 'auto_retry', 0) or 0,
    )

    if total_failed > 0:
        console.print(f"\n⚠️ Completed: {total_success} success, {total_failed} failed")
        return 1
    else:
        console.print(f"\n[green]✅ All {total_success} downloads completed![/green]")
        clear_session()
        return 0


def cmd_history(args):
    """Show download history."""
    history = get_history(args.limit)
    if not history:
        console.print("📜 No download history yet.")
        return 0

    console.print(f"\n📜 Last {len(history)} downloads:\n")
    for i, entry in enumerate(history, 1):
        ts = entry.get('timestamp', '')[:16].replace('T', ' ')
        fn = entry.get('filename', 'Unknown')[:50]
        src = entry.get('source', '?')
        size = entry.get('size_mb', 0)
        console.print(f"   {i}. [{ts}] {fn} ({src}, {size:.1f}MB)")

    return 0


def cmd_config(args):
    """Show current configuration."""
    console.print("\n⚙️ Current Configuration:\n")
    console.print(f"   Download folder: {DOWNLOAD_BASE}")
    console.print(f"   Temp folder: {TEMP_DIR}")
    console.print(f"   Config folder: {CONFIG_DIR}")
    console.print(f"   Session exists: {'Yes' if session_exists() else 'No'}")

    gf = get_token("GOFILE_TOKEN")
    rd = get_token("RD_TOKEN")
    tb = get_token("TB_TOKEN")
    fs_email = get_token("FSHARE_EMAIL")
    fs_password = get_token("FSHARE_PASSWORD")
    console.print(f"\n   Gofile token: {'✅ Set' if gf else '❌ Not set'}")
    console.print(f"   RD token: {'✅ Set' if rd else '❌ Not set'}")
    console.print(f"   TorBox token: {'✅ Set' if tb else '❌ Not set'}")
    console.print(f"   FShare account: {'✅ Set' if (fs_email and fs_password) else '❌ Not set'}")
    console.print(f"   TMDB API key: {'✅ Set' if get_token('TMDB_API_KEY') else '❌ Not set'}")

    console.print("\n   Set tokens via environment variables or .env file:")
    console.print("   GOFILE_TOKEN=your_token")
    console.print("   RD_TOKEN=your_token")
    console.print("   TB_TOKEN=your_token")
    console.print("   FSHARE_EMAIL=your_email")
    console.print("   FSHARE_PASSWORD=your_password")

    return 0


def main():
    # Check if any arg looks like a URL - if so, treat as direct download mode
    # This allows flags like --cookies-browser to come before URLs
    has_url = any(
        arg.startswith('http') or arg.startswith('magnet:') or '://' in arg
        for arg in sys.argv[1:]
    )

    # Also check it's not a known subcommand
    known_commands = {'download', 'dl', 'resume', 'history', 'config', '-h', '--help', '--version'}
    first_arg = sys.argv[1] if len(sys.argv) > 1 else ''
    is_subcommand = first_arg in known_commands

    if has_url and not is_subcommand:
        # Direct URL mode - parse args manually
        print_banner()

        # Parse URLs (filter out flags and their values)
        urls = []
        skip_next = False
        cookies_browser = None
        cookies_file = None
        show_name = None

        for i, arg in enumerate(sys.argv[1:], 1):
            if skip_next:
                skip_next = False
                continue
            if arg == '--cookies-browser' and i < len(sys.argv) - 1:
                cookies_browser = sys.argv[i + 1]
                skip_next = True
            elif arg == '--cookies' and i < len(sys.argv) - 1:
                cookies_file = sys.argv[i + 1]
                skip_next = True
            elif arg in ('-s', '--show-name') and i < len(sys.argv) - 1:
                show_name = sys.argv[i + 1]
                skip_next = True
            elif arg.startswith('-'):
                continue  # Skip other flags
            else:
                urls.append(arg)

        # Create a simple namespace with defaults
        class Args:
            pass
        args = Args()
        args.urls = urls
        args.file = None
        args.output = None
        args.show_name = show_name
        args.parallel = MAX_CONCURRENT_DEFAULT
        args.playlist = None
        args.subs_only = False
        args.subtitles = None
        args.gofile_token = None
        args.rd_token = None
        args.torbox_token = None
        args.debrid = 'none'
        args.fshare_email = None
        args.fshare_password = None
        args.cookies = cookies_file
        args.cookies_browser = cookies_browser
        args.category_override = None
        args.media_type = None
        args.no_organize = False
        args.year = None
        args.tmdb_key = None
        args.auto_retry = 0

        return cmd_download(args)

    # Standard subparser mode
    parser = argparse.ArgumentParser(
        prog='ud-local',
        description='Ultimate Downloader Local - Download media from multiple sources'
    )
    parser.add_argument('--version', action='version', version='%(prog)s 3.1.0')

    subparsers = parser.add_subparsers(dest='command', help='Commands')

    # Download command
    dl_parser = subparsers.add_parser('download', aliases=['dl'], help='Download URLs')
    dl_parser.add_argument('urls', nargs='*', help='URLs to download')
    dl_parser.add_argument('-f', '--file', help='Read URLs from file')
    dl_parser.add_argument('-o', '--output', help='Override download destination')
    dl_parser.add_argument('-s', '--show-name', help='Override show name for TV organization')
    dl_parser.add_argument('-p', '--parallel', type=int, default=MAX_CONCURRENT_DEFAULT, help='Max concurrent downloads')
    dl_parser.add_argument('--playlist', help='Playlist range (e.g., 1,3,5-10)')
    dl_parser.add_argument('--subs-only', action='store_true', help='Download subtitles only (YouTube)')
    dl_parser.add_argument('--subtitles', help=f'Subtitle languages (comma-separated, default: en,vi)')
    dl_parser.add_argument('--cookies', help='Path to cookies.txt file for YouTube auth')
    dl_parser.add_argument('--cookies-browser', metavar='BROWSER',
                          help='Extract cookies from browser (chrome, firefox, edge, opera, brave)')
    dl_parser.add_argument('--gofile-token', help='Gofile API token')
    dl_parser.add_argument('--rd-token', help='Real-Debrid API token')
    dl_parser.add_argument('--torbox-token', help='TorBox API token')
    dl_parser.add_argument('--debrid', choices=['none', 'rd', 'tb'], default='none',
                          help='Debrid service to use for premium hosts and magnets (default: none)')
    dl_parser.add_argument('--fshare-email', help='FShare VIP account email')
    dl_parser.add_argument('--fshare-password', help='FShare VIP account password')
    dl_parser.add_argument('-c', '--category-override', choices=['auto', 'movie', 'series'],
                          default=None, help='Force file category (auto/movie/series); persists if set')
    dl_parser.add_argument('-m', '--media-type', choices=['movies-tv', 'anime'],
                          default=None, help='Media type for folder organization; persists if set')
    dl_parser.add_argument('--no-organize', action='store_true',
                          help='Disable auto-organization (put files in Downloads folder); persists')
    dl_parser.add_argument('--year', help='Year to append to the destination folder name; persists if set')
    dl_parser.add_argument('--tmdb-key', help='TMDB API key for metadata matching (or set TMDB_API_KEY in .env)')
    dl_parser.add_argument('--auto-retry', type=int, default=0, metavar='N',
                          help='Auto re-run failed downloads up to N extra passes (default: 0 = off)')
    dl_parser.add_argument('-q', '--quick', action='store_true',
                          help='Quick download: skip queue preview (CLI always downloads immediately)')
    dl_parser.set_defaults(func=cmd_download)

    # Resume command
    resume_parser = subparsers.add_parser('resume', help='Resume previous session')
    resume_parser.add_argument('-p', '--parallel', type=int, default=MAX_CONCURRENT_DEFAULT, help='Max concurrent downloads')
    resume_parser.add_argument('--auto-retry', type=int, default=0, metavar='N',
                              help='Auto re-run failed downloads up to N extra passes (default: 0 = off)')
    resume_parser.set_defaults(func=cmd_resume)

    # History command
    hist_parser = subparsers.add_parser('history', help='Show download history')
    hist_parser.add_argument('-n', '--limit', type=int, default=10, help='Number of entries to show')
    hist_parser.set_defaults(func=cmd_history)

    # Config command
    config_parser = subparsers.add_parser('config', help='Show current configuration')
    config_parser.set_defaults(func=cmd_config)

    # GUI command
    gui_parser = subparsers.add_parser('gui', help='Launch graphical interface')
    gui_parser.set_defaults(func=lambda args: cmd_gui())

    args = parser.parse_args()

    # Handle no command case
    if not args.command:
        print_banner()
        parser.print_help()
        return 0

    # Don't print banner for GUI
    if args.command != 'gui':
        print_banner()

    return args.func(args)


def cmd_gui():
    """Launch GUI application."""
    from gui import main as gui_main
    gui_main()
    return 0


if __name__ == '__main__':
    sys.exit(main())
