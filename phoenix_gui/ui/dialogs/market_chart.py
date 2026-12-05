"""Advanced, exchange-style NovaCoin price chart.

The dialog is deliberately self-contained: it takes a ``MarketSeries`` and
theme tokens, so it can be opened from the dashboard without touching the
network.  Panning, wheel zooming, percentage scaling and indicator panes are
all local matplotlib interactions.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.dates import AutoDateLocator, DateFormatter, date2num
from matplotlib.figure import Figure
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...core.indicators import (
    DEFAULT_INDICATORS,
    GROUPS,
    LABELS,
    OVERLAYS,
    Indicator,
    compute_many,
)
from ..widgets.chart import mask_numeric_artists
from ..widgets.card import Pill, action_button

_RANGES = (("30 дней", 30), ("90 дней", 90), ("180 дней", 180), ("1 год", 365), ("Все данные", 0))
_MAX_PANES = 6
_LINE_COLORS = ("accent", "info", "warning", "positive", "negative", "muted")


def _parse_day(value: str) -> date | None:
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


class MarketChartDialog(QDialog):
    """Full-window chart with panning, zooming and technical indicators."""

    def __init__(self, series, tokens: dict[str, str], translations=None, parent=None, mask_numbers: bool = False):
        super().__init__(parent)
        self.setObjectName("MarketChartDialog")
        self.setWindowTitle("NovaCoin — расширенный график")
        self.setModal(True)
        self.resize(1180, 800)
        self.setMinimumSize(900, 620)
        self._tokens = dict(tokens or {})
        self._translations = translations
        self._mask_numbers = mask_numbers
        self._indicators: set[str] = set(DEFAULT_INDICATORS)
        self._percent = False
        self._pan_start: tuple[float, float, tuple[float, float]] | None = None
        self._pan_axes = None
        self._range_days = 90
        self._computed: list[Indicator] = []
        self._panes: list = []
        self._price_data = np.asarray([], dtype=float)
        self._volume_data = np.asarray([], dtype=float)
        self._days: list[date] = []
        self._load_series(series)
        self._build_ui()
        self._redraw(initial=True)

    # ------------------------------------------------------------------
    # data / UI
    # ------------------------------------------------------------------
    def _load_series(self, series) -> None:
        days: list[date] = []
        prices: list[float] = []
        volumes: list[float] = []
        for point in getattr(series, "points", []):
            day = _parse_day(getattr(point, "day", ""))
            if day is None:
                continue
            days.append(day)
            prices.append(float(getattr(point, "price", 0.0) or 0.0))
            volumes.append(float(getattr(point, "volume", 0.0) or 0.0))
        if not days and getattr(series, "points", None):
            days = [date.today() - timedelta(days=i) for i in range(len(series.points))]
        self._days = days
        self._price_data = np.asarray(prices, dtype=float)
        self._volume_data = np.asarray(volumes, dtype=float)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.title_label = QLabel("Курс NovaCoin")
        self.title_label.setObjectName("PageTitle")
        self.subtitle_label = QLabel("Дневные закрытия, объём и технические индикаторы")
        self.subtitle_label.setObjectName("PageSubtitle")
        title_box.addWidget(self.title_label)
        title_box.addWidget(self.subtitle_label)
        header.addLayout(title_box)
        header.addStretch(1)
        self.info_pill = Pill("—", "neutral")
        header.addWidget(self.info_pill)
        layout.addLayout(header)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)
        self.range_combo = QComboBox()
        for label, days in _RANGES:
            self.range_combo.addItem(label, days)
        self.range_combo.setCurrentIndex(1)
        self.range_combo.currentIndexChanged.connect(lambda _index: self._redraw())
        toolbar.addWidget(self.range_combo, 0)

        self.percent_box = QCheckBox("Проценты")
        self.percent_box.setToolTip("Показывать изменение от начала выбранного периода, %")
        self.percent_box.toggled.connect(self._on_percent_toggled)
        toolbar.addWidget(self.percent_box)

        self.volume_box = QCheckBox("Объём")
        self.volume_box.setChecked("VOL" in self._indicators)
        self.volume_box.toggled.connect(lambda checked: self._toggle_indicator("VOL", checked))
        toolbar.addWidget(self.volume_box)

        toolbar.addStretch(1)
        self.reset_button = action_button(
            "Сброс масштаба",
            "refresh",
            "GhostButton",
            self._tokens.get("muted", "#A2A9B4"),
        )
        self.reset_button.clicked.connect(lambda: self._redraw())
        toolbar.addWidget(self.reset_button)
        close_button = QPushButton("Закрыть")
        close_button.setObjectName("GhostButton")
        close_button.clicked.connect(self.accept)
        toolbar.addWidget(close_button)
        layout.addLayout(toolbar)

        strip = QFrame()
        strip.setObjectName("Card")
        strip_layout = QVBoxLayout(strip)
        strip_layout.setContentsMargins(12, 8, 12, 8)
        strip_layout.setSpacing(4)
        self.indicator_boxes: dict[str, QCheckBox] = {}
        for group_name, names in GROUPS:
            row = QHBoxLayout()
            row.setSpacing(8)
            label = QLabel(group_name)
            label.setObjectName("CardCaption")
            label.setMinimumWidth(92)
            row.addWidget(label)
            for name in names:
                box = QCheckBox(LABELS.get(name, name))
                box.setChecked(name in self._indicators)
                box.toggled.connect(lambda checked, key=name: self._toggle_indicator(key, checked))
                self.indicator_boxes[name] = box
                row.addWidget(box)
            row.addStretch(1)
            strip_layout.addLayout(row)
        layout.addWidget(strip)

        self.figure = Figure(figsize=(11.2, 6.0), dpi=100)
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.canvas.setMinimumHeight(430)
        self.canvas.mpl_connect("scroll_event", self._on_scroll)
        self.canvas.mpl_connect("button_press_event", self._on_press)
        self.canvas.mpl_connect("motion_notify_event", self._on_motion)
        self.canvas.mpl_connect("button_release_event", self._on_release)
        holder = QFrame()
        holder.setObjectName("Card")
        holder_layout = QVBoxLayout(holder)
        holder_layout.setContentsMargins(8, 8, 8, 8)
        holder_layout.addWidget(self.canvas)
        layout.addWidget(holder, 1)
        self.hint_label = QLabel(
            "Колесо мыши — масштаб по времени, перетаскивание — прокрутка, двойной клик — сброс."
        )
        self.hint_label.setObjectName("HintText")
        layout.addWidget(self.hint_label)

    # ------------------------------------------------------------------
    # drawing
    # ------------------------------------------------------------------
    def _colors(self) -> dict[str, str]:
        defaults = {
            "bg": "#08090B",
            "surface": "#111317",
            "text": "#F2F4F7",
            "muted": "#A2A9B4",
            "faint": "#6E7683",
            "border": "#22262D",
            "chart_grid": "#232830",
            "accent": "#E6EAF0",
            "positive": "#58C99A",
            "negative": "#E06C7B",
            "warning": "#D6B36A",
            "info": "#7FA9D8",
        }
        return {key: self._tokens.get(key, value) for key, value in defaults.items()}

    def _active_panes(self) -> list[str]:
        names = []
        for name in LABELS:
            if name in self._indicators and name not in OVERLAYS and name != "VOL":
                names.append(name)
        return names

    def _on_percent_toggled(self, checked: bool) -> None:
        self._percent = bool(checked)
        self._redraw()

    def _toggle_indicator(self, name: str, checked: bool) -> None:
        if checked:
            panes = set(self._active_panes())
            if name not in OVERLAYS and name != "VOL" and len(panes - {name}) >= _MAX_PANES:
                self.hint_label.setText("Одновременно можно включить не более шести панелей индикаторов.")
                box = self.indicator_boxes.get(name)
                if box is not None:
                    box.blockSignals(True)
                    box.setChecked(False)
                    box.blockSignals(False)
                return
            self._indicators.add(name)
        else:
            self._indicators.discard(name)
        if name == "VOL" and self.volume_box.isChecked() != checked:
            self.volume_box.blockSignals(True)
            self.volume_box.setChecked(checked)
            self.volume_box.blockSignals(False)
        box = self.indicator_boxes.get(name)
        if box is not None and box.isChecked() != checked:
            box.blockSignals(True)
            box.setChecked(checked)
            box.blockSignals(False)
        self._redraw()

    def _redraw(self, initial: bool = False) -> None:
        if not self._days or self._price_data.size == 0:
            self.figure.clear()
            self.figure.patch.set_facecolor(self._colors()["bg"])
            self._show_empty()
            return
        colors = self._colors()
        self._range_days = int(self.range_combo.currentData() or 0)
        self._computed = compute_many(self._indicators, self._price_data, self._volume_data)
        pane_names = self._active_panes()
        self.figure.clear()
        self.figure.patch.set_facecolor(colors["bg"])
        grid = self.figure.add_gridspec(
            len(pane_names) + 1,
            1,
            height_ratios=[3.2] + [1.0] * len(pane_names),
            hspace=0.10,
            left=0.095,
            right=0.975,
            top=0.97,
            bottom=0.08,
        )
        self._price_axes = self.figure.add_subplot(grid[0])
        self._panes = [self._price_axes]
        for index, name in enumerate(pane_names):
            axes = self.figure.add_subplot(grid[index + 1], sharex=self._price_axes)
            self._panes.append(axes)
        self._x_values = np.asarray([date2num(day) for day in self._days], dtype=float)
        x_min, x_max = self._initial_window()
        self._apply_axes_style(self._price_axes, colors)
        self._draw_price(self._price_axes, colors, x_min, x_max)
        for index, name in enumerate(pane_names):
            self._draw_pane(self._panes[index + 1], name, colors)
            self._apply_axes_style(self._panes[index + 1], colors)
            self._panes[index + 1].tick_params(labelbottom=False)
        self._panes[-1].tick_params(labelbottom=True)
        self._format_dates(self._panes[-1], colors)
        for axes in self._panes[1:]:
            axes.set_ylim(*self._pane_limits(axes))
        self._set_window(x_min, x_max)
        self._update_info(colors)
        self.figure.canvas.draw_idle()
        if self._mask_numbers:
            mask_numeric_artists(self.figure, self._tokens)
            self.figure.canvas.draw_idle()
        if initial:
            self._retranslate()

    def _show_empty(self) -> None:
        axes = self.figure.add_subplot(111)
        axes.set_facecolor(self._colors()["bg"])
        axes.axis("off")
        axes.text(
            0.5,
            0.5,
            "Недостаточно данных для графика",
            ha="center",
            va="center",
            color=self._colors()["muted"],
            fontsize=11,
        )
        self.figure.canvas.draw_idle()

    def _initial_window(self) -> tuple[float, float]:
        x_values = self._x_values
        if self._range_days and x_values.size > 1:
            cutoff = x_values[-1] - float(self._range_days)
            visible = x_values[x_values >= cutoff]
            start = float(visible[0]) if visible.size >= 2 else float(x_values[4] if x_values.size > 4 else x_values[0])
        else:
            start = float(x_values[0])
        end = float(x_values[-1])
        if end <= start:
            end = start + 1.0
        return start, end

    def _draw_price(self, axes, colors: dict[str, str], x_min: float, x_max: float) -> None:
        values = self._price_values()
        axes.plot(self._x_values, values, color=colors["accent"], linewidth=1.35, label="Цена")
        axes.fill_between(
            self._x_values,
            values,
            self._percent_base(values),
            color=colors["accent"],
            alpha=0.06,
            linewidth=0,
        )
        # volume overlay
        if "VOL" in self._indicators and self._volume_data.size == values.size:
            twin = axes.twinx()
            volumes = self._volume_data
            twin.bar(self._x_values, volumes, width=0.72, color=colors["muted"], alpha=0.16, linewidth=0)
            twin.set_ylim(0, max(float(np.nanmax(volumes)) * 4.0, 1.0))
            twin.tick_params(colors=colors["faint"], labelsize=7)
            for spine in twin.spines.values():
                spine.set_visible(False)
        pane_indicators = {indicator.name.upper(): indicator for indicator in self._computed}
        color_index = 0
        for overlay in OVERLAYS:
            indicator = pane_indicators.get(overlay)
            if indicator is None:
                continue
            for line in indicator.lines:
                color = colors.get(line.color if line.color in colors else "info", colors["info"])
                if overlay == "SAR":
                    axes.scatter(self._x_values, line.values, s=3.5, color=colors["info"], label="SAR")
                    continue
                axes.plot(
                    self._x_values,
                    line.values,
                    color=color,
                    linewidth=line.width,
                    linestyle="--" if line.dashed else "-",
                    label=line.label,
                )
                color_index += 1
            if indicator.bands:
                valid = np.isfinite(indicator.lines[0].values) & np.isfinite(indicator.lines[2].values)
                axes.fill_between(
                    self._x_values,
                    indicator.lines[2].values,
                    indicator.lines[0].values,
                    where=valid,
                    color=colors["info"],
                    alpha=0.07,
                    linewidth=0,
                )
        if axes.get_legend_handles_labels()[0]:
            axes.legend(
                loc="upper left", fontsize=7, frameon=False, labelcolor=colors["muted"], ncol=3
            )
        axes.set_xlim(x_min, x_max)
        axes.set_ylabel("USD" if not self._percent else "%", color=colors["faint"], fontsize=8)
        axes.yaxis.set_major_formatter(
            _PercentFormatter() if self._percent else _PriceFormatter()
        )
        axes.tick_params(colors=colors["faint"], labelsize=7.5)
        axes.yaxis.set_label_coords(-0.065, 0.5)

    def _draw_pane(self, axes, name: str, colors: dict[str, str]) -> None:
        indicator = next((item for item in self._computed if item.name.upper() == name), None)
        if indicator is None:
            return
        if indicator.histogram is not None:
            values = indicator.histogram
            positive = values >= 0
            axes.bar(
                self._x_values[positive],
                values[positive],
                width=0.72,
                color=colors["positive"],
                alpha=0.55,
                linewidth=0,
            )
            axes.bar(
                self._x_values[~positive],
                values[~positive],
                width=0.72,
                color=colors["negative"],
                alpha=0.55,
                linewidth=0,
            )
        for index, line in enumerate(indicator.lines):
            color_name = line.color if line.color in colors else _LINE_COLORS[index % len(_LINE_COLORS)]
            axes.plot(
                self._x_values,
                line.values,
                color=colors.get(color_name, colors["accent"]),
                linewidth=line.width,
                linestyle="--" if line.dashed else "-",
                label=line.label,
            )
        if indicator.zero_line:
            axes.axhline(0, color=colors["border"], linewidth=0.8)
        axes.set_ylabel(indicator.ylabel or name, color=colors["faint"], fontsize=7.5)
        axes.yaxis.set_label_coords(-0.05, 0.5)
        axes.tick_params(colors=colors["faint"], labelsize=7)
        axes.legend(loc="upper left", fontsize=6.5, frameon=False, labelcolor=colors["muted"], ncol=3)

    def _apply_axes_style(self, axes, colors: dict[str, str]) -> None:
        axes.set_facecolor(colors["surface"])
        axes.grid(True, color=colors["chart_grid"], linewidth=0.6, alpha=0.7)
        axes.set_axisbelow(True)
        for spine in axes.spines.values():
            spine.set_color(colors["border"])
            spine.set_linewidth(0.8)
        axes.tick_params(colors=colors["faint"])

    def _format_dates(self, axes, colors: dict[str, str]) -> None:
        locator = AutoDateLocator(minticks=3, maxticks=8)
        axes.xaxis.set_major_locator(locator)
        axes.xaxis.set_major_formatter(DateFormatter("%d.%m.%y"))
        axes.tick_params(axis="x", colors=colors["faint"], labelsize=7)

    def _price_values(self) -> np.ndarray:
        values = np.asarray(self._price_data, dtype=float)
        if self._percent:
            first = float(values[0]) if values.size else 0.0
            if abs(first) < 1e-12:
                return np.zeros_like(values)
            return (values / first - 1.0) * 100.0
        return values

    @staticmethod
    def _percent_base(values: np.ndarray) -> float | np.ndarray:
        return 0.0

    def _pane_limits(self, axes) -> tuple[float, float]:
        values = []
        for line in axes.lines:
            values.append(np.asarray(line.get_ydata(), dtype=float))
        low, high = self._finite_range(values)
        return low, high

    def _set_window(self, x_min: float, x_max: float) -> None:
        for axes in self._panes:
            axes.set_xlim(x_min, x_max)
        self._autoscale_visible()

    def _autoscale_visible(self) -> None:
        if not hasattr(self, "_panes") or not self._panes:
            return
        x_min, x_max = self._panes[0].get_xlim()
        for axes in self._panes:
            values = [np.asarray(line.get_ydata(), dtype=float) for line in axes.lines]
            values = [array for array in values if array.size]
            mask = (self._x_values >= x_min) & (self._x_values <= x_max)
            if not np.any(mask):
                continue
            visible = []
            for array in values:
                if array.size == self._x_values.size:
                    visible.append(array[mask])
            finite = [array[np.isfinite(array)] for array in visible]
            flat = np.concatenate([array for array in finite if array.size]) if finite else np.asarray([])
            if flat.size == 0:
                continue
            low, high = float(np.nanmin(flat)), float(np.nanmax(flat))
            if high <= low:
                high = low + 1.0
            margin = (high - low) * 0.08 or 0.5
            axes.set_ylim(low - margin, high + margin)

    @staticmethod
    def _finite_range(arrays: list[np.ndarray]) -> tuple[float, float]:
        flat = np.concatenate([array[np.isfinite(array)] for array in arrays if array.size]) if arrays else np.asarray([])
        if flat.size == 0:
            return -1.0, 1.0
        low, high = float(np.nanmin(flat)), float(np.nanmax(flat))
        if high <= low:
            high = low + 1.0
        margin = (high - low) * 0.08 or 0.5
        return low - margin, high + margin

    def _update_info(self, colors: dict[str, str]) -> None:
        values = self._price_values()
        if values.size < 2:
            return
        last = float(values[-1])
        first = float(values[0])
        change = last - first
        if self._percent:
            text = f"{last:+.2f}%"
        else:
            text = f"{last:.6f} USD"
        level = "positive" if change >= 0 else "negative"
        self.info_pill.set_level(level)
        self.info_pill.set_text(text)
        self.subtitle_label.setText(
            f"Дневные закрытия и объём · {len(values)} точек · {text} за период"
        )

    def _retranslate(self) -> None:
        self.hint_label.setText(
            "Колесо мыши — масштаб по времени, перетаскивание — прокрутка, двойной клик — сброс."
        )

    # ------------------------------------------------------------------
    # interactions
    # ------------------------------------------------------------------
    def _on_scroll(self, event) -> None:
        if event.inaxes not in self._panes or event.xdata is None:
            return
        axes = self._panes[0]
        x_min, x_max = axes.get_xlim()
        span = x_max - x_min
        factor = 1.18 if event.button == "down" else 0.85
        center = float(event.xdata)
        new_span = min(max(span * factor, 2.0), max(self._x_values[-1] - self._x_values[0], 2.0))
        ratio = (center - x_min) / span if span else 0.5
        new_min = center - new_span * ratio
        new_max = new_min + new_span
        if new_min < self._x_values[0]:
            new_min = float(self._x_values[0])
            new_max = new_min + new_span
        if new_max > self._x_values[-1]:
            new_max = float(self._x_values[-1])
            new_min = max(float(self._x_values[0]), new_max - new_span)
        for pane in self._panes:
            pane.set_xlim(new_min, new_max)
        self._autoscale_visible()
        self.figure.canvas.draw_idle()

    def _on_press(self, event) -> None:
        if event.inaxes in self._panes and event.button == 1:
            if event.dblclick:
                self._redraw()
                return
            axes = self._panes[0]
            self._pan_start = (event.x, event.xdata, axes.get_xlim())
            self._pan_axes = event.inaxes
        elif event.dblclick and event.inaxes in self._panes:
            self._redraw()

    def _on_motion(self, event) -> None:
        if self._pan_start is None or event.xdata is None:
            return
        x_start, xdata_start, limits = self._pan_start
        if event.x is None or event.xdata is None:
            return
        axes = self._panes[0]
        start_limit, end_limit = limits
        span = end_limit - start_limit
        if span <= 0:
            return
        width = max(self.canvas.width(), 1)
        delta = (event.x - x_start) / width * span
        new_min = start_limit - delta
        new_max = end_limit - delta
        if new_min < self._x_values[0]:
            new_min = float(self._x_values[0])
            new_max = new_min + span
        if new_max > self._x_values[-1]:
            new_max = float(self._x_values[-1])
            new_min = max(float(self._x_values[0]), new_max - span)
        for pane in self._panes:
            pane.set_xlim(new_min, new_max)
        self._autoscale_visible()
        self.figure.canvas.draw_idle()

    def _on_release(self, event) -> None:
        self._pan_start = None
        self._pan_axes = None



class _PriceFormatter:
    def __call__(self, value, position=None):
        if abs(value) >= 1:
            return f"{value:,.2f}".replace(",", " ")
        return f"{value:.6f}"


class _PercentFormatter:
    def __call__(self, value, position=None):
        return f"{value:+.1f}%"
