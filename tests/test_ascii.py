"""Tests for the ASCII coin renderer."""

from __future__ import annotations

import math

from phoenix_gui.core.ascii_art import (
    ALLOWED_CHARS,
    ASSET_CHARS,
    DEFAULT_COLS,
    DEFAULT_FRAMES,
    DEFAULT_ROWS,
    N_PATTERN,
    build_frames,
    load_coin_frames,
    render_coin_frame,
)


def test_frame_has_requested_size_and_allowed_characters():
    frame = render_coin_frame(0.0, cols=40, rows=16)
    assert len(frame) == 16
    assert all(len(line) == 40 for line in frame)
    chars = set("".join(frame))
    assert chars <= ALLOWED_CHARS
    assert "@" not in chars


def test_coin_is_round_and_contains_letter_n():
    frame = render_coin_frame(0.0, cols=64, rows=26)
    joined = "\n".join(frame)
    assert "█" in joined
    rows_with_blocks = [index for index, line in enumerate(frame) if "█" in line]
    assert rows_with_blocks
    # The N is drawn in the middle third of the coin.
    middle = frame[9:17]
    assert sum(line.count("█") for line in middle) > 10


def test_frames_change_with_angle_and_are_cached():
    first = render_coin_frame(0.0, 64, 26)
    quarter = render_coin_frame(math.pi / 2, 64, 26)
    assert first != quarter
    frames = build_frames(32, 14, 12)
    assert len(frames) == 12
    assert build_frames(32, 14, 12) is frames


def test_n_pattern_shape():
    assert len(N_PATTERN) == 7
    assert all(len(row) == 7 for row in N_PATTERN)
    assert N_PATTERN[0][0] == "1" and N_PATTERN[0][-1] == "1"
    assert DEFAULT_COLS >= 32 and DEFAULT_ROWS >= 12 and DEFAULT_FRAMES >= 24


def test_pre_rendered_coin_asset_loads():
    frames = load_coin_frames()
    assert len(frames) == 72
    assert len(frames[0]) == 84
    assert all(len(line) == 168 for line in frames[0])
    joined = "".join(frames[0])
    assert set(joined) <= ASSET_CHARS
    # The metal highlight sweeps across the surface, so scan a few frames for
    # at least one bright glyph instead of looking at the first frame only.
    probe = "".join("".join(frames[index]) for index in (0, len(frames) // 4, len(frames) // 2))
    assert any(ch in probe for ch in "MW&8%B@$")


def test_asset_uses_only_keyboard_characters():
    frames = load_coin_frames()
    joined = "".join(frames[0])
    # Only characters reachable from a normal keyboard are allowed.
    assert all(" " <= ch <= "~" for ch in joined)
    assert set(joined) <= ASSET_CHARS


def test_missing_coin_asset_returns_empty(tmp_path):
    assert load_coin_frames(tmp_path / "missing.txt") == ()


def test_corrupted_coin_asset_returns_empty(tmp_path):
    path = tmp_path / "coin.txt"
    path.write_text("PHOENIX-COIN3D 4 4 2\n# frame\nabc\n", encoding="utf-8")
    assert load_coin_frames(path) == ()


def test_logo_mask_uses_the_project_logo():
    from tools.render_coin3d import _logo_mask

    mask = _logo_mask(64)
    assert mask.shape == (64, 64)
    # The copper stack covers a solid share of the square; a letter glyph or an
    # empty mask would be far outside this range.
    assert 0.10 < float(mask.mean()) < 0.85
