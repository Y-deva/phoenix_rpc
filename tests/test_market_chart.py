"""Tests for the expandable market chart dialog."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from phoenix_gui.core.indicators import LABELS
from phoenix_gui.core.market import MarketPoint, MarketSeries
from phoenix_gui.ui.dialogs.market_chart import MarketChartDialog
from phoenix_gui.ui.widgets.theme import PHOENIX


def _series(days: int = 120) -> MarketSeries:
    start = date(2026, 8, 1)
    points = []
    for index in range(days):
        day = start + timedelta(days=index)
        price = 0.02 + 0.003 * ((index % 17) / 17.0)
        points.append(MarketPoint(day=day, price=price, volume=5.0 + index % 7, market_cap=0.0))
    return MarketSeries(
        points=tuple(points),
        fetched_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
        source="test",
        stale=False,
        error="",
    )


@pytest.fixture()
def dialog(qtbot):
    widget = MarketChartDialog(_series(), dict(PHOENIX.tokens))
    qtbot.addWidget(widget)
    return widget


def test_dialog_builds_all_indicators(dialog) -> None:
    assert set(dialog.indicator_boxes) == set(LABELS)


def test_dialog_has_toolbar_controls(dialog) -> None:
    assert dialog.range_combo.count() >= 4
    assert dialog.percent_box.isChecked() is False
    assert dialog.volume_box.isChecked() is True


def test_percent_mode_redraws(dialog, qtbot) -> None:
    dialog.show()
    qtbot.wait(50)
    dialog.percent_box.setChecked(True)
    qtbot.wait(50)
    assert dialog.percent_box.isChecked()
    assert dialog._percent is True


def test_range_switch_redraws(dialog, qtbot) -> None:
    dialog.show()
    dialog.range_combo.setCurrentIndex(0)
    qtbot.wait(50)
    assert dialog.range_combo.currentIndex() == 0


def test_indicator_toggle_redraws(dialog, qtbot) -> None:
    dialog.show()
    checkbox = dialog.indicator_boxes["RSI"]
    checkbox.setChecked(True)
    qtbot.wait(50)
    assert checkbox.isChecked()


def test_masked_dialog_does_not_crash(qtbot) -> None:
    widget = MarketChartDialog(_series(), dict(PHOENIX.tokens), mask_numbers=True)
    qtbot.addWidget(widget)
    widget.show()
    qtbot.wait(50)
    assert widget.isVisible()
    widget.close()
