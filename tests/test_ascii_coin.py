"""Tests for the timing model of the ASCII coin animation."""

from __future__ import annotations

from phoenix_gui.ui.widgets.ascii_coin import LOOP_MS, AsciiCoin


def test_index_is_time_based_and_independent_of_tick_rate():
    assert AsciiCoin._index_for_elapsed(0, 360) == 0
    assert AsciiCoin._index_for_elapsed(LOOP_MS // 2, 360) == 180
    assert AsciiCoin._index_for_elapsed(LOOP_MS, 360) == 0
    first = AsciiCoin._index_for_elapsed(1000, 360)
    second = AsciiCoin._index_for_elapsed(1016, 360)
    assert second - first in (0, 1)


def test_index_wraps_and_handles_empty_frame_sets():
    assert AsciiCoin._index_for_elapsed(LOOP_MS * 3 + 7, 360) == 0
    assert AsciiCoin._index_for_elapsed(500, 0) == 0


def test_timer_interval_matches_the_screen(qapp, settings):
    coin = AsciiCoin(settings)
    # The timer follows the asset frame rate (content cadence), bounded by the
    # monitor refresh rate; it must never spin faster than the content needs.
    assert 16 <= coin._timer.interval() <= 200
    coin.deleteLater()
