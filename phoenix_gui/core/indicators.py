"""Technical indicators for the NovaCoin price chart.

The public market feeds give daily closing prices and volumes, without
intraday OHLC data.  Indicators that traditionally need a high/low range
(DMI, KDJ, SAR, ...) therefore use the rolling high/low of the closing
prices.  That keeps the maths deterministic and is good enough for a
wallet chart; it is not intended as trading advice.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

import numpy as np

Array = np.ndarray

_EPS = 1e-12

#: Indicators drawn directly on the price panel.
OVERLAYS = ("MA", "EMA", "BOLL", "SAR")

#: Indicator name -> short human description.
LABELS = {
    "VOL": "Объём",
    "MA": "MA (7/25)",
    "EMA": "EMA (12/26)",
    "BOLL": "Bollinger Bands",
    "SAR": "Parabolic SAR",
    "MACD": "MACD",
    "KDJ": "KDJ",
    "RSI": "RSI",
    "StochRSI": "Stoch RSI",
    "OBV": "OBV",
    "MFI": "MFI",
    "TRIX": "TRIX",
    "EMV": "EMV",
    "WR": "Williams %R",
    "ROC": "ROC",
    "MTM": "Momentum",
    "DMI": "DMI / ADX",
    "CCI": "CCI",
}

#: Every switchable indicator, grouped for the settings strip.
GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Цена", ("MA", "EMA", "BOLL", "SAR")),
    ("Объём", ("VOL",)),
    ("Осцилляторы", ("MACD", "KDJ", "RSI", "StochRSI", "MFI", "CCI", "WR")),
    ("Импульс", ("OBV", "TRIX", "EMV", "ROC", "MTM", "DMI")),
)

#: Default selection for the advanced dialog.
DEFAULT_INDICATORS = ("VOL", "MA", "EMA", "MACD")


@dataclass(frozen=True)
class Line:
    """A single plotted line inside an indicator pane."""

    label: str
    values: Array
    color: str = "accent"
    dashed: bool = False
    width: float = 1.1


@dataclass
class Indicator:
    """Computed indicator ready to be drawn."""

    name: str
    pane: bool
    ylabel: str = ""
    lines: list[Line] = field(default_factory=list)
    histogram: Array | None = None
    histogram_colors: tuple[str, str] = ("positive", "negative")
    zero_line: bool = False
    bands: bool = False


def _to_arrays(
    prices: Iterable[float],
    volumes: Iterable[float] | None,
) -> tuple[Array, Array]:
    price = np.asarray(list(prices), dtype=float)
    volume = (
        np.zeros_like(price)
        if volumes is None
        else np.asarray(list(volumes), dtype=float)
    )
    if price.size == 0:
        return price, volume
    if volume.size < price.size:
        volume = np.pad(volume, (0, price.size - volume.size))
    volume = np.nan_to_num(volume[-price.size :], nan=0.0, posinf=0.0, neginf=0.0)
    return price, np.clip(volume, 0.0, None)


def _rolling(values: Array, window: int, fn: Callable[[Array], float]) -> Array:
    out = np.full(values.shape, np.nan, dtype=float)
    if window <= 0 or values.size < window:
        return out
    for index in range(window - 1, values.size):
        window_values = values[index - window + 1 : index + 1]
        if np.all(np.isnan(window_values)):
            continue
        out[index] = float(fn(window_values))
    return out


def sma(values: Array, window: int) -> Array:
    return _rolling(values, window, np.nanmean)


def ema(values: Array, window: int) -> Array:
    out = np.full(values.shape, np.nan, dtype=float)
    if values.size == 0:
        return out
    alpha = 2.0 / (window + 1.0)
    seed = None
    for index, value in enumerate(values):
        if np.isnan(value):
            continue
        if seed is None:
            seed = float(value)
            out[index] = seed
            continue
        seed = alpha * float(value) + (1.0 - alpha) * seed
        out[index] = seed
    return out


def rolling_std(values: Array, window: int) -> Array:
    return _rolling(values, window, lambda chunk: float(np.nanstd(chunk)))


def _diff(values: Array) -> Array:
    out = np.full(values.shape, np.nan, dtype=float)
    if values.size > 1:
        out[1:] = np.diff(values)
    return out


def _safe_divide(numerator: Array, denominator: Array) -> Array:
    out = np.full(numerator.shape, np.nan, dtype=float)
    mask = np.abs(denominator) > _EPS
    out[mask] = numerator[mask] / denominator[mask]
    return out


def _rsi(prices: Array, window: int = 14) -> Array:
    delta = _diff(prices)
    gains = np.where(delta > 0, delta, 0.0)
    losses = np.where(delta < 0, -delta, 0.0)
    avg_gain = np.full(prices.shape, np.nan, dtype=float)
    avg_loss = np.full(prices.shape, np.nan, dtype=float)
    if prices.size > window:
        gains[0] = 0.0
        losses[0] = 0.0
        avg_gain[window] = float(np.nanmean(gains[1 : window + 1]))
        avg_loss[window] = float(np.nanmean(losses[1 : window + 1]))
        for index in range(window + 1, prices.size):
            avg_gain[index] = (avg_gain[index - 1] * (window - 1) + gains[index]) / window
            avg_loss[index] = (avg_loss[index - 1] * (window - 1) + losses[index]) / window
    rs = _safe_divide(avg_gain, avg_loss)
    out = 100.0 - 100.0 / (1.0 + rs)
    out[(avg_loss <= _EPS) & (avg_gain > 0)] = 100.0
    return out


def _true_range(prices: Array) -> Array:
    high = np.empty_like(prices)
    low = np.empty_like(prices)
    high[0] = low[0] = prices[0] if prices.size else 0.0
    if prices.size > 1:
        high[1:] = np.maximum(prices[1:], prices[:-1])
        low[1:] = np.minimum(prices[1:], prices[:-1])
    return high - low


def _parabolic_sar(prices: Array, step: float = 0.02, maximum: float = 0.2) -> Array:
    out = np.full(prices.shape, np.nan, dtype=float)
    if prices.size < 3:
        return out
    uptrend = prices[1] >= prices[0]
    af = step
    ep = prices[1] if uptrend else prices[0]
    sar = prices[0] if uptrend else prices[1]
    for index in range(1, prices.size):
        sar = sar + af * (ep - sar)
        if uptrend:
            if prices[index] < sar:
                uptrend = False
                sar = ep
                ep = prices[index]
                af = step
            elif prices[index] > ep:
                ep = prices[index]
                af = min(af + step, maximum)
        else:
            if prices[index] > sar:
                uptrend = True
                sar = ep
                ep = prices[index]
                af = step
            elif prices[index] < ep:
                ep = prices[index]
                af = min(af + step, maximum)
        out[index] = sar
    return out


def _williams_r(prices: Array, window: int = 14) -> Array:
    out = np.full(prices.shape, np.nan, dtype=float)
    if prices.size < window:
        return out
    for index in range(window - 1, prices.size):
        chunk = prices[index - window + 1 : index + 1]
        highest = float(np.nanmax(chunk))
        lowest = float(np.nanmin(chunk))
        if highest - lowest > _EPS:
            out[index] = -100.0 * (highest - prices[index]) / (highest - lowest)
        else:
            out[index] = -50.0
    return out


def _kdj(prices: Array, window: int = 9) -> tuple[Array, Array, Array]:
    k_values = np.full(prices.shape, np.nan, dtype=float)
    d_values = np.full(prices.shape, np.nan, dtype=float)
    j_values = np.full(prices.shape, np.nan, dtype=float)
    if prices.size < window:
        return k_values, d_values, j_values
    k = d = 50.0
    for index in range(window - 1, prices.size):
        chunk = prices[index - window + 1 : index + 1]
        highest = float(np.nanmax(chunk))
        lowest = float(np.nanmin(chunk))
        rsv = 50.0 if highest - lowest <= _EPS else (prices[index] - lowest) / (highest - lowest) * 100.0
        k = 2.0 / 3.0 * k + 1.0 / 3.0 * rsv
        d = 2.0 / 3.0 * d + 1.0 / 3.0 * k
        j = 3.0 * k - 2.0 * d
        k_values[index], d_values[index], j_values[index] = k, d, j
    return k_values, d_values, j_values


def _dmi(prices: Array, window: int = 14) -> tuple[Array, Array, Array]:
    size = prices.size
    plus_dm = np.zeros(size)
    minus_dm = np.zeros(size)
    if size > 1:
        up = np.diff(prices, prepend=prices[0])
        down = -np.diff(prices, prepend=prices[0])
        plus_dm = np.where((up > down) & (up > 0), up, 0.0)
        minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr = _true_range(prices)
    atr = ema(tr, window)
    plus_di = 100.0 * _safe_divide(ema(plus_dm, window), atr)
    minus_di = 100.0 * _safe_divide(ema(minus_dm, window), atr)
    dx = 100.0 * _safe_divide(np.abs(plus_di - minus_di), plus_di + minus_di)
    adx = ema(dx, window)
    return plus_di, minus_di, adx


def _mfi(prices: Array, volumes: Array, window: int = 14) -> Array:
    flow = prices * volumes
    positive = np.zeros(prices.shape)
    negative = np.zeros(prices.shape)
    if prices.size > 1:
        rising = np.diff(prices, prepend=prices[0]) > 0
        positive[rising] = flow[rising]
        negative[~rising] = flow[~rising]
    pos_sum = _rolling(positive, window, np.nansum)
    neg_sum = _rolling(negative, window, np.nansum)
    ratio = _safe_divide(pos_sum, neg_sum)
    return 100.0 - 100.0 / (1.0 + ratio)


def _obv(prices: Array, volumes: Array) -> Array:
    out = np.full(prices.shape, np.nan, dtype=float)
    if prices.size == 0:
        return out
    value = 0.0
    out[0] = 0.0
    for index in range(1, prices.size):
        if prices[index] > prices[index - 1]:
            value += volumes[index]
        elif prices[index] < prices[index - 1]:
            value -= volumes[index]
        out[index] = value
    return out


def _trix(prices: Array, window: int = 15) -> Array:
    triple = ema(ema(ema(prices, window), window), window)
    out = np.full(prices.shape, np.nan, dtype=float)
    if triple.size > 1:
        out[1:] = _safe_divide(np.diff(triple) * 100.0, np.abs(triple[:-1]))
    return out


def _emv(prices: Array, volumes: Array, window: int = 14) -> Array:
    distance = _diff(prices)
    box = _safe_divide(volumes, np.maximum(prices, _EPS)) * 10000.0
    raw = _safe_divide(distance, np.maximum(box, _EPS)) * 100.0
    return sma(raw, window)


def _roc(prices: Array, window: int = 12) -> Array:
    out = np.full(prices.shape, np.nan, dtype=float)
    if prices.size > window:
        base = prices[:-window]
        out[window:] = _safe_divide(prices[window:] - base, np.abs(base)) * 100.0
    return out


def _momentum(prices: Array, window: int = 12) -> Array:
    out = np.full(prices.shape, np.nan, dtype=float)
    if prices.size > window:
        out[window:] = prices[window:] - prices[:-window]
    return out


def _cci(prices: Array, window: int = 20) -> Array:
    typical = prices
    mean = sma(typical, window)
    deviation = _rolling(typical, window, lambda chunk: float(np.nanmean(np.abs(chunk - np.nanmean(chunk)))))
    return _safe_divide(typical - mean, 0.015 * np.maximum(deviation, _EPS))


def _bollinger(prices: Array, window: int = 20, spread: float = 2.0) -> tuple[Array, Array, Array]:
    middle = sma(prices, window)
    std = rolling_std(prices, window)
    return middle + spread * std, middle, middle - spread * std


def _macd(prices: Array) -> tuple[Array, Array, Array]:
    fast = ema(prices, 12)
    slow = ema(prices, 26)
    macd = fast - slow
    signal = ema(np.nan_to_num(macd, nan=0.0), 9)
    signal[np.isnan(macd)] = np.nan
    return macd, signal, macd - signal


def _stoch_rsi(prices: Array) -> tuple[Array, Array]:
    rsi = _rsi(prices, 14)
    window = 14
    k = np.full(prices.shape, np.nan, dtype=float)
    if prices.size >= window:
        for index in range(window - 1, prices.size):
            chunk = rsi[index - window + 1 : index + 1]
            if np.all(np.isnan(chunk)):
                continue
            lowest = float(np.nanmin(chunk))
            highest = float(np.nanmax(chunk))
            if highest - lowest <= _EPS:
                k[index] = 50.0
            else:
                k[index] = (rsi[index] - lowest) / (highest - lowest) * 100.0
    d = sma(k, 3)
    return k, d


def compute(name: str, prices: Sequence[float], volumes: Sequence[float]) -> Indicator | None:
    """Compute one indicator, or return ``None`` when it is unknown."""
    price, volume = _to_arrays(prices, volumes)
    if price.size == 0:
        return None
    name = name.upper()
    if name == "KDL":
        name = "KDJ"
    if name == "VOL":
        return Indicator("VOL", pane=False, ylabel="Объём")
    if name == "MA":
        return Indicator("MA", pane=False, lines=[
            Line("MA 7", sma(price, 7)),
            Line("MA 25", sma(price, 25)),
            Line("MA 99", sma(price, 99), dashed=True),
        ])
    if name == "EMA":
        return Indicator("EMA", pane=False, lines=[
            Line("EMA 12", ema(price, 12)),
            Line("EMA 26", ema(price, 26)),
        ])
    if name == "BOLL":
        upper, middle, lower = _bollinger(price)
        return Indicator("BOLL", pane=False, bands=True, lines=[
            Line("BB+", upper),
            Line("BB", middle),
            Line("BB-", lower),
        ])
    if name == "SAR":
        return Indicator("SAR", pane=False, lines=[Line("SAR", _parabolic_sar(price), "accent")])
    if name == "MACD":
        macd, signal, histogram = _macd(price)
        return Indicator("MACD", pane=True, ylabel="MACD", zero_line=True, histogram=histogram, lines=[
            Line("MACD", macd),
            Line("Signal", signal),
        ])
    if name == "KDJ":
        k, d, j = _kdj(price)
        return Indicator("KDJ", pane=True, ylabel="KDJ", zero_line=True, lines=[
            Line("K", k), Line("D", d), Line("J", j)
        ])
    if name == "RSI":
        rsi = _rsi(price)
        return Indicator("RSI", pane=True, ylabel="RSI", lines=[Line("RSI 14", rsi)])
    if name == "STOCHRSI":
        k, d = _stoch_rsi(price)
        return Indicator("StochRSI", pane=True, ylabel="Stoch RSI", lines=[Line("K", k), Line("D", d)])
    if name == "OBV":
        return Indicator("OBV", pane=True, ylabel="OBV", zero_line=True, lines=[Line("OBV", _obv(price, volume))])
    if name == "MFI":
        return Indicator("MFI", pane=True, ylabel="MFI", lines=[Line("MFI 14", _mfi(price, volume))])
    if name == "TRIX":
        return Indicator("TRIX", pane=True, ylabel="TRIX", zero_line=True, lines=[Line("TRIX", _trix(price))])
    if name == "EMV":
        return Indicator("EMV", pane=True, ylabel="EMV", zero_line=True, lines=[Line("EMV", _emv(price, volume))])
    if name == "WR":
        return Indicator("WR", pane=True, ylabel="%R", lines=[Line("%R", _williams_r(price))])
    if name == "ROC":
        return Indicator("ROC", pane=True, ylabel="ROC, %", zero_line=True, lines=[Line("ROC", _roc(price))])
    if name == "MTM":
        return Indicator("MTM", pane=True, ylabel="MTM", zero_line=True, lines=[Line("MTM", _momentum(price))])
    if name == "DMI":
        plus_di, minus_di, adx = _dmi(price)
        return Indicator("DMI", pane=True, ylabel="DMI", lines=[
            Line("+DI", plus_di), Line("-DI", minus_di), Line("ADX", adx)
        ])
    if name == "CCI":
        return Indicator("CCI", pane=True, ylabel="CCI", zero_line=True, lines=[Line("CCI", _cci(price))])
    return None


def compute_many(names: Iterable[str], prices: Sequence[float], volumes: Sequence[float]) -> list[Indicator]:
    result = []
    for name in names:
        indicator = compute(name, prices, volumes)
        if indicator is not None:
            result.append(indicator)
    return result
