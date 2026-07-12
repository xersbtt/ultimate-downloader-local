"""
Ultimate Downloader Local - Utility Functions
"""
import os
import re
from pathlib import Path
from typing import Tuple, Optional, Dict, List, Any
from urllib.parse import unquote

from .config import DOWNLOAD_BASE, TV_PATH, MOVIE_PATH, YOUTUBE_PATH, MIN_FILE_SIZE_MB, KEEP_EXTENSIONS


def sanitize_filename(name: str) -> str:
    """Remove invalid characters from filename."""
    name = unquote(name)
    name = re.sub(r'[<>:"/\\|?*]', '_', name) 
    name = re.sub(r'[\s_]+', ' ', name).strip()
    return name


def clean_show_name(name: str) -> str:
    """Clean up show name by removing common prefixes and tags.
    
    Stops stripping leading brackets when content contains spaces (multi-word = show name).
    """
    # Strip leading single-word bracket tags (e.g., [1080P], [HEVC-10b])
    while True:
        match = re.match(r'^\s*\[([^\]]*)\]', name)
        if not match:
            break
        content = match.group(1)
        # Stop if content has spaces (likely show name) unless it's a known technical tag
        if ' ' in content and not re.match(r'(?i)^(WEB-?DL|Dolby\s*Vision|10\s*bit)$', content):
            break
        name = name[match.end():]
    
    # Strip leading parenthetical technical tags like (Hi10), (480p), (DragonFox)
    while True:
        match = re.match(r'^\s*\(([^)]*)\)', name)
        if not match:
            break
        content = match.group(1)
        if ' ' in content:
            break
        if re.match(r'(?i)^(Hi10|10bit|x264|x265|HEVC|AVC|\d{3,4}p|WEB-?DL|BluRay|[A-Za-z0-9_-]{1,15})$', content):
            name = name[match.end():]
            continue
        break
    
    # Remove common YouTube prefixes (VIETSUB, ENGSUB, THUYẾT MINH, etc.)
    name = re.sub(r'(?i)^\s*(?:VIETSUB|VietSub|ENGSUB|EngSub|ENG\s*SUB|VIET\s*SUB|THUYẾT\s*MINH|RAW|FULL|HD)\s*[|｜:：\-–—]\s*', '', name)
    # Remove technical tags in brackets or standalone
    name = re.sub(r'(?i)(?:\[?\s*(?:ENG\s*SUB|ENGSUB|FULL|WEB-?DL|WEBRip|BluRay|HDR|10bit|Atmos|DV|Vision|DDP\d\.\d|x265|HEVC|x264|H\.\d{3})\s*\]?)', '', name)
    name = re.sub(r'(?i)\b(2160p|1080p|720p|480p|4k|8k)\b', '', name)
    name = re.sub(r'[\[\]\(\)《》「」【】]', ' ', name)
    # Remove trailing pipe/separator sections
    name = re.sub(r'\s*[|｜]\s*$', '', name)
    name = re.sub(r'[|｜._-]', ' ', name)
    name = re.sub(r'(?i)\s+\b(END|FINALE|FINAL)\b$', '', name)
    # Remove file size info like "(238.9 MiB)"
    name = re.sub(r'\s*\([^)]*[MG]i?B\s*\)\s*$', '', name)
    # Remove extension
    name = re.sub(r'\.(mkv|mp4|avi|wmv|mov|flv|webm)$', '', name, flags=re.IGNORECASE)
    clean = re.sub(r'\s+', ' ', name).strip()
    return clean if clean else "Unknown Show"


def _strip_size_suffix(filename: str) -> str:
    """Remove trailing file-size annotations like ' (126.7 MB)' added for queue display.
    Cache keys use the stripped form so lookups work both at queue time (with suffix)
    and at download time (without)."""
    return re.sub(r'\s*\([^)]*[MG]i?B\s*\)\s*$', '', filename)


# --- BATCH EPISODE ANALYSIS ---
_batch_episode_cache: Dict[str, int] = {}


def analyze_batch_episodes(filenames: List[str]) -> Dict[str, int]:
    """Analyze batch of filenames to detect episode numbers by finding varying patterns.

    Looks for number patterns that vary across files (like [01], [02]) while ignoring
    constant patterns (like [1080P], [HEVC-10b]).
    """
    global _batch_episode_cache
    _batch_episode_cache.clear()

    if len(filenames) < 2:
        return {}

    def extract_bracket_numbers(filename: str) -> List[Tuple[int, int, str]]:
        """Extract [01], [02] style numbers with position index."""
        results = []
        for i, m in enumerate(re.finditer(r'\[(\d{1,4})\]', filename)):
            num = int(m.group(1))
            results.append((i, num, m.group(0)))
        return results

    def extract_dash_numbers(filename: str) -> List[Tuple[int, int, str]]:
        """Extract - 01, _-_01_ style numbers."""
        results = []
        # Pattern handles: "- 01 ", "- 01.", "_-_01_", "- 01(", "- 1042 " (4-digit)
        # Negative lookahead (?![xX]\d) skips the season part of NNxNN patterns (e.g. "- 01x05")
        for i, m in enumerate(re.finditer(r'[-–—]_?(\d{1,4})(?![xX]\d)(?:[_\s\.\(\[]|$)', filename)):
            num = int(m.group(1))
            results.append((i + 100, num, m.group(0)))  # Offset to differentiate from bracket
        return results

    def extract_space_numbers(filename: str) -> List[Tuple[int, int, str]]:
        """Extract space-separated numbers like 'Show 01 Title' or 'Show 0724 [Tag]'."""
        results = []
        # Accept [A-Za-z\[] after the space to handle fansub bracket tags like [NetflixJP]
        for i, m in enumerate(re.finditer(r'(?:^|\s)(\d{1,4})(?=\s+[A-Za-z\[])', filename)):
            num = int(m.group(1))
            # Skip resolutions and years
            if num in (360, 480, 540, 720, 1080, 1440, 2160, 4320):
                continue
            if 1900 <= num <= 2099:
                continue
            results.append((i + 200, num, m.group(0)))  # Offset to differentiate
        return results

    def extract_nxn_numbers(filename: str) -> List[Tuple[int, int, str]]:
        """Extract NNxNN season-episode patterns like '01x05', '1x03', '02x15'."""
        results = []
        for i, m in enumerate(re.finditer(r'(?i)\b(\d{1,2})x(\d{1,4})\b', filename)):
            ep_num = int(m.group(2))  # Episode number is after the 'x'
            results.append((i + 300, ep_num, m.group(0)))  # Offset to differentiate
        return results

    all_patterns = []
    for fname in filenames:
        clean_name = _strip_size_suffix(fname)
        patterns = (
            extract_bracket_numbers(clean_name) + extract_dash_numbers(clean_name)
            + extract_space_numbers(clean_name) + extract_nxn_numbers(clean_name)
        )
        all_patterns.append((fname, patterns))  # Keep original filename as key

    if not all_patterns or not all_patterns[0][1]:
        return {}

    # Group numbers by position
    position_values: Dict[int, List[Tuple[str, int]]] = {}
    for fname, patterns in all_patterns:
        for pos_idx, num_val, _ in patterns:
            if pos_idx not in position_values:
                position_values[pos_idx] = []
            position_values[pos_idx].append((fname, num_val))

    # Find the position that varies (likely episode numbers)
    episode_position = None
    best_score = 0

    for pos_idx, file_nums in position_values.items():
        # Need pattern in at least 80% of files
        if len(file_nums) < len(filenames) * 0.8:
            continue

        values = [n for _, n in file_nums]
        unique_values = set(values)

        # Skip if all same (constant like resolution)
        if len(unique_values) == 1:
            continue

        # Skip common technical numbers
        if any(v in (360, 480, 540, 720, 1080, 1440, 2160, 4320, 264, 265, 10) for v in unique_values):
            if len(unique_values) == 1 or max(unique_values) > 500:
                continue

        # Score based on episode-like characteristics
        sorted_vals = sorted(unique_values)
        is_sequential = all(sorted_vals[i+1] - sorted_vals[i] <= 2 for i in range(len(sorted_vals)-1))
        starts_low = min(unique_values) <= 10
        reasonable_range = max(unique_values) <= 500

        score = 0
        if is_sequential: score += 3
        if starts_low: score += 2
        if reasonable_range: score += 1
        if len(unique_values) > 1: score += 1

        if score > best_score:
            best_score = score
            episode_position = pos_idx

    if episode_position is None:
        return {}

    # Map filenames to their episode numbers at the detected position.
    # Keys are stripped of size suffixes so download-time filenames still match.
    result = {}
    for fname, patterns in all_patterns:
        for pos_idx, num_val, _ in patterns:
            if pos_idx == episode_position:
                result[_strip_size_suffix(fname)] = num_val
                break

    _batch_episode_cache = result
    return result


def get_batch_episode(filename: str) -> Optional[int]:
    """Get episode number from batch analysis cache."""
    return _batch_episode_cache.get(_strip_size_suffix(filename))


def is_safe_path(base_dir: str, filename: str) -> bool:
    """Prevent directory traversal attacks with strict prefix checking."""
    try:
        target_path = os.path.realpath(os.path.join(base_dir, filename))
        base_path = os.path.realpath(base_dir)
        return target_path.startswith(base_path + os.sep) or target_path == base_path
    except Exception:
        return False


def check_duplicate(filename: str, source: str = "generic", playlist_index: Optional[int] = None) -> bool:
    """Check if file already exists in destination to avoid re-downloading."""
    dest_path, category = determine_destination_path(filename, source, dry_run=True, playlist_index=playlist_index)
    if dest_path.exists():
        file_size = dest_path.stat().st_size / (1024 * 1024)
        print(f"   ⏭️  SKIPPED (Already exists): {dest_path.name} ({file_size:.1f} MB)")
        return True
    return False


def detect_episode_info(filename: str) -> Dict[str, Any]:
    """Parse a filename for episode/season/show-name markers.

    Pure function (no config/settings access) so the detection logic can be
    unit-tested directly. Returns a dict with keys: episode_detected,
    is_tv, season, episode, show_name, part_suffix (CJK multi-part),
    english_part_suffix ("Part X"), has_sxe (strict SxxExx/NxN present).
    """
    # CJK multi-part markers always apply (these genuinely split one episode into parts)
    part_suffix = ""
    if "上篇" in filename: part_suffix = "-pt1"
    elif "下篇" in filename: part_suffix = "-pt2"
    elif "中篇" in filename: part_suffix = "-pt2"
    # English "Part X" detected separately - only applied when no SxxExx/NxN pattern exists
    # (e.g. "S01E25 - The Real Folk Blues (Part 1)" -> Part 2 is S01E26, not S01E25-pt2)
    english_part_suffix = ""
    if re.search(r'(?i)(?:Part|Pt)\.?\s*1\b', filename): english_part_suffix = "-pt1"
    elif re.search(r'(?i)(?:Part|Pt)\.?\s*2\b', filename): english_part_suffix = "-pt2"

    # Episode RANGE markers (EP01-70, E01-E24) name batch packs, not one episode -
    # without this, 'Show.EP01-70.../01.mp4' reads as episode 1 for every file.
    # Mask the range with same-length spaces (indices stay aligned) so per-file
    # numbers elsewhere drive detection, and keep its start as a show-name boundary.
    range_m = re.search(r'(?i)\b(?:Ep?|Episode)[ ._-]?(\d{1,4})\s*[-~–—]\s*(?:Ep?|Episode)?[ ._]?(\d{1,4})\b', filename)
    if range_m and int(range_m.group(2)) > int(range_m.group(1)):
        filename = filename[:range_m.start()] + ' ' * (range_m.end() - range_m.start()) + filename[range_m.end():]
    else:
        range_m = None

    def _name_cut(idx: int) -> int:
        """Show name ends at the first marker - episode match or masked range."""
        return min(idx, range_m.start()) if range_m else idx

    show_name = "Unknown Show"

    sxe_strict = re.search(r'(?i)\bS(\d{1,2})E(\d{1,4})(?:v\d+)?\b', filename)
    # NNxNN pattern: matches 01x05, 1x03, 02x15, etc. (common TV naming convention)
    sxe_nxn = re.search(r'(?i)\b(\d{1,2})x(\d{1,4})\b', filename)
    # Vietnamese "Tập", Korean "화", Portuguese "Episodio", and more flexible episode patterns
    sxe_loose = re.search(r'(?i)(?:\b(?:Ep?|Episode|Episodio|Tập|Tập phim|Folge|Capitulo|Cap)[ .\-_]?(\d{1,4})\b|[|\-–—]\s*(?:Ep?|Episode|Tập)?\s*(\d{1,4})\s*[|\]]?)', filename)
    sxe_asian = re.search(r'(?:第(\d+)[集話]|(\d+)화)', filename)

    # Bracketed episode pattern: matches [01], [02], [0724], etc. common in fansub releases
    # Filters out resolution tags [1080P/720P/etc], codec tags [HEVC-10b/x265/etc], and source tags
    sxe_bracket = None
    bracket_matches = list(re.finditer(r'\[(\d{1,4})\]', filename))
    for bm in bracket_matches:
        num = int(bm.group(1))
        # Skip if it looks like a resolution (360, 480, 720, 1080, 2160, etc.)
        # or a year (1900-2099) or a bit depth suffix like "10b" in [HEVC-10b]
        if num in (360, 480, 540, 720, 1080, 1440, 2160, 4320):
            continue
        if 1900 <= num <= 2099:
            continue
        # Check if this bracket is part of a codec tag like [HEVC-10b] or [x264-10bit]
        # Look for pattern where number is preceded by hyphen inside the bracket context
        bracket_content_before = filename[max(0, bm.start()-20):bm.start()]
        if re.search(r'\[[^\]]*-$', bracket_content_before):
            continue  # Skip, it's likely a suffix like -10b
        # This looks like a valid episode number
        sxe_bracket = bm
        break

    # Trailing number pattern: catches "HD 01", "Show Name 05", "filename - 03" before extension
    # Uses negative lookbehind to avoid matching years (19xx, 20xx) and resolutions (1080, 720, etc.)
    base_name = os.path.splitext(filename)[0]  # Remove extension for cleaner matching
    sxe_trailing = re.search(r'(?<![12]\d{2})(?<!x)\b(\d{1,4})\s*$', base_name)
    # Filter out likely years or resolutions captured by trailing pattern
    if sxe_trailing:
        num = int(sxe_trailing.group(1))
        # Reject if it looks like a year (1900-2099) or resolution (360, 480, 720, 1080, 2160, etc.)
        if 1900 <= num <= 2099 or num in (360, 480, 540, 720, 1080, 1440, 2160, 4320):
            sxe_trailing = None

    # Underscore-dash pattern: handles _-_01_ or - 1042 format (common in high-episode anime)
    # Negative lookahead (?![xX]\d) prevents matching the season part of NNxNN patterns
    sxe_underscore = re.search(r'[-–—]_?(\d{1,4})(?![xX]\d)(?:_|\(|\s|$)', filename)

    # Space-separated pattern: handles "Show Name 01 Title" or "Show Name 0724 [Tag]" format
    # Exclude "Part X" which indicates movie sequels, not episodes
    sxe_space = re.search(r'(?:^|[\s_])(\d{1,4})(?=\s+[A-Za-z\[])', filename)
    if sxe_space:
        num = int(sxe_space.group(1))
        # Check if preceded by "Part" - indicates movie, not episode
        pre_match = filename[:sxe_space.start() + 1]
        if re.search(r'(?i)\bPart\s*$', pre_match):
            sxe_space = None
        elif num in (360, 480, 540, 720, 1080, 1440, 2160, 4320) or 1900 <= num <= 2099:
            sxe_space = None

    season_num, episode_num = 1, 1
    is_tv = False
    episode_detected = False

    # PRIORITY 1: Use batch-detected episode if available (most reliable)
    batch_ep = get_batch_episode(filename)
    if batch_ep is not None:
        episode_num = batch_ep
        is_tv = True
        episode_detected = True
        # For show name, find the episode marker position
        # Handle: [01], " 01 ", "0724 [Tag]", "- 01", "_-_01_", "01x05" (NNxNN)
        # Try NNxNN pattern first (extracts both season and episode marker position)
        nxn_marker = re.search(r'(?i)\b(\d{1,2})x0*' + str(batch_ep) + r'\b', filename)
        if nxn_marker:
            season_num = int(nxn_marker.group(1))
            show_name = clean_show_name(filename[:_name_cut(nxn_marker.start())])
        else:
            ep_marker = re.search(r'\[0*' + str(batch_ep) + r'\]|(?:^|\s)0*' + str(batch_ep) + r'(?=\s+[A-Za-z\[])|[-–—]_?0*' + str(batch_ep) + r'(?:[_\s\.\(\[]|$)', filename)
            if ep_marker:
                show_name = clean_show_name(filename[:_name_cut(ep_marker.start())])
            else:
                show_name = clean_show_name(filename[:_name_cut(len(filename))])

    # PRIORITY 2: Fall back to regex pattern matching if batch detection didn't find it
    if not episode_detected:
        # Collect all valid matches and find the earliest one to split correctly
        matches = []
        if sxe_strict: matches.append({'m': sxe_strict, 'type': 'strict', 'idx': sxe_strict.start(), 'priority': 1})
        if sxe_nxn: matches.append({'m': sxe_nxn, 'type': 'nxn', 'idx': sxe_nxn.start(), 'priority': 1})
        # Bracketed episode numbers have high priority (common in fansub releases)
        if sxe_bracket: matches.append({'m': sxe_bracket, 'type': 'bracket', 'idx': sxe_bracket.start(), 'priority': 1})
        if sxe_loose: matches.append({'m': sxe_loose, 'type': 'loose', 'idx': sxe_loose.start(), 'priority': 2})
        if sxe_asian: matches.append({'m': sxe_asian, 'type': 'asian', 'idx': sxe_asian.start(), 'priority': 2})
        # Underscore pattern: use if higher priority patterns not found
        if sxe_underscore and not matches:
            matches.append({'m': sxe_underscore, 'type': 'underscore', 'idx': sxe_underscore.start(), 'priority': 3})
        # Space pattern: use if higher priority patterns not found
        if sxe_space and not matches:
            matches.append({'m': sxe_space, 'type': 'space', 'idx': sxe_space.start(), 'priority': 3})
        # Trailing pattern is lowest priority - only use if no other patterns found
        if sxe_trailing and not matches:
            matches.append({'m': sxe_trailing, 'type': 'trailing', 'idx': sxe_trailing.start(), 'priority': 4})

        if matches:
            # Sort by start index to find the FIRST occurrence (splitting show name from episode info)
            best = min(matches, key=lambda x: x['idx'])
            match, m_type = best['m'], best['type']

            if m_type == 'strict':
                season_num, episode_num = int(match.group(1)), int(match.group(2))
            elif m_type == 'nxn':
                season_num, episode_num = int(match.group(1)), int(match.group(2))
            elif m_type == 'bracket':
                episode_num = int(match.group(1))
            elif m_type == 'loose':
                ep_num = match.group(1) or match.group(2)
                episode_num = int(ep_num) if ep_num else 1
            elif m_type == 'asian':
                ep_num = match.group(1) or match.group(2)
                episode_num = int(ep_num) if ep_num else 1
            elif m_type == 'underscore':
                episode_num = int(match.group(1))
            elif m_type == 'space':
                episode_num = int(match.group(1))
            elif m_type == 'trailing':
                episode_num = int(match.group(1))

            # For trailing pattern, use base_name (without extension) for show name extraction
            name_source = base_name if m_type == 'trailing' else filename
            show_name = clean_show_name(name_source[:_name_cut(match.start())])
            # If show name is too short/empty, try looking after the match (rare case)
            if len(show_name) < 2 and m_type == 'loose':
                parts = os.path.splitext(filename[match.end():])[0]
                if len(parts) > 2: show_name = clean_show_name(parts)

            is_tv = True
            episode_detected = True

    return {
        'episode_detected': episode_detected,
        'is_tv': is_tv,
        'season': season_num,
        'episode': episode_num,
        'show_name': show_name,
        'part_suffix': part_suffix,
        'english_part_suffix': english_part_suffix,
        'has_sxe': bool(sxe_strict or sxe_nxn),
    }


def determine_destination_path(
    filename: str,
    source: str = "generic",
    dry_run: bool = False,
    playlist_index: Optional[int] = None,
    show_name_override: Optional[str] = None,
    category_override: str = "Auto",
    media_type: str = "Movies/TV",
    auto_organize: bool = True,
    year: str = ""
) -> Tuple[Path, str]:
    """
    Determine the destination path for a file based on episode detection.
    Returns (destination_path, category).

    Args:
        filename: The filename to analyze
        source: Source type (generic, youtube, etc.)
        dry_run: If True, don't create directories
        playlist_index: Playlist position as fallback episode number
        show_name_override: Force a specific show/movie name
        category_override: "Auto", "Movie", or "Series" to override detection
        media_type: "Movies/TV" or "Anime" for folder selection
        auto_organize: If False, skip renaming and put in Downloads folder
        year: Optional year to append to the folder name (not the file name)
    """
    from .config import (
        DOWNLOAD_BASE, TV_PATH, MOVIE_PATH, YOUTUBE_PATH,
        ANIME_SERIES_PATH, ANIME_MOVIE_PATH, DOWNLOADS_PATH
    )

    filename = sanitize_filename(filename)

    # If auto-organize is disabled, just put in Downloads folder
    if not auto_organize:
        dest = DOWNLOAD_BASE / DOWNLOADS_PATH / filename
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
        return dest, "Downloads"

    # Parse episode/show info from the filename (pure logic, unit-testable)
    info = detect_episode_info(filename)
    part_suffix = info['part_suffix']
    english_part_suffix = info['english_part_suffix']
    show_name = info['show_name']
    season_num, episode_num = info['season'], info['episode']
    is_tv = info['is_tv']
    episode_detected = info['episode_detected']

    manual_show_name = (show_name_override or "").strip()
    manual_year = (year or "").strip()

    # Apply category override
    if category_override == "Movie":
        is_tv = False
        episode_detected = False  # Treat as movie, ignore detected episode
    elif category_override == "Series":
        is_tv = True
        if not episode_detected:
            episode_num = 1  # Default to E01 if no episode detected

    # TMDB metadata (populated by analyze_batch_metadata at queue/quick/resume time).
    # Force Name always wins; a match refines names/years, never user input.
    from .tmdb import get_tmdb_match, _map_absolute_episode
    tmdb_match = None if manual_show_name else get_tmdb_match(filename)
    tmdb_tv_year = ''
    if tmdb_match and tmdb_match['type'] == 'tv' and (is_tv or episode_detected):
        show_name = tmdb_match['name']
        tmdb_tv_year = tmdb_match['year']
        # Absolute-numbering conversion (e.g. "One Piece - 1085" -> S19Exx) applies only
        # when the filename carried no explicit SxxExx/NxN season marker
        if episode_detected and not info['has_sxe'] and season_num == 1:
            season_num, episode_num = _map_absolute_episode(episode_num, tmdb_match.get('seasons') or {})

    # Determine paths based on media type
    if media_type == "Anime":
        tv_path = ANIME_SERIES_PATH
        movie_path = ANIME_MOVIE_PATH
        tv_category = "Anime Series"
        movie_category = "Anime Movies"
    else:
        tv_path = TV_PATH
        movie_path = MOVIE_PATH
        tv_category = "TV"
        movie_category = "Movies"

    # Apply Force Name override - affects both TV shows and movies
    if manual_show_name:
        if is_tv or episode_detected:
            # TV show: use forced name as show name
            show_name = manual_show_name
            if not episode_detected and playlist_index is not None:
                episode_num = playlist_index
            is_tv = True
        else:
            # Movie: use forced name as folder/file name
            folder_name = f"{manual_show_name} ({manual_year})" if manual_year else manual_show_name
            _, ext = os.path.splitext(filename)
            new_filename = f"{manual_show_name}{ext}"
            full_dir = DOWNLOAD_BASE / movie_path / folder_name
            if not dry_run:
                full_dir.mkdir(parents=True, exist_ok=True)
            return full_dir / new_filename, movie_category
    elif is_tv:
        pass  # Continue to TV show path generation below
    else:
        # No Force Name, not TV - detect movie (TMDB match wins over filename parsing)
        if tmdb_match and tmdb_match['type'] == 'movie':
            movie_name = tmdb_match['name']
            folder_name = f"{movie_name} ({tmdb_match['year']})" if tmdb_match['year'] else movie_name
        else:
            year_match = re.search(r'\b(19|20)\d{2}\b', filename)
            if year_match:
                movie_name = clean_show_name(filename[:year_match.start()])
                detected_year = year_match.group(0)
                folder_name = f"{movie_name} ({detected_year})"
            elif source == "youtube":
                dest = DOWNLOAD_BASE / YOUTUBE_PATH / filename
                if not dry_run:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                return dest, "YouTube"
            else:
                movie_name = clean_show_name(os.path.splitext(filename)[0])
                folder_name = movie_name

        _, ext = os.path.splitext(filename)
        new_filename = f"{folder_name}{ext}"
        full_dir = DOWNLOAD_BASE / movie_path / folder_name
        if not dry_run:
            full_dir.mkdir(parents=True, exist_ok=True)
        return full_dir / new_filename, movie_category

    # --- TV show path (also reached via the manual_show_name + is_tv branch above) ---

    # Extract season from show name if present (e.g., "Demon Slayer S03" -> season=3)
    # Local-only enhancement kept for parity with prior behaviour (Colab has no equivalent).
    if season_num == 1:
        season_in_name = re.search(r'\s+S(\d{1,2})$', show_name, re.IGNORECASE)
        if season_in_name:
            season_num = int(season_in_name.group(1))
            show_name = show_name[:season_in_name.start()].strip()

    _, ext = os.path.splitext(filename)
    # Apply English part suffix only when no SxxExx/NxN pattern was detected
    # (SxxExx already uniquely identifies the episode - Part 2 is typically the next episode)
    if english_part_suffix and not info['has_sxe']:
        part_suffix = part_suffix or english_part_suffix

    # Dynamic episode padding: E01 for <100, E001 for 100-999, E1042 for 1000+
    # Local-only enhancement kept for parity with prior behaviour (Colab always uses E{n:02d}).
    if episode_num >= 1000:
        ep_str = f"E{episode_num}"
    elif episode_num >= 100:
        ep_str = f"E{episode_num:03d}"
    else:
        ep_str = f"E{episode_num:02d}"

    new_filename = f"{show_name} - S{season_num:02d}{ep_str}{part_suffix}{ext}"
    season_folder = "Specials" if season_num == 0 else f"Season {season_num:02d}"
    # Append year to show folder name only (file name stays without year).
    # Manual year wins; otherwise the TMDB first-air-date year is used.
    folder_year = manual_year or tmdb_tv_year
    show_folder = f"{show_name} ({folder_year})" if folder_year else show_name

    base_path = DOWNLOAD_BASE / tv_path
    full_dir = base_path / show_folder / season_folder

    if not dry_run:
        full_dir.mkdir(parents=True, exist_ok=True)
    return full_dir / new_filename, tv_category
