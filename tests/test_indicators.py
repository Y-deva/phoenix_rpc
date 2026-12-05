"""Tests for the technical indicator engine used by the advanced chart."""

from __future__ import annotations

import math

import pytest

from phoenix_gui.core.indicators import (
    DEFAULT_INDICATORS,
    GROUPS,
    LABELS,
    OVERLAYS,
    compute,
    compute_many,
)


def _prices(count: int = 140) -> list[float]:
    return [0.02 + 0.004 * math.sin(index / 7.0) + index * 0.00002 for index in range(count)]


def _volumes(count: int = 140) -> list[float]:
    return [10.0 + (index % 9) * 1.5 for index in range(count)]


def test_indicator_catalogue_is_complete() -> None:
    assert "VOL" in LABELS
    assert "KDJ" in LABELS
    assert "StochRSI" in LABELS
    expected = {
        "VOL", "MA", "EMA", "BOLL", "SAR", "MACD", "KDJ", "RSI", "StochRSI",
        "OBV", "MFI", "TRIX", "EMV", "WR", "ROC", "MTM", "DMI", "CCI",
    }
    assert set(LABELS) == expected
    grouped = {name for _label, names in GROUPS for name in names}
    assert grouped == expected
    assert set(OVERLAYS) == {"MA", "EMA", "BOLL", "SAR"}
    assert set(DEFAULT_INDICATORS) <= expected


@pytest.mark.parametrize("name", sorted(LABELS))
def test_every_indicator_computes(name: str) -> None:
    prices = _prices()
    volumes = _volumes()
    result = compute(name, prices, volumes)
    assert result is not None
    assert result.name == name
    if result.histogram is not None:
        assert len(result.histogram) == len(prices)
    if name != "VOL":
        assert result.lines or result.histogram is not None


def test_unknown_indicator_returns_none() -> None:
    assert compute("NOPE", _prices(), _volumes()) is None


def test_macd_pane_has_signal_and_histogram() -> None:
    result = compute("MACD", _prices(), _volumes())
    assert result is not None
    assert result.pane is not None
    assert len(result.lines) == 2
    assert result.histogram is not None
    assert len(result.histogram) == len(_prices())


def test_overlays_have_no_pane() -> None:
    for name in OVERLAYS:
        result = compute(name, _prices(), _volumes())
        assert result is not None
        assert not result.pane


def test_compute_many_preserves_request_order() -> None:
    names = ["MA", "VOL", "RSI"]
    results = compute_many(names, _prices(), _volumes())
    assert [item.name for item in results] == names


def test_short_series_is_tolerated() -> None:
    result = compute("MA", [0.02, 0.021], [1.0, 2.0])
    assert result is not None
    assert len(result.lines[0].values) == 2


def test_ma99_warmup_is_na() -> None:
    result = compute("MA", _prices(140), _volumes(140))
    assert result is not None
    values = result.lines[-1].values
    assert len(values) == 140
    assert math.isnan(values[97])
    assert not math.isnan(values[100])
