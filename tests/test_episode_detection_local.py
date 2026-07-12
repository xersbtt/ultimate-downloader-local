"""
Episode detection regression tests for Ultimate Downloader Local.

Covers the v3.0.0 parity additions: NNxNN season/episode format, S0xE0xv2
version suffixes, Season 00 -> Specials routing, 4-digit space-separated
episodes, and the Part-suffix fix (only applied when no SxxExx/NxN pattern
was already detected).

Also runs the full multi-file corpora from the sibling Colab project
(Ultimate Downloader) through batch detection to guard against regressions,
when that directory is available. Those checks are skipped (not failed) if
the sibling project isn't present, since it lives outside this repo.

Runnable directly:
    python tests/test_episode_detection_local.py
Or with pytest (if installed):
    pytest tests/test_episode_detection_local.py -q
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ud_local.utils import detect_episode_info, determine_destination_path, analyze_batch_episodes

# Sibling Colab project - source of the original multi-file test corpora.
COLAB_PROJECT = Path(r"E:\Python Scripts\Ultimate Downloader")


def _read_corpus(filename: str):
    path = COLAB_PROJECT / filename
    if not path.exists():
        return None
    with open(path, encoding='utf-8') as f:
        return [line.strip() for line in f if line.strip() and not line.strip().startswith('#')]


def test_nxn_format_single_file():
    # No competing dash-episode pattern, so the direct regex path is exercised.
    info = detect_episode_info('DeathNote.01x05.Tactics.mkv')
    assert info['season'] == 1
    assert info['episode'] == 5
    assert info['is_tv'] is True


def test_nxn_format_batch():
    filenames = _read_corpus('test_nxn.txt')
    if filenames is None:
        return  # sibling project not available - skip
    analyze_batch_episodes(filenames)
    _, cat = determine_destination_path('Death Note - 01x05 - Tactics.mkv', dry_run=True)
    dest, _ = determine_destination_path('Death Note - 01x05 - Tactics.mkv', dry_run=True)
    assert dest.name == 'Death Note - S01E05.mkv'
    assert str(dest.parent).endswith('Season 01')

    dest2, _ = determine_destination_path('Death Note - 02x07 - New World.mkv', dry_run=True)
    assert dest2.name == 'Death Note - S02E07.mkv'
    assert str(dest2.parent).endswith('Season 02')


def test_version_suffix():
    info = detect_episode_info('Show.Name.S01E01v2.mkv')
    assert info['season'] == 1
    assert info['episode'] == 1
    assert info['has_sxe'] is True


def test_season_00_routes_to_specials():
    dest, cat = determine_destination_path('Show Name S00E03.mkv', dry_run=True)
    assert dest.parent.name == 'Specials'
    assert cat == 'TV'


def test_four_digit_space_separated_episode():
    info = detect_episode_info('[Fabre-RAW] Detective Conan 0724 [NetflixJP] [1080].mkv')
    assert info['episode'] == 724
    assert info['show_name'] == 'Detective Conan'


def test_conan_batch_corpora():
    for fname, expected_first in [
        ('test_conan.txt', 'DetectiveConan - S01E675.mkv'),
        ('test_conan_new.txt', 'Detective Conan - S01E724.mkv'),
    ]:
        filenames = _read_corpus(fname)
        if filenames is None:
            continue
        analyze_batch_episodes(filenames)
        dest, _ = determine_destination_path(filenames[0], dry_run=True)
        assert dest.name == expected_first, f"{fname}: expected {expected_first}, got {dest.name}"


def test_part_suffix_not_applied_when_sxe_present():
    # S01E25 already uniquely identifies the episode - "(Part 1)" must NOT add -pt1
    dest, _ = determine_destination_path(
        'Cowboy Bebop - S01E25 - The Real Folk Blues (Part 1).mkv', dry_run=True
    )
    assert dest.name == 'Cowboy Bebop - S01E25.mkv'


def test_part_suffix_applied_on_movie_sequel():
    # No SxxExx pattern here - "Part 2" should still be treated as an episode-like
    # marker via the space-separated pattern, not silently dropped.
    info = detect_episode_info('My Movie Part 2.mkv')
    assert info['english_part_suffix'] == '-pt2'


def test_episode_range_pack_marker():
    # 'EP01-70' names the pack, not episode 1 - per-file numbers drive detection
    info = detect_episode_info('Show.Name.EP01-70.2160p.WEB-DL.mkv')
    assert info['episode_detected'] is False, "range alone must not read as an episode"

    info = detect_episode_info('Show Name EP01-70 2160p - 05.mp4')
    assert info['episode'] == 5
    assert info['show_name'] == 'Show Name', f"range must anchor the name split, got {info['show_name']!r}"


def test_absolute_episode_mapping():
    from ud_local.tmdb import _map_absolute_episode
    seasons = {'1': 61, '2': 16, '3': 30}   # totals: 61, 77, 107
    assert _map_absolute_episode(30, seasons) == (1, 30)    # within season 1
    assert _map_absolute_episode(70, seasons) == (2, 9)     # 61 + 9
    assert _map_absolute_episode(100, seasons) == (3, 23)   # 77 + 23
    assert _map_absolute_episode(999, seasons) == (1, 999)  # beyond known total
    assert _map_absolute_episode(5, {}) == (1, 5)           # no season data


def test_full_corpus_smoke():
    """Every filename in the general edge-case corpus must resolve without raising."""
    filenames = _read_corpus('test_filenames.txt')
    if filenames is None:
        return
    for fn in filenames:
        determine_destination_path(fn, dry_run=True)  # must not raise


def _run_all():
    tests = [obj for name, obj in globals().items() if name.startswith('test_') and callable(obj)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS  {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL  {t.__name__}: {e}")
        except Exception as e:
            failed += 1
            print(f"ERROR {t.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return failed == 0


if __name__ == '__main__':
    ok = _run_all()
    sys.exit(0 if ok else 1)
