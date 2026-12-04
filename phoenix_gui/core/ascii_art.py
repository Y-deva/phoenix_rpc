"""Pre-rendered ASCII coin frames for the wallet backdrop.

The renderer is deliberately Qt-free: it builds a small number of monospace
text frames once, and the widget only paints the current frame.  That keeps
the animation cheap (one timer tick and a handful of drawText calls) and lets
the geometry be unit-tested without a display.

Only text and half-block glyphs are used: ``░▒▓█▀▄▐▌``.  The coin carries the
letter ``N`` drawn as a small bitmap in the middle of the face.
"""

from __future__ import annotations

import math
from functools import lru_cache

ALLOWED_CHARS = frozenset(" ░▒▓█▀▄▐▌N")
N_PATTERN = (
    "1.....1",
    "11....1",
    "1.1...1",
    "1..1..1",
    "1...1.1",
    "1....11",
    "1.....1",
)
DEFAULT_COLS = 64
DEFAULT_ROWS = 26
DEFAULT_FRAMES = 96
CHAR_ASPECT = 0.46


def _n_hit(u: float, v: float) -> bool:
    """Return whether normalized face coordinates hit the N bitmap."""
    if not -1.0 <= u <= 1.0 or not -1.0 <= v <= 1.0:
        return False
    column = min(6, max(0, int((u + 1.0) * 3.5)))
    row = min(6, max(0, int((v + 1.0) * 3.5)))
    return N_PATTERN[row][column] == "1"


def render_coin_frame(
    angle: float,
    cols: int = DEFAULT_COLS,
    rows: int = DEFAULT_ROWS,
) -> list[str]:
    """Render one rotation frame as a list of equal-length text rows."""
    cols = max(24, int(cols))
    rows = max(10, int(rows))
    center_x = (cols - 1) / 2.0
    center_y = (rows - 1) / 2.0
    radius_y = rows * 0.40
    radius_x = radius_y / CHAR_ASPECT * max(0.10, abs(math.cos(angle)))
    face = 0.62
    grid: list[list[str]] = [[" "] * cols for _ in range(rows)]
    for row in range(rows):
        dy = row - center_y
        for column in range(cols):
            dx = column - center_x
            nx = dx / radius_x
            ny = dy / radius_y
            distance = nx * nx + ny * ny
            if distance > 1.0:
                continue
            if _n_hit(dx / (radius_x * face), dy / (radius_y * face)):
                grid[row][column] = "█"
                continue
            if distance >= 0.88:
                if abs(dy) > radius_y * 0.80 and abs(dx) < radius_x * 0.62:
                    grid[row][column] = "▀" if dy < 0 else "▄"
                elif abs(dy) < radius_y * 0.42 and abs(dx) > radius_x * 0.72:
                    grid[row][column] = "▌" if dx < 0 else "▐"
                else:
                    grid[row][column] = "▓"
                continue
            if distance >= 0.56 and dx < 0:
                grid[row][column] = "▒"
            else:
                grid[row][column] = "░"
    return ["".join(row) for row in grid]


@lru_cache(maxsize=8)
def build_frames(
    cols: int = DEFAULT_COLS,
    rows: int = DEFAULT_ROWS,
    count: int = DEFAULT_FRAMES,
) -> tuple[tuple[str, ...], ...]:
    """Return a cached tuple of frames covering a full rotation."""
    count = max(8, int(count))
    frames = []
    for index in range(count):
        angle = index * 2.0 * math.pi / count
        frames.append(tuple(render_coin_frame(angle, cols, rows)))
    return tuple(frames)
