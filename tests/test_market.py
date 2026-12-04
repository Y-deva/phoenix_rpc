"""Tests for the CoinPaprika market client and its disk cache."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from phoenix_gui.core.market import (
    MarketCache,
    MarketClient,
    MarketError,
    MarketPoint,
    MarketSeries,
)


class FakeResponse:
    def __init__(self, payload) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return self._payload


def _payload(days: int = 3):
    start = date(2026, 12, 1)
    return [
        {
            "timestamp": f"{start + timedelta(days=index)}T00:00:00Z",
            "price": 0.01 + index * 0.001,
            "volume_24h": 100 + index,
            "market_cap": 35000,
        }
        for index in range(days)
    ]


def _client(tmp_path, payload=None):
    response = FakeResponse(payload if payload is not None else _payload())
    calls: list[tuple[str, dict, float]] = []

    def fetch(url, params, timeout):
        calls.append((url, params, timeout))
        return response

    client = MarketClient(tmp_path / "market.json", fetcher=fetch)
    return client, calls


def test_fetch_parses_points_and_uses_api(tmp_path):
    client, calls = _client(tmp_path)
    series = client.fetch(days=30)
    assert [point.price for point in series.points] == [0.01, 0.011, 0.012]
    assert series.source == "CoinPaprika"
    assert series.points[-1].day == date(2026, 12, 3)
    url, params, _timeout = calls[0]
    assert url.endswith("/tickers/nvc-novacoin/historical")
    assert params["interval"] == "1d"
    assert params["start"] == (date.today() - timedelta(days=29)).isoformat()


def test_refresh_saves_cache_and_loads_without_network(tmp_path):
    client, calls = _client(tmp_path)
    series = client.refresh(days=30)
    assert len(calls) == 1
    cached = client.load_cached()
    assert cached is not None
    assert cached.prices == series.prices
    assert not cached.stale


def test_refresh_falls_back_to_cache_on_network_error(tmp_path):
    client, _calls = _client(tmp_path)
    client.refresh(days=30)

    def failing(_url, _params, _timeout):
        raise RuntimeError("no network")

    broken = MarketClient(tmp_path / "market.json", fetcher=failing)
    fallback = broken.refresh(days=30)
    assert fallback.stale is True
    assert "no network" in (fallback.error or "")
    assert fallback.points


def test_refresh_raises_without_cache(tmp_path):
    def failing(_url, _params, _timeout):
        raise RuntimeError("offline")

    client = MarketClient(tmp_path / "empty.json", fetcher=failing)
    with pytest.raises(MarketError):
        client.refresh()


def test_empty_payload_is_rejected(tmp_path):
    client, _calls = _client(tmp_path, payload=[])
    with pytest.raises(MarketError):
        client.fetch()


def test_cache_checksum_detects_tampering(tmp_path):
    cache = MarketCache(tmp_path / "market.json")
    series = MarketSeries(
        points=[MarketPoint(day=date(2026, 12, 1), price=0.02, volume=5.0)],
        fetched_at=datetime.now(timezone.utc),
    )
    cache.save(series)
    assert cache.load() is not None
    text = (tmp_path / "market.json").read_text(encoding="utf-8")
    (tmp_path / "market.json").write_text(
        text.replace('"price": 0.02', '"price": 9.99'), encoding="utf-8"
    )
    assert MarketCache(tmp_path / "market.json").load() is None


def test_refresh_falls_back_to_current_coingecko_quote(tmp_path):
    cache_path = tmp_path / "market.json"
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    MarketCache(cache_path).save(
        MarketSeries(
            points=[
                MarketPoint(day=yesterday.date(), price=0.02, volume=1.0),
            ],
            fetched_at=yesterday,
            source="CoinPaprika",
        )
    )

    def fetch(url, _params, _timeout):
        if "historical" in url:
            raise RuntimeError("402 payment required")
        return FakeResponse(
            {"novacoin": {"usd": 0.03, "usd_24h_vol": 1.5, "usd_market_cap": 0}}
        )

    client = MarketClient(cache_path, fetcher=fetch)
    series = client.refresh(days=30)
    assert series.source == "CoinGecko"
    assert series.points[-1].price == 0.03
    assert series.points[-1].volume == 1.5
    assert len(series.points) == 2
    assert client.load_cached() is not None
