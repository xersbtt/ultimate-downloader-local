"""
Ultimate Downloader Local - TMDB Metadata Matching

Matches filenames against TMDB at queue time for canonical show/movie names,
automatic year detection, and absolute-episode -> season mapping. Fully
optional: with no API key (or no match) behaviour is identical to plain
filename parsing, and Force Name always wins.

Configure via the TMDB_API_KEY environment variable / .env entry (or the GUI
Settings panel, which writes the same .env key). Toggle with the
"tmdb_enabled" setting.
"""
import difflib
import json
import os
import re
from typing import Dict, List, Optional, Tuple

import requests

from .config import (
    TMDB_API_BASE, TMDB_MATCH_THRESHOLD, TMDB_QUERY_CACHE_MAX, TMDB_CACHE_FILE,
    TMDB_CLEARED, REQUEST_TIMEOUT, get_token,
)
from .models import get_setting
from .utils import sanitize_filename, clean_show_name, _strip_size_suffix, detect_episode_info

# filename-key -> match dict for the current batch (populated by analyze_batch_metadata)
_tmdb_match_cache: Dict[str, dict] = {}
# (kind|query|year) -> match-or-None, persisted to TMDB_CACHE_FILE across sessions
_tmdb_query_cache: Dict[str, Optional[dict]] = {}
_tmdb_query_cache_loaded = False


def tmdb_is_enabled() -> bool:
    """TMDB matching is active when the setting is on and an API key is configured."""
    return bool(get_setting("tmdb_enabled", True)) and bool(get_token("TMDB_API_KEY").strip())


def _tmdb_get(path: str, params: dict) -> Optional[dict]:
    """GET a TMDB v3 endpoint. Returns parsed JSON or None on any failure."""
    try:
        full_params = dict(params, api_key=get_token("TMDB_API_KEY").strip())
        r = requests.get(f"{TMDB_API_BASE}{path}", params=full_params, timeout=REQUEST_TIMEOUT)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


def _tmdb_similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.casefold().strip(), b.casefold().strip()).ratio()


def _load_tmdb_query_cache():
    global _tmdb_query_cache, _tmdb_query_cache_loaded
    if _tmdb_query_cache_loaded:
        return
    _tmdb_query_cache_loaded = True
    try:
        if TMDB_CACHE_FILE.exists():
            with open(TMDB_CACHE_FILE, 'r', encoding='utf-8') as f:
                _tmdb_query_cache = json.load(f)
    except Exception:
        _tmdb_query_cache = {}  # Corrupt/unreadable cache — start fresh


def _save_tmdb_query_cache():
    try:
        if len(_tmdb_query_cache) > TMDB_QUERY_CACHE_MAX:
            for k in list(_tmdb_query_cache)[:len(_tmdb_query_cache) - TMDB_QUERY_CACHE_MAX]:
                del _tmdb_query_cache[k]
        with open(TMDB_CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump(_tmdb_query_cache, f)
    except Exception:
        pass  # Cache is best-effort


def _tmdb_alt_titles(kind: str, tmdb_id: int) -> List[str]:
    """Alternative titles for a result (romaji anime titles live here)."""
    data = _tmdb_get(f"/{kind}/{tmdb_id}/alternative_titles", {})
    if not data:
        return []
    entries = data.get('results') or data.get('titles') or []  # tv uses 'results', movie 'titles'
    return [e.get('title', '') for e in entries if e.get('title')]


def _tmdb_fetch_tv_seasons(tv_id: int) -> Dict[str, int]:
    """{season_number(str): episode_count}, specials (season 0) excluded.
    Keys are strings because the dict round-trips through the JSON cache."""
    data = _tmdb_get(f"/tv/{tv_id}", {})
    seasons = {}
    for s in (data or {}).get('seasons', []):
        num = s.get('season_number', 0)
        count = s.get('episode_count', 0)
        if num > 0 and count > 0:
            seasons[str(num)] = count
    return seasons


def _tmdb_search(kind: str, query: str, year: Optional[str]) -> Optional[dict]:
    """Search TMDB ('tv' or 'movie') with a similarity gate. Uses the persistent
    query cache (misses cached as None so they aren't re-queried)."""
    _load_tmdb_query_cache()
    cache_key = f"{kind}|{query.casefold()}|{year or ''}"
    if cache_key in _tmdb_query_cache:
        return _tmdb_query_cache[cache_key]

    params = {'query': query, 'include_adult': 'false'}
    if year:
        params['first_air_date_year' if kind == 'tv' else 'year'] = year
    data = _tmdb_get(f"/search/{kind}", params)
    results = (data or {}).get('results') or []
    if not results and year:
        # Filename years are often wrong (encode year, not release year) — retry without
        data = _tmdb_get(f"/search/{kind}", {'query': query, 'include_adult': 'false'})
        results = (data or {}).get('results') or []

    match = None
    for r in results[:5]:
        name = r.get('name') or r.get('title') or ''
        orig = r.get('original_name') or r.get('original_title') or ''
        score = max(_tmdb_similarity(query, name), _tmdb_similarity(query, orig))
        if score >= TMDB_MATCH_THRESHOLD:
            match = r
            break
    if match is None and results:
        # Romaji queries score poorly against localized/original names but live in
        # alternative titles — check them for the top result only
        top = results[0]
        if any(_tmdb_similarity(query, alt) >= TMDB_MATCH_THRESHOLD
               for alt in _tmdb_alt_titles(kind, top['id'])):
            match = top

    normalized = _tmdb_normalize(kind, match) if match is not None else None
    _tmdb_query_cache[cache_key] = normalized
    return normalized


def _tmdb_normalize(kind: str, result: dict) -> dict:
    """Normalize a TMDB tv/movie result (from search or a /{kind}/{id} fetch) to the
    match dict used everywhere: {type, id, name, year[, seasons]}. A full /tv/{id}
    response already carries 'seasons'; search results don't, so those are fetched."""
    name = result.get('name') or result.get('title') or ''
    date = result.get('first_air_date') or result.get('release_date') or ''
    normalized = {
        'type': kind,
        'id': result['id'],
        'name': sanitize_filename(name) or 'Unknown',
        'year': date[:4] if date else '',
    }
    if kind == 'tv':
        if 'seasons' in result:
            seasons = {}
            for s in result.get('seasons', []):
                num, count = s.get('season_number', 0), s.get('episode_count', 0)
                if num > 0 and count > 0:
                    seasons[str(num)] = count
            normalized['seasons'] = seasons
        else:
            normalized['seasons'] = _tmdb_fetch_tv_seasons(result['id'])
    return normalized


def _tmdb_fetch_by_id(kind: str, tmdb_id) -> Optional[dict]:
    """Fetch a specific tv/movie by TMDB id and normalize it (None if not found)."""
    data = _tmdb_get(f"/{kind}/{tmdb_id}", {})
    if not data or 'id' not in data:
        return None
    return _tmdb_normalize(kind, data)


def resolve_tmdb_override(text: str) -> Optional[dict]:
    """Resolve a manual correction string to a match dict. Accepts a themoviedb.org
    URL, a 'tv:12345' / 'movie:12345' id, or free text (searched via /search/multi).
    Does NOT touch the auto-search query cache."""
    text = text.strip()
    if not text:
        return None
    url_m = re.search(r'themoviedb\.org/(tv|movie)/(\d+)', text)
    if url_m:
        return _tmdb_fetch_by_id(url_m.group(1), url_m.group(2))
    id_m = re.match(r'(?i)(tv|movie)\s*[:=]\s*(\d+)$', text)
    if id_m:
        return _tmdb_fetch_by_id(id_m.group(1).lower(), id_m.group(2))
    # Free text — multi search returns tv/movie/person with a media_type tag
    data = _tmdb_get("/search/multi", {'query': text, 'include_adult': 'false'})
    for r in (data or {}).get('results', []):
        if r.get('media_type') in ('tv', 'movie'):
            return _tmdb_normalize(r['media_type'], r)
    return None


def apply_tmdb_overrides(tasks):
    """Write each task's manual TMDB override into the match cache, overriding any
    auto-match. Called after analyze_batch_metadata at every entry point so manual
    corrections survive Quick Download and resume."""
    for t in tasks:
        ov = getattr(t, 'tmdb_override', None)
        if ov is None or not t.filename:
            continue
        key = _strip_size_suffix(sanitize_filename(t.filename))
        if ov == TMDB_CLEARED:
            _tmdb_match_cache.pop(key, None)  # force regex fallback
        else:
            _tmdb_match_cache[key] = ov


def set_tmdb_match(filename: str, match: Optional[dict]):
    """Set (or clear with None) the batch match for one filename (GUI Fix Match)."""
    key = _strip_size_suffix(sanitize_filename(filename))
    if match is None:
        _tmdb_match_cache.pop(key, None)
    else:
        _tmdb_match_cache[key] = match


def _map_absolute_episode(episode: int, seasons: Dict[str, int]) -> Tuple[int, int]:
    """Convert an absolute episode number to (season, episode) using per-season
    counts. Returns (1, episode) unchanged when mapping doesn't apply — including
    episodes beyond TMDB's known total (a season TMDB hasn't listed yet)."""
    if not seasons:
        return (1, episode)
    order = sorted(seasons, key=lambda k: int(k))
    total = sum(seasons[k] for k in order)
    if episode <= seasons.get('1', 0) or episode > total:
        return (1, episode)
    remaining = episode
    for k in order:
        if remaining <= seasons[k]:
            return (int(k), remaining)
        remaining -= seasons[k]
    return (1, episode)


def get_tmdb_match(filename: str) -> Optional[dict]:
    """Batch-cached TMDB match for a filename (None when disabled or unmatched)."""
    if not tmdb_is_enabled():
        return None
    return _tmdb_match_cache.get(_strip_size_suffix(sanitize_filename(filename)))


def analyze_batch_metadata(filenames: List[str], show_name_override: str = "",
                           category_override: str = "Auto") -> int:
    """Match a batch of filenames against TMDB. Populates the match cache keyed
    by the stripped+sanitized filename. One search per distinct (kind, query, year).
    Returns the number of files matched."""
    _tmdb_match_cache.clear()
    if not tmdb_is_enabled() or not filenames:
        return 0
    if (show_name_override or "").strip():
        return 0  # Force Name wins — don't spend lookups that would be ignored

    queries: Dict[Tuple[str, str, Optional[str]], List[str]] = {}
    for fname in filenames:
        key = _strip_size_suffix(sanitize_filename(fname))
        info = detect_episode_info(key)
        if category_override == 'Movie':
            kind = 'movie'
        elif category_override == 'Series':
            kind = 'tv'
        else:
            kind = 'tv' if info['episode_detected'] else 'movie'
        year_m = re.search(r'\b(19|20)\d{2}\b', key)
        year = year_m.group(0) if year_m else None
        if kind == 'tv':
            query = info['show_name']
        else:
            query = clean_show_name(key[:year_m.start()]) if year_m else clean_show_name(os.path.splitext(key)[0])
        if not query or query == 'Unknown Show':
            continue
        queries.setdefault((kind, query, year), []).append(key)

    matched = 0
    had_error = False
    for (kind, query, year), keys in queries.items():
        try:
            match = _tmdb_search(kind, query, year)
        except Exception:
            had_error = True
            match = None
        if match:
            for key in keys:
                _tmdb_match_cache[key] = match
                matched += 1
    _save_tmdb_query_cache()
    if had_error:
        print("   ⚠️ TMDB: some lookups failed — falling back to filename parsing")
    return matched
