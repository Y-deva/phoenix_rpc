"""Tests for the ASCII coin renderer."""

from __future__ import annotations

import math

from phoenix_gui.core.ascii_art import (
    ALLOWED_CHARS,
    DEFAULT_COLS,
    DEFAULT_FRAMES,
    DEFAULT_ROWS,
    N_PATTERN,
    build_frames,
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
