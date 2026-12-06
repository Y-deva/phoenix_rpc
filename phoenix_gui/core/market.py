"""NovaCoin market data with an on-disk cache.

CoinPaprika is used because it is public, needs no API key and still tracks
NVC (price, daily volume and market cap).  The cache is written atomically
next to the GUI settings and carries a SHA-256 checksum, so a truncated or
edited file is ignored instead of drawing wrong numbers.  When the network is
unavailable the last good snapshot is returned with ``stale=True``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import requests

COINPAPRIKA_BASE = "https://api.coinpaprika.com/v1"
COIN_ID = "nvc-novacoin"
COINGECKO_BASE = "https://api.coingecko.com/api/v3"
COINGECKO_ID = "novacoin"
SOURCE_NAME = "CoinPaprika"
SOURCE_COINGECKO = "CoinGecko"
DEFAULT_TIMEOUT = 6.0
MAX_CACHE_AGE_MINUTES = 10

USER_AGENT = "PhoenixWallet/1.0 (+https://github.com/Y-deva/phoenix_rpc)"


class MarketError(RuntimeError):
    """Raised when market data cannot be fetched and no cache exists."""


@dataclass(frozen=True)
class MarketPoint:
    """One daily candle."""

    day: date
    price: float
    volume: float
    market_cap: float = 0.0


@dataclass
class MarketSeries:
    """A snapshot of the market chart plus its metadata."""

    points: list[MarketPoint] = field(default_factory=list)
    fetched_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    source: str = SOURCE_NAME
    stale: bool = False
    error: str = ""

    @property
    def has_data(self) -> bool:
        """Return whether at least one point can be charted."""
        return bool(self.points)

    @property
    def labels(self) -> list[str]:
        """Return day labels suitable for the chart axis."""
        return [point.day.strftime("%d.%m") for point in self.points]

    @property
    def prices(self) -> list[float]:
        """Return the daily close prices."""
        return [point.price for point in self.points]

    @property
    def volumes(self) -> list[float]:
        """Return the daily volumes in USD."""
        return [point.volume for point in self.points]

    @property
    def last_price(self) -> float:
        """Return the most recent price."""
        return self.points[-1].price if self.points else 0.0

    @property
    def age_minutes(self) -> float:
        """Return the cache age in minutes."""
        return max(
            0.0,
            (datetime.now(timezone.utc) - self.fetched_at).total_seconds() / 60.0,
        )


def _payload_checksum(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class MarketCache:
    """Reads and writes the checksummed JSON cache."""

    def __init__(self, path: Path | str) -> None:
        """Bind the cache to a file path."""
        self.path = Path(path)

    def load(self) -> MarketSeries | None:
        """Return the cached series or None when absent/invalid."""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict):
            return None
        payload = raw.get("payload")
        checksum = raw.get("checksum")
        if not isinstance(payload, dict) or not isinstance(checksum, str):
            return None
        if _payload_checksum(payload) != checksum:
            return None
        try:
            points = [
                MarketPoint(
                    day=date.fromisoformat(str(item["day"])),
                    price=float(item["price"]),
                    volume=float(item.get("volume", 0.0)),
                    market_cap=float(item.get("market_cap", 0.0)),
                )
                for item in payload.get("points", [])
                if isinstance(item, dict)
            ]
            fetched_at = datetime.fromisoformat(str(payload["fetched_at"]))
        except (KeyError, TypeError, ValueError):
            return None
        if not points:
            return None
        return MarketSeries(
            points=points,
            fetched_at=fetched_at,
            source=str(payload.get("source", SOURCE_NAME)),
        )

    def save(self, series: MarketSeries) -> None:
        """Persist a series atomically with a checksum envelope."""
        if not series.points:
            return
        payload = {
            "points": [
                {
                    "day": point.day.isoformat(),
                    "price": point.price,
                    "volume": point.volume,
                    "market_cap": point.market_cap,
                }
                for point in series.points
            ],
            "fetched_at": series.fetched_at.isoformat(),
            "source": series.source,
        }
        envelope = {"payload": payload, "checksum": _payload_checksum(payload)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(
            json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temp, self.path)


class MarketClient:
    """Fetch NVC price/volume with graceful cache fallback."""

    def __init__(
        self,
        cache_path: Path | str,
        timeout: float = DEFAULT_TIMEOUT,
        fetcher: Callable[[str, dict[str, Any], float], Any] | None = None,
    ) -> None:
        """Create a client; *fetcher* is injectable for tests."""
        self.cache = MarketCache(cache_path)
        self.timeout = timeout
        self._fetcher = fetcher

    def load_cached(self) -> MarketSeries | None:
        """Return the cached series without touching the network."""
        try:
            stat = self.cache.path.stat()
            key = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            key = None
        if key is not None and getattr(self, "_memo_key", None) == key:
            return getattr(self, "_memo_series", None)
        series = self.cache.load()
        if series is not None:
            series.stale = series.age_minutes > MAX_CACHE_AGE_MINUTES
        if key is not None:
            self._memo_key = key
            self._memo_series = series
        return series

    def is_fresh(self, max_age_minutes: float = 10.0) -> bool:
        """Return True when the on-disk snapshot is recent enough to reuse."""
        cached = self.load_cached()
        if cached is None or not cached.has_data:
            return False
        return (not cached.stale) and cached.age_minutes <= max_age_minutes

    def refresh(self, days: int = 30) -> MarketSeries:
        """Fetch fresh data and persist it, falling back to the cache.

        CoinPaprika provides a full daily history.  When its free endpoint is
        unavailable (rate limit or paid plan), the current CoinGecko quote is
        appended to the locally accumulated series, so the chart keeps its
        history and only needs one request per update.
        """
        if os.environ.get("PHOENIX_MARKET_OFFLINE") == "1":
            cached = self.cache.load()
            if cached is None:
                raise MarketError("Рыночные данные отключены")
            cached.stale = True
            cached.error = "Рыночные данные отключены"
            return cached
        try:
            series = self.fetch(days)
        except Exception as exc:  # network, parsing or API errors
            try:
                point = self.fetch_current()
            except Exception as second:
                cached = self.cache.load()
                if cached is None:
                    raise MarketError(str(exc)) from exc
                cached.stale = True
                cached.error = f"{exc}; {second}"
                return cached
            series = self._merge_current(point, days)
        self.cache.save(series)
        return series

    def fetch_current(self) -> MarketPoint:
        """Read the current NVC/USD quote from CoinGecko's free endpoint."""
        url = f"{COINGECKO_BASE}/simple/price"
        params = {
            "ids": COINGECKO_ID,
            "vs_currencies": "usd",
            "include_24hr_vol": "true",
            "include_market_cap": "true",
        }
        try:
            if self._fetcher is not None:
                response = self._fetcher(url, params, self.timeout)
            else:
                response = requests.get(
                    url,
                    params=params,
                    timeout=self.timeout,
                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise MarketError(f"Не удалось получить курс CoinGecko: {exc}") from exc
        if not isinstance(payload, dict):
            raise MarketError("Неожиданный ответ CoinGecko")
        item = payload.get(COINGECKO_ID)
        if not isinstance(item, dict):
            raise MarketError("CoinGecko не вернула курс NovaCoin")
        try:
            price = float(item["usd"])
            volume = float(item.get("usd_24h_vol") or 0.0)
            market_cap = float(item.get("usd_market_cap") or 0.0)
        except (KeyError, TypeError, ValueError) as exc:
            raise MarketError("Некорректный ответ CoinGecko") from exc
        if price <= 0:
            raise MarketError("CoinGecko вернула нулевой курс")
        return MarketPoint(
            day=datetime.now(timezone.utc).date(),
            price=price,
            volume=volume,
            market_cap=market_cap,
        )

    def _merge_current(self, point: MarketPoint, days: int) -> MarketSeries:
        """Append today's quote to the locally accumulated daily series."""
        cached = self.cache.load()
        points = [item for item in (cached.points if cached else []) if item.day != point.day]
        points.append(point)
        points.sort(key=lambda item: item.day)
        limit = max(7, min(365, int(days)))
        return MarketSeries(
            points=points[-limit:],
            fetched_at=datetime.now(timezone.utc),
            source=SOURCE_COINGECKO,
        )

    def fetch(self, days: int = 30) -> MarketSeries:
        """Download daily candles from CoinPaprika."""
        days = max(7, min(365, int(days)))
        end = date.today()
        start = end - timedelta(days=days - 1)
        url = f"{COINPAPRIKA_BASE}/tickers/{COIN_ID}/historical"
        params = {"start": start.isoformat(), "interval": "1d"}
        try:
            if self._fetcher is not None:
                response = self._fetcher(url, params, self.timeout)
            else:
                response = requests.get(
                    url,
                    params=params,
                    timeout=self.timeout,
                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise MarketError(f"Не удалось получить данные CoinPaprika: {exc}") from exc
        if not isinstance(payload, list):
            raise MarketError("Неожиданный ответ CoinPaprika")
        points: list[MarketPoint] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            try:
                stamp = str(item["timestamp"])
                day = date.fromisoformat(stamp[:10])
                price = float(item["price"])
                volume = float(item.get("volume_24h") or 0.0)
                market_cap = float(item.get("market_cap") or 0.0)
            except (KeyError, TypeError, ValueError):
                continue
            if not math.isfinite(float(price)) or price <= 0:
                continue
            points.append(
                MarketPoint(day=day, price=price, volume=volume, market_cap=market_cap)
            )
        points.sort(key=lambda point: point.day)
        if not points:
            raise MarketError("CoinPaprika не вернула ни одной точки")
        return MarketSeries(points=points, source=SOURCE_NAME)
