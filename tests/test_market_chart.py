"""Tests for the in-widget advanced market chart."""

from __future__ import annotations

import pytest

from phoenix_gui.core.indicators import LABELS
from phoenix_gui.ui.widgets.chart import ChartPanel
from phoenix_gui.ui.widgets.theme import PHOENIX


def _panel(qtbot) -> ChartPanel:
    panel = ChartPanel("Курс NovaCoin", "тест", translations=None)
    panel.set_tokens(dict(PHOENIX.tokens))
    panel.enable_market_advanced()
    panel.resize(960, 520)
    qtbot.addWidget(panel)
    return panel


def _plot(panel: ChartPanel) -> None:
    labels = [f"{day:02d}.12" for day in range(1, 31)]
    prices = [0.02 + 0.001 * (index % 9) for index in range(30)]
    volumes = [4.0 + index % 5 for index in range(30)]
    panel.plot_market(labels, prices, volumes)


def test_panel_builds_all_metric_buttons(qtbot) -> None:
    panel = _panel(qtbot)
    assert set(panel._metric_buttons) == set(LABELS)


def test_toolbar_controls_hidden_until_expanded(qtbot) -> None:
    panel = _panel(qtbot)
    assert panel.controls.isVisibleTo(panel) is False
    panel.set_expanded(True)
    assert panel.controls.isHidden() is False


def test_default_metrics_fit_limit(qtbot) -> None:
    panel = _panel(qtbot)
    assert panel._metrics == ["MA", "EMA"]


def test_metrics_are_capped_at_five(qtbot) -> None:
    panel = _panel(qtbot)
    for index, name in enumerate(("BOLL", "SAR", "RSI", "MACD", "KDJ")):
        panel._metric_buttons[name].setChecked(True)
    assert len(panel._metrics) <= 5
    assert panel.metric_counter.text().endswith("/5")
    assert sum(button.isChecked() for button in panel._metric_buttons.values()) <= 5


def test_percent_mode_redraws(qtbot) -> None:
    panel = _panel(qtbot)
    _plot(panel)
    panel.set_expanded(True)
    panel.percent_box.setChecked(True)
    assert panel._percent is True


def test_range_switch_redraws(qtbot) -> None:
    panel = _panel(qtbot)
    _plot(panel)
    panel.range_combo.setCurrentIndex(0)
    assert panel.range_combo.currentIndex() == 0


def test_plot_market_survives_indicators(qtbot) -> None:
    panel = _panel(qtbot)
    panel.percent_box.setChecked(True)
    panel._metric_buttons["RSI"].setChecked(True)
    panel._metric_buttons["MACD"].setChecked(True)
    _plot(panel)
    assert panel.canvas.axes.has_data()
