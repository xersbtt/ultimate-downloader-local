"""
Ultimate Downloader Local - Link Resolvers
"""
import json
import os
import re
import time
import requests
from concurrent.futures import ThreadPoolExecutor
from typing import List, Tuple, Optional, Dict, Any
from urllib.parse import unquote, urlparse, parse_qs

from .cancellation import cancel_requested
from .models import DownloadTask
from .utils import sanitize_filename, _strip_size_suffix
from .config import (
    DEBRID_SUPPORTED_HOSTS, ARCHIVE_ORG_DOMAINS, STREAMING_HOSTS,
    TORBOX_API_BASE, GOFILE_WEBSITE_TOKEN, REQUEST_TIMEOUT, KEEP_EXTENSIONS,
    FSHARE_COOKIES_FILE,
)

# Adaptive delay (seconds) between RD addMagnet calls; auto-set when rate-limited
_rd_magnet_delay = 0

# Throttling state for torrent-caching progress prints (no GUI progress bar locally)
_last_torrent_message: Dict[str, str] = {}


def get_gofile_session(token: Optional[str]) -> Tuple[requests.Session, dict]:
    """Create a Gofile session with token."""
    s = requests.Session()
    s.headers.update({'User-Agent': 'Mozilla/5.0'})
    t = {'token': token, 'wt': GOFILE_WEBSITE_TOKEN}
    if not token:
        try:
            r = s.post("https://api.gofile.io/accounts", json={}, timeout=30)
            t['token'] = r.json()['data']['token'] if r.status_code == 200 else None
        except Exception:
            pass
    return s, t


def resolve_gofile(url: str, session: requests.Session, tokens: dict) -> List[Tuple[str, str]]:
    """Resolve Gofile folder URL to list of (download_url, filename) tuples."""
    try:
        match = re.search(r'gofile\.io/d/([a-zA-Z0-9]+)', url)
        if not match:
            return []
        r = session.get(
            f"https://api.gofile.io/contents/{match.group(1)}",
            params={'wt': tokens['wt']},
            headers={'Authorization': f"Bearer {tokens['token']}"},
            timeout=30
        )
        data = r.json()
        if data['status'] == 'ok':
            return [(c['link'], c['name']) for c in data['data']['children'].values() if c.get('link')]
        else:
            print(f"   ❌ Gofile Error: {data.get('status', 'unknown')} - Check if link is valid or requires authentication")
    except Exception as e:
        print(f"   ❌ Gofile API Error: {str(e)[:80]}")
    return []


def resolve_pixeldrain(url: str, session: requests.Session) -> List[Tuple[str, str]]:
    """Resolve Pixeldrain URL to (download_url, filename) tuple."""
    try:
        fid = re.search(r'pixeldrain\.com/u/([a-zA-Z0-9]+)', url).group(1)
        name = session.get(f"https://pixeldrain.com/api/file/{fid}/info", timeout=30).json().get('name', f"pixeldrain_{fid}")
        return [(f"https://pixeldrain.com/api/file/{fid}?download", sanitize_filename(name))]
    except Exception as e:
        print(f"   ❌ Pixeldrain Error: {str(e)[:80]} - File may not exist or be private")
    return []


def resolve_rd_link(url: str, rd_key: str) -> List[Tuple[str, str]]:
    """Unrestrict a Real-Debrid link and return (download_url, filename) tuple."""
    if not rd_key:
        print(f"   ❌ RD Token required for: {url}")
        return []
    try:
        h = {"Authorization": f"Bearer {rd_key}"}
        d = requests.post(
            "https://api.real-debrid.com/rest/1.0/unrestrict/link",
            data={"link": url}, headers=h, timeout=30
        ).json()
        if 'error' in d:
            print(f"   ❌ RD Unrestrict Error: {d.get('error', 'Unknown')}")
            return []
        return [(d['download'], d['filename'])]
    except Exception as e:
        print(f"   ❌ RD Resolve Error: {str(e)[:80]}")
        return []


def resolve_mediafire(url: str, session: requests.Session) -> List[Tuple[str, str]]:
    """Resolve MediaFire link to direct download URL by parsing HTML."""
    try:
        resp = session.get(url, timeout=30)
        match = re.search(r'href="(https://download\d*\.mediafire\.com/[^"]+)"', resp.text)
        if match:
            download_url = match.group(1)
            filename_match = re.search(r'/([^/]+)$', download_url)
            if filename_match:
                filename = unquote(filename_match.group(1))
                print(f"   📁 MediaFire: {filename}")
                return [(download_url, sanitize_filename(filename))]

        match2 = re.search(r'aria-label="Download file"\s+href="([^"]+)"', resp.text)
        if match2:
            download_url = match2.group(1)
            filename = re.search(r'/([^/]+)$', download_url).group(1)
            return [(download_url, sanitize_filename(unquote(filename)))]
        print(f"   ⚠️ MediaFire: Could not find download link")
    except Exception as e:
        print(f"   ❌ MediaFire Error: {str(e)[:80]}")
    return []


def resolve_1fichier(url: str, session: requests.Session) -> List[Tuple[str, str]]:
    """Resolve 1fichier link to direct download URL."""
    try:
        resp = session.get(url, timeout=30)

        filename_match = re.search(r'<title>([^<]+)</title>', resp.text)
        filename = "1fichier_download"
        if filename_match:
            title = filename_match.group(1)
            filename = re.sub(r'^.*?:\s*', '', title).strip()
            if not filename or filename == "1fichier.com":
                filename = "1fichier_download"

        if 'You must wait' in resp.text or 'Please wait' in resp.text:
            print(f"   ⚠️ 1fichier: Rate limited, try later or use premium")
            return []

        post_resp = session.post(url, data={'dl_no_ssl': 'on', 'dlinline': 'on'}, timeout=30, allow_redirects=False)

        if post_resp.status_code == 302:
            download_url = post_resp.headers.get('Location', '')
            if download_url:
                print(f"   📁 1fichier: {filename}")
                return [(download_url, sanitize_filename(filename))]

        dl_match = re.search(r'href="(https://[^"]*1fichier[^"]*)"[^>]*>Click here', post_resp.text, re.IGNORECASE)
        if dl_match:
            return [(dl_match.group(1), sanitize_filename(filename))]

        print(f"   ⚠️ 1fichier: Could not extract download link (may require premium or CAPTCHA)")
    except Exception as e:
        print(f"   ❌ 1fichier Error: {str(e)[:80]}")
    return []


# --- HOSTNAME-BASED URL ROUTING ---

def _url_host(url: str) -> str:
    """Return the lowercased hostname of a URL ('' if unparseable)."""
    try:
        return (urlparse(url).hostname or '').lower()
    except Exception:
        return ''


def url_matches_host(url: str, hosts) -> bool:
    """True if the URL's hostname equals one of `hosts` or is a subdomain of one.
    Hostname-based (not substring) so 'evil.com/?x=mega.nz' does not match."""
    host = _url_host(url)
    if not host:
        return False
    return any(host == h or host.endswith('.' + h) for h in hosts)


def _classify_url(url: str, has_debrid: bool) -> str:
    """Map a URL to a resolver kind (mirrors the historical routing order)."""
    if url_matches_host(url, ('transfer.it',)):
        return 'transfer'
    if url_matches_host(url, ('mega.nz',)):
        return 'mega'
    if url_matches_host(url, STREAMING_HOSTS):
        return 'stream'
    if url_matches_host(url, ('archive.org',)) and '/details/' in urlparse(url).path:
        return 'stream'
    if url_matches_host(url, ('gofile.io',)):
        return 'gofile'
    if url_matches_host(url, ('pixeldrain.com',)):
        return 'pixeldrain'
    if url_matches_host(url, ('mediafire.com',)):
        return 'mediafire'
    if url_matches_host(url, ('1fichier.com',)):
        return '1fichier'
    if url.startswith('magnet:'):
        return 'magnet'
    if url_matches_host(url, ('real-debrid.com',)) and '/d/' in urlparse(url).path:
        return 'rd_direct'
    if url_matches_host(url, ('fshare.vn',)):
        return 'fshare'
    if url_matches_host(url, ('torbox.app',)) and 'id=' in (urlparse(url).query or ''):
        return 'tb_folder'
    if url_matches_host(url, ('tb-cdn.io',)):
        return 'tb_cdn'
    if has_debrid and url_matches_host(url, DEBRID_SUPPORTED_HOSTS):
        return 'debrid_host'
    if has_debrid and url.startswith('http') and not url_matches_host(url, ('archive.org',)):
        return 'debrid_generic'
    return 'direct'


def get_active_debrid(debrid_service: str, rd_key: str, tb_key: str) -> Tuple[str, str, str]:
    """Return (service_name, rd_key, tb_key) based on the selected debrid service.
    service_name: 'rd', 'tb', or 'none'.
    """
    if debrid_service == 'tb':
        return ('tb', '', (tb_key or '').strip())
    if debrid_service == 'rd':
        return ('rd', (rd_key or '').strip(), '')
    return ('none', '', '')


# --- DEBRID SERVICE HELPERS ---
# Shared building blocks for the Real-Debrid and TorBox flows. Both services follow
# the same shape (add magnet -> poll until cached -> request per-file links), so the
# structural pieces live here and only the API specifics stay per-service.

def _reset_progress_bar():
    """Reset print throttling state between debrid torrent operations
    (no GUI progress bar locally)."""
    _last_torrent_message.clear()


def _update_torrent_progress(prefix: str, status: str, progress_pct: float,
                             downloading_states=('downloading',), state_labels=None):
    """Print torrent caching status, throttled so repeated polls don't spam identical lines."""
    if status in downloading_states:
        message = f"{prefix}: {int(progress_pct)}% cached"
    elif state_labels and status in state_labels:
        message = f"{prefix}: {state_labels[status]}"
    elif status == 'queued':
        message = f"{prefix}: Queued..."
    else:
        message = f"{prefix}: {status}"
    if _last_torrent_message.get(prefix) == message:
        return
    _last_torrent_message[prefix] = message
    print(f"   {message}")


def _make_torrent_file_task(magnet_url: str, link_type: str, torrent_id, file_id,
                            file_name: str, size_bytes: int) -> Optional[DownloadTask]:
    """Build a queue task for one file inside a debrid torrent.
    Returns None for tiny files (samples/NFOs) unless they are subtitles."""
    size_mb = size_bytes / (1024 * 1024)
    if size_mb < 1 and not file_name.endswith(tuple(KEEP_EXTENSIONS)):
        return None
    return DownloadTask(
        url=magnet_url,
        filename=f"{file_name} ({size_mb:.1f} MB)" if size_mb > 0 else file_name,
        source="magnet",
        link_type=link_type,
        original_url=f"{torrent_id}:{file_id}",  # torrent_id:file_id for later selection
    )


def _group_tasks_by_torrent(tasks: List[DownloadTask]) -> Dict[str, List[Tuple[str, DownloadTask]]]:
    """Group magnet-file tasks by torrent id (original_url stores 'torrent_id:file_id')."""
    grouped: Dict[str, List[Tuple[str, DownloadTask]]] = {}
    for task in tasks:
        if task.original_url and ':' in task.original_url:
            torrent_id, file_id = task.original_url.split(':', 1)
            grouped.setdefault(torrent_id, []).append((file_id, task))
    return grouped


def resolve_magnet_files(magnet_url: str, rd_key: str) -> List[DownloadTask]:
    """
    Add magnet to RD and wait for file list to be available.
    Returns list of DownloadTask objects for each file in the torrent.
    """
    if not rd_key:
        print(f"   ❌ RD Token required for magnets")
        return []

    h = {"Authorization": f"Bearer {rd_key}"}

    try:
        print("   🧲 Adding magnet to Real-Debrid...")

        # Add magnet to RD (with retry on rate-limit)
        global _rd_magnet_delay
        r = None
        for attempt in range(4):  # Up to 4 attempts (0, 1, 2, 3)
            r = requests.post("https://api.real-debrid.com/rest/1.0/torrents/addMagnet",
                             data={"magnet": magnet_url}, headers=h, timeout=30).json()
            if 'error' not in r:
                break  # Success
            # Check if rate-limited — retry with exponential backoff
            err_msg = r.get('error', '').lower().replace('_', ' ')
            if attempt < 3 and any(kw in err_msg for kw in ['too many', 'limit', 'flood', 'action already done']):
                _rd_magnet_delay = 2  # Enable pacing for all subsequent magnets
                wait = 5 * (2 ** attempt)  # 5s, 10s, 20s
                print(f"   ⏳ RD rate limit hit, retrying in {wait}s (attempt {attempt + 2}/4)...")
                time.sleep(wait)
            else:
                print(f"   ❌ RD Magnet Error: {r.get('error', 'Unknown')}")
                return []

        torrent_id = r['id']

        # Wait for file list to become available (magnet_conversion -> waiting_files_selection)
        print("   ⏳ Waiting for torrent metadata...")
        for _ in range(30):  # 60 seconds max
            info = requests.get(f"https://api.real-debrid.com/rest/1.0/torrents/info/{torrent_id}",
                               headers=h, timeout=30).json()
            status = info.get('status', '')

            if status == 'waiting_files_selection':
                # Files are available for selection
                files = info.get('files', [])
                if not files:
                    print("   ⚠️ No files found in torrent")
                    return []

                torrent_name = info.get('filename', 'Unknown Torrent')
                print(f"   ✅ Found {len(files)} file(s) in: {torrent_name[:50]}")

                # Create DownloadTask for each file
                tasks = []
                for f in files:
                    file_id = f.get('id')
                    file_path = f.get('path', '').lstrip('/')
                    file_name = os.path.basename(file_path) if file_path else f"file_{file_id}"
                    task = _make_torrent_file_task(magnet_url, "magnet_file", torrent_id,
                                                   file_id, file_name, f.get('bytes', 0))
                    if task:
                        tasks.append(task)

                return tasks

            elif status == 'downloaded':
                # Already cached - get links directly
                links = info.get('links', [])
                torrent_name = info.get('filename', 'Unknown Torrent')
                print(f"   ✅ Already cached: {torrent_name[:50]} ({len(links)} files)")

                tasks = []
                for link_idx, link in enumerate(links):
                    # Rate limit: delay between unrestrict calls to avoid RD fair-use blocks
                    if link_idx > 0:
                        time.sleep(2)
                    # Unrestrict to get filename
                    try:
                        d = requests.post("https://api.real-debrid.com/rest/1.0/unrestrict/link",
                                         data={"link": link}, headers=h, timeout=30).json()
                        if 'download' in d:
                            tasks.append(DownloadTask(
                                url=d['download'],
                                filename=d.get('filename', 'unknown'),
                                source="magnet",
                                link_type="rd",  # Already unrestricted, can download directly
                                original_url=link,
                            ))
                    except Exception:
                        pass

                return tasks

            elif status == 'magnet_error':
                print(f"   ❌ Magnet error - invalid or dead torrent")
                # Clean up the failed torrent
                try:
                    requests.delete(f"https://api.real-debrid.com/rest/1.0/torrents/delete/{torrent_id}",
                                   headers=h, timeout=30)
                except Exception:
                    pass
                return []

            time.sleep(2)

        print("   ❌ Timeout waiting for torrent metadata (60s)")
        return []

    except Exception as e:
        print(f"   ❌ RD Magnet Resolve Error: {str(e)[:80]}")
        return []


# --- TORBOX API FUNCTIONS ---

# torbox.app share links carry a type= param naming the item's API family
_TB_ENDPOINT_BY_TYPE = {'torrents': 'torrents', 'torrent': 'torrents',
                        'usenet': 'usenet', 'webdl': 'webdl', 'web': 'webdl'}
# requestdl names its item-id parameter differently per endpoint
_TB_REQUESTDL_ID_PARAM = {'torrents': 'torrent_id', 'usenet': 'usenet_id', 'webdl': 'web_id'}


def _get_tb_headers(tb_key: str) -> dict:
    """Return authorization headers for TorBox API."""
    return {"Authorization": f"Bearer {tb_key}"}


def _tb_fetch_item(endpoint: str, item_id, tb_key: str) -> Optional[dict]:
    """Fetch one entry from a TorBox mylist endpoint ('torrents' or 'webdl').
    Returns the item dict, or None if not available yet (caller keeps polling)."""
    try:
        r = requests.get(f"{TORBOX_API_BASE}/{endpoint}/mylist",
                         params={"id": item_id}, headers=_get_tb_headers(tb_key), timeout=30)
        data = r.json()
        if not data.get('success'):
            return None
        item = data.get('data')
        if isinstance(item, list):
            item = next((x for x in item if x.get('id') == item_id), None)
        return item
    except Exception:
        return None  # Transient poll error — caller retries until its poll limit


def _tb_progress_pct(item: dict) -> float:
    """TorBox reports progress as 0-1 or 0-100 depending on endpoint — normalise to 0-100."""
    progress = item.get('progress', 0)
    return progress * 100 if progress <= 1 else progress


def _tb_extract_download_url(dl_data: dict) -> str:
    """Extract the download URL from a TorBox requestdl response ('' if missing)."""
    if not (dl_data.get('success') and dl_data.get('data')):
        return ''
    data = dl_data['data']
    if isinstance(data, str):
        return data
    return data.get('download_url', data.get('url', ''))


def resolve_tb_link(url: str, tb_key: str) -> List[Tuple[str, str]]:
    """Unrestrict a link via TorBox Web Downloads.
    Creates a web download, polls until completed, then gets download URL.
    Returns [(download_url, filename)] list matching RD's return format.
    """
    if not tb_key:
        print(f"   ❌ TorBox Token required for: {url}")
        return []

    h = _get_tb_headers(tb_key)

    try:
        # Step 1: Create web download
        r = requests.post(f"{TORBOX_API_BASE}/webdl/createwebdownload",
                         json={"url": url}, headers=h, timeout=30)
        data = r.json()

        if not data.get('success'):
            err = data.get('detail', data.get('error', 'Unknown error'))
            print(f"   ❌ TorBox Web DL Error: {err}")
            return []

        webdl_id = data['data'].get('webdownload_id') or data['data'].get('id')
        if not webdl_id:
            print(f"   ❌ TorBox: No download ID returned")
            return []

        # Step 2: Poll for completion
        print(f"   ⏳ TorBox: Processing download...")

        for poll_count in range(90):  # 3 minutes max (90 * 2s)
            item = _tb_fetch_item('webdl', webdl_id, tb_key)
            if not item:
                time.sleep(2)
                continue

            status = item.get('download_state', item.get('status', ''))
            progress_pct = _tb_progress_pct(item)
            _update_torrent_progress("TB", status, progress_pct)

            if status in ['completed', 'cached', 'done']:
                filename = item.get('name', item.get('filename', 'download'))

                # Step 3: Get download URL (first/main file)
                files = item.get('files', [])
                file_id = files[0].get('id', 0) if files else 0

                dl_r = requests.get(f"{TORBOX_API_BASE}/webdl/requestdl",
                                   params={"token": tb_key, "web_download_id": webdl_id,
                                          "file_id": file_id},
                                   headers=h, timeout=30)
                download_url = _tb_extract_download_url(dl_r.json())
                if download_url:
                    print(f"   ✅ TorBox: Ready")
                    return [(download_url, sanitize_filename(filename))]

                print(f"   ❌ TorBox: Could not get download URL")
                return []

            elif status in ['error', 'failed']:
                err = item.get('error', 'Unknown error')
                print(f"   ❌ TorBox download error: {err}")
                return []

            time.sleep(2)

        print("   ❌ TorBox: Timeout waiting for download (3 min)")
        return []

    except Exception as e:
        print(f"   ❌ TorBox Resolve Error: {str(e)[:80]}")
        return []
    finally:
        _reset_progress_bar()


def resolve_tb_magnet_files(magnet_url: str, tb_key: str) -> List[DownloadTask]:
    """Add magnet to TorBox and wait for file list.
    Returns list of DownloadTask objects for each file in the torrent.
    """
    if not tb_key:
        print(f"   ❌ TorBox Token required for magnets")
        return []

    h = _get_tb_headers(tb_key)

    try:
        print("   🧲 Adding magnet to TorBox...")

        # Add magnet via createtorrent
        r = requests.post(f"{TORBOX_API_BASE}/torrents/createtorrent",
                         data={"magnet": magnet_url}, headers=h, timeout=30)
        data = r.json()

        if not data.get('success'):
            err = data.get('detail', data.get('error', 'Unknown error'))
            print(f"   ❌ TorBox Magnet Error: {err}")
            return []

        torrent_id = data['data'].get('torrent_id') or data['data'].get('id')
        torrent_name = data['data'].get('name', 'Unknown Torrent')

        if not torrent_id:
            print(f"   ❌ TorBox: No torrent ID returned")
            return []

        # Poll for torrent to be ready
        print(f"   ⏳ Waiting for torrent metadata...")
        for _ in range(60):  # 2 minutes max
            item = _tb_fetch_item('torrents', torrent_id, tb_key)
            if not item:
                time.sleep(2)
                continue

            status = item.get('download_state', item.get('status', ''))

            if status in ['completed', 'cached', 'done', 'downloading', 'uploading', 'stalled']:
                files = item.get('files', [])
                torrent_name = item.get('name', torrent_name)

                if not files:
                    print(f"   ⚠️ No files found in torrent")
                    return []

                print(f"   ✅ Found {len(files)} file(s) in: {torrent_name[:50]}")

                tasks = []
                for f in files:
                    file_id = f.get('id', 0)
                    file_name = f.get('name', f.get('short_name', f'file_{file_id}'))
                    task = _make_torrent_file_task(magnet_url, "tb_magnet_file", torrent_id,
                                                   file_id, file_name, f.get('size', 0))
                    if task:
                        tasks.append(task)

                return tasks

            elif status in ['error', 'failed', 'magnet_error']:
                print(f"   ❌ Torrent error: {status}")
                # Try to clean up
                try:
                    requests.post(f"{TORBOX_API_BASE}/torrents/controltorrent",
                                 json={"torrent_id": torrent_id, "operation": "delete"},
                                 headers=h, timeout=30)
                except Exception:
                    pass
                return []

            time.sleep(2)

        print("   ❌ Timeout waiting for torrent metadata (2 min)")
        return []

    except Exception as e:
        print(f"   ❌ TorBox Magnet Resolve Error: {str(e)[:80]}")
        return []


def resolve_tb_folder_files(url: str, tb_key: str) -> List[DownloadTask]:
    """Resolve a torbox.app/download?id=X&type=Y share link (the site's
    'Copy JDownloader Folder Links' button) into per-file queue tasks.
    The id references an item already in the TorBox account, so this only
    reads mylist - nothing new is queued on TorBox. Tasks carry the real
    filenames (so episode/TMDB matching works) and reuse the tb_magnet_file
    download pipeline.
    """
    if not tb_key:
        print(f"   ❌ TorBox Token required for: {url[:60]}")
        return []
    params = parse_qs(urlparse(url).query)
    item_id = (params.get('id') or [''])[0]
    type_param = (params.get('type') or ['torrents'])[0].lower()
    endpoint = _TB_ENDPOINT_BY_TYPE.get(type_param)
    if not item_id.isdigit() or not endpoint:
        print(f"   ❌ Unrecognised TorBox link: {url[:70]}")
        return []

    item = None
    for attempt in range(3):  # mylist can hiccup - brief retry
        item = _tb_fetch_item(endpoint, int(item_id), tb_key)
        if item:
            break
        time.sleep(2)
    if not item:
        print(f"   ❌ TorBox: item {item_id} not found in your {endpoint} list (check account/API key)")
        return []

    name = item.get('name', f'torbox_{item_id}')
    files = item.get('files') or []
    if not files:
        print(f"   ⚠️ No files listed for: {name[:50]} (still caching?)")
        return []
    print(f"   ✅ Found {len(files)} file(s) in: {name[:50]}")

    # Torrents keep the bare id so original_url matches the magnet flow;
    # usenet/webdl prefix the endpoint so requestdl later hits the right API.
    group_id = item_id if endpoint == 'torrents' else f"{endpoint}/{item_id}"
    tasks = []
    for f in files:
        file_id = f.get('id', 0)
        file_name = f.get('name', f.get('short_name', f'file_{file_id}'))
        task = _make_torrent_file_task(url, "tb_magnet_file", group_id,
                                       file_id, file_name, f.get('size', 0))
        if task:
            tasks.append(task)
    return tasks


def _resolve_tb_cdn(url: str, session: requests.Session) -> List[Tuple[str, str]]:
    """TorBox CDN links (store-*.tb-cdn.io/dld/<uuid>) have opaque UUID paths.
    Read the real filename from Content-Disposition so episode matching works;
    fall back to the URL basename. The link itself downloads directly."""
    filename = ''
    try:
        r = session.head(url, allow_redirects=True, timeout=20)
        cd = r.headers.get('content-disposition', '')
        if not cd:  # some CDNs only send headers on GET
            r = session.get(url, stream=True, allow_redirects=True, timeout=20)
            cd = r.headers.get('content-disposition', '')
            r.close()
        m = re.search(r"filename\*\s*=\s*(?:UTF-8'')?([^;]+)", cd, re.I) or \
            re.search(r'filename\s*=\s*"?([^";]+)', cd, re.I)
        if m:
            filename = sanitize_filename(unquote(m.group(1).strip().strip('"')))
    except Exception:
        pass  # naming is best-effort - the download itself still works
    if not filename:
        filename = os.path.basename(unquote(urlparse(url).path)) or "download"
    return [(url, filename)]


def convert_tb_tasks_to_parallel(tasks: List[DownloadTask], tb_key: str) -> Tuple[List[DownloadTask], List[DownloadTask]]:
    """Pre-request direct URLs for TorBox files whose item is already cached, so
    they join the parallel aria2 pool instead of downloading one-by-one.
    Returns (parallel_ready, still_sequential). Uncached items (fresh magnets)
    stay sequential - process_tb_magnet_file_tasks polls the caching there.
    link_type stays 'tb_magnet_file' so a resumed session re-requests fresh URLs.
    """
    if not tasks or not tb_key:
        return [], tasks or []
    ready: List[DownloadTask] = []
    sequential: List[DownloadTask] = []
    for group_id, file_list in _group_tasks_by_torrent(tasks).items():
        endpoint, _, item_id = group_id.rpartition('/')
        endpoint = endpoint or 'torrents'
        id_param = _TB_REQUESTDL_ID_PARAM.get(endpoint, 'torrent_id')
        item = _tb_fetch_item(endpoint, int(item_id), tb_key)
        status = (item or {}).get('download_state', (item or {}).get('status', ''))
        if not item or status not in ('completed', 'cached', 'done'):
            sequential.extend(t for _fid, t in file_list)
            continue
        print(f"   🔗 Fetching {len(file_list)} TorBox direct link(s) for parallel download...")
        for idx, (file_id, task) in enumerate(file_list):
            if cancel_requested():
                sequential.extend(t for _fid, t in file_list[idx:])
                break
            if idx:
                time.sleep(0.3)  # stay under the TorBox API rate limit
            try:
                dl_params = {"token": tb_key, id_param: int(item_id), "file_id": int(file_id)}
                if endpoint == 'webdl':
                    dl_params["web_download_id"] = int(item_id)  # older param name, harmless
                dl_r = requests.get(f"{TORBOX_API_BASE}/{endpoint}/requestdl",
                                    params=dl_params, headers=_get_tb_headers(tb_key), timeout=30)
                download_url = _tb_extract_download_url(dl_r.json())
            except Exception:
                download_url = ''
            if download_url:
                task.url = download_url
                task.filename = _strip_size_suffix(task.filename)
                ready.append(task)
            else:
                sequential.append(task)  # falls back to the sequential flow's retry
    return ready, sequential


# --- FSHARE VIP (fshare.vn) ---
FSHARE_APP_KEY = "L2S7R6ZMagggC5wWkQhX2+aDi467PPuftWUMRFSn"
FSHARE_API_URL = "https://api.fshare.vn/api"


def _fshare_api_login(email: str, password: str, session: requests.Session) -> Optional[Dict[str, str]]:
    """Login to FShare via legacy API. Returns {'token': ..., 'session_id': ...} or None."""
    try:
        data = {
            "user_email": email,
            "password": password,
            "app_key": FSHARE_APP_KEY,
        }
        resp = session.post(f"{FSHARE_API_URL}/user/login",
                           json=data,
                           headers={"User-Agent": "okhttp/3.6.0", "Content-Type": "application/json"},
                           timeout=REQUEST_TIMEOUT)
        result = resp.json()
        if result.get("code") == 200 and result.get("token"):
            return {"token": result["token"], "session_id": result.get("session_id", "")}
        else:
            return None
    except Exception:
        return None


def _fshare_api_get_download_link(url: str, token: str, session: requests.Session) -> Optional[str]:
    """Get direct download link from FShare API. Returns URL string or None."""
    try:
        data = {"token": token, "url": url}
        resp = session.post(f"{FSHARE_API_URL}/session/download",
                           json=data,
                           headers={"User-Agent": "okhttp/3.6.0", "Content-Type": "application/json"},
                           timeout=REQUEST_TIMEOUT)
        if resp.status_code == 200:
            result = resp.json()
            download_url = result.get("location") or result.get("url") or result.get("download")
            if download_url and download_url.startswith("http"):
                return download_url
        return None
    except Exception:
        return None


def _fshare_api_list_folder(url: str, token: str, session: requests.Session) -> List[Dict[str, Any]]:
    """List files in an FShare folder via API. Returns list of file info dicts."""
    try:
        # Extract folder code from URL
        match = re.search(r'fshare\.vn/folder/([a-zA-Z0-9]+)', url)
        if not match:
            return []
        folder_code = match.group(1)

        # FShare API folder listing
        page = 1
        all_files = []
        while True:
            data = {"token": token, "url": url, "dirOnly": 0, "pageIndex": page}
            resp = session.post(f"{FSHARE_API_URL}/fileops/listDir",
                               json=data,
                               headers={"User-Agent": "okhttp/3.6.0", "Content-Type": "application/json"},
                               timeout=REQUEST_TIMEOUT)
            if resp.status_code != 200:
                break
            result = resp.json()
            items = result if isinstance(result, list) else result.get("items", result.get("data", []))
            if not items:
                break
            for item in items:
                if item.get("type") == 1:  # type 1 = file (not subfolder)
                    all_files.append({
                        "name": item.get("name", "unknown"),
                        "url": f"https://www.fshare.vn/file/{item.get('linkcode', '')}",
                        "size": item.get("size", 0),
                    })
            # Check if there are more pages
            if len(items) < 50:  # Assume page size is ~50
                break
            page += 1
        return all_files
    except Exception:
        return []


def _fshare_extract_filename(url: str, session: requests.Session) -> str:
    """Extract filename from an FShare file page by scraping the HTML."""
    try:
        resp = session.get(url, timeout=REQUEST_TIMEOUT,
                          headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
        if resp.status_code == 200:
            # Try to extract filename from the page title or file info section
            title_match = re.search(r'<title>([^<]+)</title>', resp.text)
            if title_match:
                title = title_match.group(1).strip()
                # FShare titles are typically "filename - Fshare" or just "filename"
                title = re.sub(r'\s*[-|]\s*[Ff]share.*$', '', title).strip()
                if title and title.lower() not in ['fshare', 'fshare.vn', '']:
                    return sanitize_filename(title)
            # Try data attribute or download button text
            name_match = re.search(r'class="file-name[^"]*"[^>]*>([^<]+)<', resp.text)
            if name_match:
                return sanitize_filename(name_match.group(1).strip())
    except Exception:
        pass
    # Fallback: extract from URL
    match = re.search(r'fshare\.vn/file/([a-zA-Z0-9]+)', url)
    return f"fshare_{match.group(1)}" if match else "fshare_download"


def save_fshare_cookies(session: requests.Session):
    """Save FShare session cookies to disk for reuse across runs."""
    try:
        cookies = requests.utils.dict_from_cookiejar(session.cookies)
        with open(FSHARE_COOKIES_FILE, 'w', encoding='utf-8') as f:
            json.dump(cookies, f)
    except Exception as e:
        print(f"   ⚠️ Could not save FShare cookies: {e}")


def load_fshare_cookies(session: requests.Session) -> bool:
    """Load FShare session cookies from disk if they exist."""
    try:
        if FSHARE_COOKIES_FILE.exists():
            with open(FSHARE_COOKIES_FILE, 'r', encoding='utf-8') as f:
                cookies = json.load(f)
            session.cookies.update(requests.utils.cookiejar_from_dict(cookies))
            return True
    except Exception as e:
        print(f"   ⚠️ Could not load FShare cookies: {e}")
    return False


def _is_fshare_logged_in(session: requests.Session) -> bool:
    """Verify if FShare session is active by requesting the login page."""
    try:
        resp = session.get("https://www.fshare.vn/site/login",
                           headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                           timeout=10,
                           allow_redirects=True)
        return "/site/login" not in resp.url
    except Exception:
        return False


def _fshare_web_login(email: str, password: str, session: requests.Session) -> bool:
    """Login to FShare via web interface. Returns True on success."""
    try:
        # Get the login page to obtain CSRF token and session cookie
        login_url = "https://www.fshare.vn/site/login"
        login_page = session.get(login_url,
                                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                                timeout=REQUEST_TIMEOUT)

        # Check if CAPTCHA is present on page load
        if 'robot' in login_page.text or 'phép tính' in login_page.text:
            print(f"   ⚠️ FShare: Robot verification (CAPTCHA) detected on login page. Please log in to fshare.vn in your web browser first to clear the challenge.")
            return False

        # Extract CSRF token - FShare uses "_csrf-app" as the parameter name
        # Method 1: From hidden input field (most reliable)
        csrf_input = re.search(r'name="(_csrf-app)"\s+value="([^"]+)"', login_page.text)
        if csrf_input:
            csrf_param = csrf_input.group(1)
            csrf_token = csrf_input.group(2)
        else:
            # Method 2: From meta tags
            csrf_param_meta = re.search(r'name="csrf-param"\s+content="([^"]+)"', login_page.text)
            csrf_token_meta = re.search(r'name="csrf-token"\s+content="([^"]+)"', login_page.text)
            csrf_param = csrf_param_meta.group(1) if csrf_param_meta else "_csrf-app"
            csrf_token = csrf_token_meta.group(1) if csrf_token_meta else ""

        if not csrf_token:
            print(f"   ⚠️ FShare: Could not extract CSRF token from login page")
            return False

        print(f"   ℹ️ FShare: Extracted CSRF token successfully ({csrf_param}={csrf_token[:15]}...)")

        # Submit login form
        login_data = {
            csrf_param: csrf_token,
            "LoginForm[email]": email,
            "LoginForm[password]": password,
            "LoginForm[rememberMe]": "0",
        }

        resp = session.post(login_url,
                           data=login_data,
                           headers={
                               "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                               "Referer": login_url,
                               "Content-Type": "application/x-www-form-urlencoded",
                           },
                           timeout=REQUEST_TIMEOUT,
                           allow_redirects=True)

        print(f"   ℹ️ FShare: Login POST status code: {resp.status_code}")
        print(f"   ℹ️ FShare: Response URL after redirect: {resp.url}")

        # Check if login succeeded:
        # - Failed login: stays on /site/login and contains LoginForm fields
        # - Successful login: redirects away from /site/login (e.g. to homepage or dashboard)
        if '/site/login' not in resp.url:
            print(f"   ✅ FShare: Redirected away from login page to {resp.url}")
            save_fshare_cookies(session)
            return True

        # If still on login page, check if the login form is gone (another success indicator)
        if 'LoginForm[email]' not in resp.text:
            print(f"   ✅ FShare: LoginForm[email] not found in response text. Assuming logged in.")
            save_fshare_cookies(session)
            return True

        # Check if CAPTCHA is present in failed POST response
        if 'robot' in resp.text or 'phép tính' in resp.text:
            print(f"   ⚠️ FShare: Robot verification (CAPTCHA) detected. Please log in to fshare.vn in your web browser first to clear the challenge.")

        # Let's print out potential errors shown on the page (mdc-text-field-helper-line or error classes)
        val_msg_match = re.search(r'class="[^"]*validation-msg[^"]*"[^>]*>([^<]+)', resp.text)
        if val_msg_match:
            print(f"   ⚠️ FShare login page error: {val_msg_match.group(1).strip()}")
        else:
            error_match = re.search(r'class="[^"]*error[^"]*"[^>]*>([^<]+)', resp.text, re.IGNORECASE)
            if error_match and error_match.group(1).strip():
                print(f"   ⚠️ FShare login page error: {error_match.group(1).strip()}")
            else:
                # Let's check for yii validation errors
                yii_errors = re.findall(r'class="help-block"[^>]*>([^<]+)', resp.text)
                if yii_errors:
                    print(f"   ⚠️ FShare validation errors: {yii_errors}")
                else:
                    invalid_fields = re.findall(r'class="[^"]*mdc-text-field--invalid[^"]*"', resp.text)
                    if invalid_fields:
                        print(f"   ⚠️ FShare login page has invalid input fields indicator")

        # Delete cookies on failure
        if FSHARE_COOKIES_FILE.exists():
            try:
                FSHARE_COOKIES_FILE.unlink()
            except Exception:
                pass
        return False
    except Exception as e:
        print(f"   ❌ FShare login exception: {str(e)}")
        # Delete cookies on failure
        if FSHARE_COOKIES_FILE.exists():
            try:
                FSHARE_COOKIES_FILE.unlink()
            except Exception:
                pass
        return False


def _fshare_web_get_download_link(url: str, session: requests.Session) -> Optional[str]:
    """Get direct download link from FShare file page (requires logged-in session).

    FShare's download mechanism works via an AJAX POST to /download/get with the
    file's linkcode and CSRF token. The response is JSON: {url: "...", wait_time: N}.
    For VIP users, wait_time is 0 and url is the direct download link.
    """
    try:
        # Step 1: Visit the file page to get CSRF token and linkcode
        resp = session.get(url,
                          headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                          timeout=REQUEST_TIMEOUT)

        if resp.status_code != 200:
            print(f"      🔍 File page returned status {resp.status_code}")
            return None

        # Check for password protection
        if 'password' in resp.text.lower() and 'FilePasswordForm' in resp.text:
            print(f"   ⚠️ FShare: File is password-protected (not supported)")
            return None

        # Extract CSRF token from the #form-download hidden input
        csrf_input = re.search(r'name="(_csrf-app)"\s+value="([^"]+)"', resp.text)
        if csrf_input:
            csrf_param = csrf_input.group(1)
            csrf_token = csrf_input.group(2)
        else:
            # Fallback to meta tags
            csrf_param_meta = re.search(r'name="csrf-param"\s+content="([^"]+)"', resp.text)
            csrf_token_meta = re.search(r'name="csrf-token"\s+content="([^"]+)"', resp.text)
            csrf_param = csrf_param_meta.group(1) if csrf_param_meta else "_csrf-app"
            csrf_token = csrf_token_meta.group(1) if csrf_token_meta else ""

        if not csrf_token:
            print(f"      🔍 No CSRF token found on file page (may not be logged in)")
            return None

        # Extract linkcode from the form or URL
        linkcode_input = re.search(r'name="linkcode"\s+value="([^"]+)"', resp.text)
        if linkcode_input:
            linkcode = linkcode_input.group(1)
        else:
            # Fallback: extract from URL
            linkcode_match = re.search(r'fshare\.vn/file/([a-zA-Z0-9]+)', url)
            if not linkcode_match:
                return None
            linkcode = linkcode_match.group(1)

        # Step 2: POST to /download/get (the AJAX endpoint used by download.js)
        download_data = {
            csrf_param: csrf_token,
            "linkcode": linkcode,
            "withFcode5": "0",
        }

        dl_resp = session.post("https://www.fshare.vn/download/get",
                              data=download_data,
                              headers={
                                  "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                                  "Referer": url,
                                  "X-Requested-With": "XMLHttpRequest",  # Mark as AJAX request
                              },
                              timeout=60)

        if dl_resp.status_code == 200:
            try:
                result = dl_resp.json()
                if "url" in result and result["url"]:
                    download_url = result["url"]
                    wait_time = result.get("wait_time", 0)
                    if wait_time > 0:
                        print(f"      ⏳ Wait time {wait_time}s (free account speed limit)")
                    return download_url
                elif result.get("policydownload") or result.get("policydowload"):
                    # FShare policy restriction (note: FShare API has a typo 'policydowload')
                    print(f"      ❌ FShare download policy restriction")
                    return "FSHARE_LIMIT_REACHED"
                elif "errors" in result:
                    errors = result["errors"]
                    if "linkcode" in errors:
                        print(f"      ❌ {errors['linkcode'][0]}")
                    elif "fcode" in errors:
                        print(f"      ❌ {errors['fcode'][0]}")
                    else:
                        print(f"      ❌ Errors: {errors}")
                else:
                    print(f"      🔍 Unexpected response: {str(result)[:200]}")
            except (ValueError, KeyError):
                print(f"      🔍 Non-JSON response from /download/get: {dl_resp.text[:200]}")
        else:
            print(f"      🔍 /download/get returned status {dl_resp.status_code}")

        return None
    except Exception as e:
        print(f"   ❌ FShare download error: {str(e)[:80]}")
        return None


# Cached FShare web session — reused across all links in a batch to avoid repeated logins
_fshare_cached_session: Optional[requests.Session] = None
_fshare_cached_session_email: str = ""
_fshare_cached_session_time: float = 0  # time.time() when session was last verified


def _get_fshare_web_session(email: str, password: str) -> Optional[requests.Session]:
    """Get or create a cached FShare web session. Logs in only once per batch."""
    global _fshare_cached_session, _fshare_cached_session_email, _fshare_cached_session_time

    # If we have a cached session for the same email, trust it if recently verified (<5 min)
    if _fshare_cached_session and _fshare_cached_session_email == email:
        elapsed = time.time() - _fshare_cached_session_time
        if elapsed < 300:  # Trust cached session for 5 minutes without re-verifying
            print(f"   ✅ FShare: Reusing active session (skipped login)")
            return _fshare_cached_session
        # Session is old, verify it's still active
        if _is_fshare_logged_in(_fshare_cached_session):
            print(f"   ✅ FShare: Reusing active session (skipped login)")
            _fshare_cached_session_time = time.time()
            return _fshare_cached_session
        else:
            print(f"   ℹ️ FShare: Cached session expired, logging in again...")
            _fshare_cached_session = None

    # Create a new session
    session = requests.Session()

    # Try to load saved cookies from disk
    if load_fshare_cookies(session):
        if _is_fshare_logged_in(session):
            print(f"   ✅ FShare: Restored saved session (skipped login)")
            _fshare_cached_session = session
            _fshare_cached_session_email = email
            _fshare_cached_session_time = time.time()
            return session

    # Need a fresh login
    if _fshare_web_login(email, password, session):
        _fshare_cached_session = session
        _fshare_cached_session_email = email
        _fshare_cached_session_time = time.time()
        return session

    # Login failed
    _fshare_cached_session = None
    return None


def resolve_fshare(url: str, email: str, password: str) -> List[Tuple[str, str]]:
    """Resolve FShare URL to direct download link(s) via web scraping.

    Supports both file URLs (fshare.vn/file/...) and folder URLs (fshare.vn/folder/...).
    Uses a cached session to avoid repeated logins when resolving multiple links.
    """
    if not email or not password:
        print(f"   ❌ FShare credentials required (set in Settings)")
        return []

    # Determine if this is a folder or file URL
    is_folder = '/folder/' in url

    results: List[Tuple[str, str]] = []

    print(f"   🇻🇳 Resolving FShare: {url[:60]}...")
    session = _get_fshare_web_session(email, password)
    if not session:
        print(f"   ❌ FShare: Login failed — click Resolve Links again to retry")
        return []

    if is_folder:
        # Use FShare's internal web API to list folder contents
        try:
            # Extract linkcode from URL (e.g., /folder/ABC123XYZ -> ABC123XYZ)
            linkcode_match = re.search(r'/folder/([a-zA-Z0-9]+)', url)
            if not linkcode_match:
                print(f"   ❌ FShare: Could not extract folder linkcode from URL")
                return []
            linkcode = linkcode_match.group(1)

            all_files = []
            page = 1
            per_page = 50

            while True:
                api_url = f"https://www.fshare.vn/api/v3/files/folder?linkcode={linkcode}&sort=type,name&page={page}&per-page={per_page}"
                resp = session.get(api_url,
                                   headers={
                                       "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                                       "Accept": "application/json",
                                       "X-Requested-With": "XMLHttpRequest",
                                       "Referer": url,
                                   },
                                   timeout=REQUEST_TIMEOUT)

                if resp.status_code != 200:
                    print(f"   ❌ FShare folder API returned status {resp.status_code}")
                    break

                try:
                    data = resp.json()
                except ValueError:
                    print(f"   ❌ FShare folder API returned non-JSON response")
                    break

                items = data if isinstance(data, list) else data.get("items", data.get("data", []))
                if not items:
                    break

                for item in items:
                    if isinstance(item, dict):
                        # FShare: type=1 is file, type=0 is folder
                        item_type = item.get("type")
                        if item_type == 0:
                            continue  # Skip sub-folders

                        name = item.get("name", "")
                        item_linkcode = item.get("linkcode", "")
                        size = item.get("size", 0)

                        if name and item_linkcode:
                            file_url = f"https://www.fshare.vn/file/{item_linkcode}"
                            all_files.append({"url": file_url, "name": name, "size": int(size) if size else 0})

                # Check pagination via 'links' dict
                links = data.get("links", {}) if isinstance(data, dict) else {}
                last_link = links.get("last", "")
                has_more = False

                if last_link:
                    last_page_match = re.search(r'page=(\d+)', last_link)
                    if last_page_match:
                        total_pages = int(last_page_match.group(1))
                        has_more = page < total_pages

                # Fallback: if we got exactly per_page items, there are likely more pages
                if not has_more and len(items) >= per_page:
                    has_more = True

                if not has_more:
                    break
                page += 1
                time.sleep(0.5)  # Rate limit between pages

            if all_files:
                total = len(all_files)
                print(f"   📁 FShare folder: {total} file(s) listed")
                print(f"   💡 Download links will be resolved when you click 'Start Download'")
                print(f"   💡 Remove unwanted files from the queue first to save your daily download limit")
                for f_info in all_files:
                    file_url = f_info["url"]
                    filename = f_info["name"]
                    results.append((file_url, sanitize_filename(filename)))
                return results
            else:
                print(f"   ⚠️ FShare: No files found in folder (folder may be empty or require login)")
        except Exception as e:
            print(f"   ❌ FShare folder error: {str(e)[:80]}")
        return []
    else:
        # Single file via web
        filename = _fshare_extract_filename(url, session)
        dl_link = _fshare_web_get_download_link(url, session)
        if dl_link and dl_link != "FSHARE_LIMIT_REACHED":
            print(f"   ✅ FShare (web): {filename}")
            return [(dl_link, sanitize_filename(filename))]
        elif dl_link == "FSHARE_LIMIT_REACHED":
            print(f"   🛑 FShare daily download limit reached — try again tomorrow")
            return []
        else:
            print(f"   ❌ FShare: Could not extract download link — VIP account may be required")
            return []


def resolve_all_links(
    urls: List[str],
    session: requests.Session,
    tokens: dict,
    rd_key: str,
    tb_key: str = "",
    debrid_service: str = "rd",
    fshare_email: str = "",
    fshare_password: str = ""
) -> Tuple[List[DownloadTask], List[str], List[str], List[str]]:
    """
    Pre-resolve all links into DownloadTasks.
    Returns: (parallel_tasks, youtube_urls, mega_urls, debrid_urls)
    debrid_service: 'rd', 'tb', or 'none'

    Independent HTTP resolvers (Gofile/Pixeldrain and, when no debrid service is
    active, MediaFire/1fichier) run concurrently. Rate-limited services (debrid
    APIs, FShare) stay sequential. Results keep the original URL order.
    """
    global _rd_magnet_delay
    _rd_magnet_delay = 0  # Reset adaptive pacing for each new batch

    parallel_tasks: List[DownloadTask] = []
    youtube_urls: List[str] = []
    mega_urls: List[str] = []
    debrid_urls: List[str] = []

    rd_key = (rd_key or "").strip()
    tb_key = (tb_key or "").strip()

    # Determine which debrid key is active
    has_debrid = bool((debrid_service == 'rd' and rd_key) or (debrid_service == 'tb' and tb_key))

    classified = [(url, _classify_url(url, has_debrid)) for url in urls]

    # Kick off independent resolvers concurrently (keyed by position - URLs may repeat)
    futures = {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        for i, (url, kind) in enumerate(classified):
            if kind == 'gofile':
                futures[i] = executor.submit(resolve_gofile, url, session, tokens)
            elif kind == 'pixeldrain':
                futures[i] = executor.submit(resolve_pixeldrain, url, session)
            elif kind == 'mediafire' and not has_debrid:
                futures[i] = executor.submit(resolve_mediafire, url, session)
            elif kind == '1fichier' and not has_debrid:
                futures[i] = executor.submit(resolve_1fichier, url, session)
            elif kind == 'tb_cdn':
                futures[i] = executor.submit(_resolve_tb_cdn, url, session)

        for i, (url, kind) in enumerate(classified):
            if kind == 'transfer':
                mega_urls.append(url)
            elif kind == 'mega':
                if debrid_service == 'rd' and rd_key:
                    # Try RD for MEGA (handles all URL formats)
                    resolved = resolve_rd_link(url, rd_key)
                    if resolved:
                        for u, n in resolved:
                            parallel_tasks.append(DownloadTask(
                                url=u, filename=n, source="mega", link_type="rd",
                                original_url=url
                            ))
                    else:
                        # RD failed - fall back to megadl
                        print(f"   ⤴️ Falling back to megadl for: {url[:60]}...")
                        mega_urls.append(url)
                elif debrid_service == 'tb' and tb_key:
                    # Try TorBox for MEGA via web download
                    resolved = resolve_tb_link(url, tb_key)
                    if resolved:
                        for u, n in resolved:
                            parallel_tasks.append(DownloadTask(
                                url=u, filename=n, source="mega", link_type="tb",
                                original_url=url
                            ))
                    else:
                        print(f"   ⤴️ Falling back to megadl for: {url[:60]}...")
                        mega_urls.append(url)
                else:
                    mega_urls.append(url)
            elif kind == 'stream':
                youtube_urls.append(url)
            elif kind == 'gofile':
                for u, n in futures[i].result():
                    parallel_tasks.append(DownloadTask(
                        url=u, filename=n, source="gofile", link_type="gofile",
                        cookie=tokens.get('token'), original_url=url  # Store original for re-resolve
                    ))
            elif kind == 'pixeldrain':
                for u, n in futures[i].result():
                    parallel_tasks.append(DownloadTask(
                        url=u, filename=n, source="pixeldrain", link_type="pixeldrain",
                        original_url=url  # Store original for re-resolve
                    ))
            elif kind in ('mediafire', '1fichier'):
                # Prefer active debrid service, fall back to the direct resolver
                if debrid_service == 'rd' and rd_key:
                    resolved = resolve_rd_link(url, rd_key)
                    link_type = "rd"
                elif debrid_service == 'tb' and tb_key:
                    resolved = resolve_tb_link(url, tb_key)
                    link_type = "tb"
                else:
                    resolved = futures[i].result()
                    link_type = kind
                for u, n in resolved:
                    parallel_tasks.append(DownloadTask(
                        url=u, filename=n, source=kind, link_type=link_type,
                        original_url=url
                    ))
            elif kind == 'magnet':
                # Resolve magnet to individual files via active debrid service
                if debrid_service == 'rd' and rd_key:
                    # Adaptive pacing: delay only after a rate-limit has been hit
                    if _rd_magnet_delay > 0:
                        time.sleep(_rd_magnet_delay)
                    parallel_tasks.extend(resolve_magnet_files(url, rd_key))
                elif debrid_service == 'tb' and tb_key:
                    parallel_tasks.extend(resolve_tb_magnet_files(url, tb_key))
                else:
                    print(f"   ❌ Debrid token required for magnet links (select Real-Debrid or TorBox)")
            elif kind == 'tb_folder':
                # torbox.app share links always resolve via TorBox regardless of the toggle
                parallel_tasks.extend(resolve_tb_folder_files(url, tb_key))
            elif kind == 'tb_cdn':
                for u, n in futures[i].result():
                    parallel_tasks.append(DownloadTask(
                        url=u, filename=n, source="torbox", link_type="direct",
                        original_url=url
                    ))
            elif kind == 'rd_direct':
                # RD direct links - always use RD regardless of the debrid toggle
                resolved = resolve_rd_link(url, rd_key)
                for u, n in resolved:
                    parallel_tasks.append(DownloadTask(
                        url=u, filename=n, source="rd", link_type="rd",
                        original_url=url  # Store original for re-resolve
                    ))
            elif kind == 'fshare':
                # FShare file or folder links - resolve with VIP account
                resolved = resolve_fshare(url, fshare_email, fshare_password)
                for u, n in resolved:
                    parallel_tasks.append(DownloadTask(
                        url=u, filename=n, source="fshare", link_type="fshare",
                        original_url=url
                    ))
                if resolved:
                    time.sleep(1)  # Rate limit between FShare link resolutions
            elif kind == 'debrid_host':
                # Route through active debrid service for supported premium hosts
                if debrid_service == 'rd' and rd_key:
                    resolved = resolve_rd_link(url, rd_key)
                    for u, n in resolved:
                        parallel_tasks.append(DownloadTask(
                            url=u, filename=n, source="rd_host", link_type="rd",
                            original_url=url
                        ))
                elif debrid_service == 'tb' and tb_key:
                    resolved = resolve_tb_link(url, tb_key)
                    for u, n in resolved:
                        parallel_tasks.append(DownloadTask(
                            url=u, filename=n, source="tb_host", link_type="tb",
                            original_url=url
                        ))
            elif kind == 'debrid_generic':
                # Other links through debrid - try unrestricting
                debrid_urls.append(url)
            else:
                # Direct URL (including archive.org/download/ links)
                filename = os.path.basename(unquote(urlparse(url).path)) or "download"
                source = "archive" if url_matches_host(url, ('archive.org',)) else "direct"
                parallel_tasks.append(DownloadTask(
                    url=url, filename=filename, source=source, link_type="direct"
                ))

    return parallel_tasks, youtube_urls, mega_urls, debrid_urls
