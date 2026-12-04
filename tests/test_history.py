"""Tests for the local balance history store."""

from __future__ import annotations

from datetime import date

from phoenix_gui.core.history import BalanceHistoryStore


def test_record_and_series_carry_forward(tmp_path):
    store = BalanceHistoryStore(tmp_path / "history.db")
    store.record(date(2026, 12, 1), "10.5", "9.0", "1.0", "0.5")
    store.record(date(2026, 12, 3), "12.0", "10.0", "1.5", "0.5")

    series = store.series(days=5, today=date(2026, 12, 4))
    days = [day for day, _value in series]
    assert days == [date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)]
    assert series[1][1] == 10.5
    assert series[2][1] == 12.0


def test_last_day_and_labels(tmp_path):
    store = BalanceHistoryStore(tmp_path / "history.db")
    assert store.last_day() is None
    store.record(date(2026, 12, 1), "1.0")
    store.record(date(2026, 12, 2), "2.0")
    assert store.last_day() == date(2026, 12, 2)
    assert store.labels(days=2, today=date(2026, 12, 2)) == ["01.12", "02.12"]


def test_same_day_upsert_keeps_latest_value(tmp_path):
    store = BalanceHistoryStore(tmp_path / "history.db")
    store.record(date(2026, 12, 1), "1.0", "1.0")
    store.record(date(2026, 12, 1), "5.0", "4.0")
    assert store.values(days=1, today=date(2026, 12, 1)) == [5.0]


def test_integrity_clear_and_negative_values(tmp_path):
    store = BalanceHistoryStore(tmp_path / "history.db")
    assert store.integrity_ok()
    store.record(date(2026, 12, 1), "-1.5")
    assert store.values(days=1, today=date(2026, 12, 1)) == [-1.5]
    store.clear()
    assert store.series(days=3, today=date(2026, 12, 1)) == []


def test_store_survives_reopen(tmp_path):
    path = tmp_path / "history.db"
    first = BalanceHistoryStore(path)
    first.record(date(2026, 12, 1), "7.0")
    second = BalanceHistoryStore(path)
    assert second.values(days=1, today=date(2026, 12, 1)) == [7.0]
