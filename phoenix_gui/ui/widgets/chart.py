"""Matplotlib charts and a lightweight sparkline for dashboard cards."""

from __future__ import annotations

import functools
from datetime import datetime
from typing import TYPE_CHECKING, Iterable, Sequence

import matplotlib

matplotlib.use("QtAgg")

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402
from PyQt6.QtCore import QPointF, QRectF, QTimer, Qt, pyqtSignal  # noqa: E402
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QAbstractScrollArea,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .icons import icon  # noqa: E402

from ...core.formatting import format_amount  # noqa: E402
from ...core.indicators import LABELS as INDICATOR_LABELS, compute as compute_indicator  # noqa: E402

if TYPE_CHECKING:
    from ...i18n import TranslationManager


def _has_digits(text: str) -> bool:
    """Return whether a text contains any digit."""
    return any(character.isdigit() for character in str(text))


def _recorded(method):
    """Remember the last plot call so a theme change can replay it."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        self._last = (method.__name__, args, kwargs)
        return method(self, *args, **kwargs)

    return wrapper


class MplCanvas(FigureCanvasQTAgg):
    """Matplotlib canvas that keeps the card colour and supports fast panning."""

    panPixels = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the canvas with a themed, expanding figure."""
        self.figure = Figure(figsize=(4.2, 2.6), dpi=100)
        self.figure.patch.set_alpha(0.0)
        super().__init__(self.figure)
        self.setParent(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(140)
        self.axes = self.figure.add_subplot(111)
        self._bg = "#111317"
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(40)
        self._resize_timer.timeout.connect(self._apply_size)
        self._drag_x: int | None = None
        self._drag_last: int | None = None

    def _apply_size(self) -> None:
        """Match the figure to the widget size so nothing is stretched."""
        width = max(40, self.width())
        height = max(30, self.height())
        dpi = max(72, int(self.logicalDpiX()))
        if self.figure.get_dpi() != dpi:
            self.figure.set_dpi(dpi)
        self.figure.set_size_inches(width / dpi, height / dpi, forward=False)
        self.figure.tight_layout(pad=0.45)
        self.draw_idle()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Debounce figure resizing to the widget geometry."""
        super().resizeEvent(event)
        self._resize_timer.start()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Make sure the first paint already uses the full widget size."""
        super().showEvent(event)
        self._apply_size()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Start a horizontal drag; the window only moves once it is expanded."""
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_x = int(event.position().x())
            self._drag_last = self._drag_x
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Emit pixel deltas while dragging so the panel can shift its window."""
        if self._drag_last is not None and event.buttons() & Qt.MouseButton.LeftButton:
            x = int(event.position().x())
            delta = x - self._drag_last
            self._drag_last = x
            if delta:
                self.panPixels.emit(delta)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Finish the drag and let the panel rebase percent mode if needed."""
        self._drag_x = None
        self._drag_last = None
        self.unsetCursor()
        owner = self.parentWidget()
        if isinstance(owner, ChartPanel):
            owner.pan_finished()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Zoom the expanded chart, otherwise forward the wheel to the page."""
        owner = self.parentWidget()
        if isinstance(owner, ChartPanel) and owner.is_expanded():
            owner.zoom_by(1 if event.angleDelta().y() > 0 else -1)
            event.accept()
            return
        parent = owner
        while parent is not None:
            if isinstance(parent, QAbstractScrollArea):
                QApplication.sendEvent(parent.viewport(), event)
                event.accept()
                return
            parent = parent.parentWidget()
        event.ignore()

    def set_background(self, color: str) -> None:
        """Remember the card colour so a cleared figure never turns white."""
        self._bg = color
        self.figure.set_facecolor(color)
        self.figure.patch.set_alpha(1.0)
        if hasattr(self, "axes") and self.axes is not None:
            self.axes.set_facecolor(color)
            self.axes.patch.set_alpha(1.0)

    def clear(self) -> None:
        """Remove all axes content but keep the themed background."""
        self.figure.clear()
        self.figure.set_facecolor(self._bg)
        self.figure.patch.set_alpha(1.0)
        self.axes = self.figure.add_subplot(111)
        self.axes.set_facecolor(self._bg)
        self.axes.patch.set_alpha(1.0)

class ChartPanel(QFrame):
    """Card with a title and a themed matplotlib chart."""

    expandRequested = pyqtSignal()
    moreDataRequested = pyqtSignal(int)
    panRequested = pyqtSignal(int)

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        parent: QWidget | None = None,
        translations: "TranslationManager | None" = None,
    ) -> None:
        """Initialize the ChartPanel instance."""
        super().__init__(parent)
        self._translations = translations
        self.setObjectName("Card")
        self._title = title
        self._subtitle = subtitle
        self._tokens: dict[str, str] = {}
        self._last: tuple[str, tuple, dict] | None = None
        self._expandable = False
        self._advanced = False
        self._expanded = False
        self._market_data: tuple[list[str], list[float], list[float]] | None = None
        self._range_days = 30
        self._percent = False
        self._show_volume = True
        self._metrics: list[str] = []
        self._visible_days = 30
        self._candles = False
        self._metric_buttons: dict[str, QPushButton] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(6)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("CardTitle")
        self.subtitle_label = QLabel(subtitle, self)
        self.subtitle_label.setObjectName("HintText")
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setVisible(bool(subtitle))
        self.expand_button = QPushButton(self)
        self.expand_button.setObjectName("IconButton")
        self.expand_button.setFixedSize(28, 28)
        self.expand_button.setToolTip("Развернуть график")
        self.expand_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_button.clicked.connect(self.expandRequested.emit)
        self.expand_button.hide()
        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(self.expand_button)
        layout.addLayout(header)
        layout.addWidget(self.subtitle_label)
        self.controls = QWidget(self)
        controls_layout = QVBoxLayout(self.controls)
        controls_layout.setContentsMargins(0, 1, 0, 1)
        controls_layout.setSpacing(4)
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(10)
        self.range_combo = QComboBox(self.controls)
        for days, text in ((30, "30 дней"), (90, "90 дней"), (180, "180 дней"), (365, "365 дней"), (0, "Все данные")):
            self.range_combo.addItem(text, days)
        self.range_combo.setCurrentIndex(0)
        self.range_combo.setFixedWidth(120)
        self.candle_box = QCheckBox("Свечи", self.controls)
        self.candle_box.setChecked(False)
        self.percent_box = QCheckBox("Проценты", self.controls)
        self.volume_box = QCheckBox("Объём", self.controls)
        self.volume_box.setChecked(True)
        self.reset_button = QPushButton("Сброс", self.controls)
        self.reset_button.setObjectName("GhostButton")
        self.reset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_button.setToolTip("Вернуть последние 30 дней и автомасштаб")
        self.reset_button.clicked.connect(self.reset_view)
        self.reset_button.setVisible(False)
        self.metric_counter = QLabel("Метрики 0/5", self.controls)
        self.metric_counter.setObjectName("HintText")
        toolbar.addWidget(self.range_combo)
        toolbar.addWidget(self.candle_box)
        toolbar.addWidget(self.percent_box)
        toolbar.addWidget(self.volume_box)
        toolbar.addWidget(self.reset_button)
        toolbar.addStretch(1)
        toolbar.addWidget(self.metric_counter)
        controls_layout.addLayout(toolbar)
        self.metric_grid = QGridLayout()
        self.metric_grid.setContentsMargins(0, 0, 0, 0)
        self.metric_grid.setHorizontalSpacing(4)
        self.metric_grid.setVerticalSpacing(4)
        for index, (name, label) in enumerate(INDICATOR_LABELS.items()):
            button = QPushButton(label, self.controls)
            button.setObjectName("SegmentButton")
            button.setCheckable(True)
            button.setFixedHeight(24)
            button.setMinimumWidth(0)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setToolTip(f"Наложить индикатор {label} на график (максимум 5)")
            button.setStyleSheet("padding: 1px 4px; font-size: 8pt;")
            button.toggled.connect(
                lambda checked, key=name: self._on_metric_toggled(key, checked)
            )
            self._metric_buttons[name] = button
            self.metric_grid.addWidget(button, index // 6, index % 6)
        controls_layout.addLayout(self.metric_grid)
        self.controls.setVisible(False)
        layout.addWidget(self.controls)
        self.canvas = MplCanvas(self)
        layout.addWidget(self.canvas, 1)
        self.range_combo.currentIndexChanged.connect(self._on_market_control_changed)
        self.percent_box.toggled.connect(self._on_market_control_changed)
        self.volume_box.toggled.connect(self._on_market_control_changed)
        self.candle_box.toggled.connect(self._on_market_control_changed)
        self.canvas.panPixels.connect(self.pan_by_pixels)

    def _tr(self, text: str) -> str:
        """Translate chart text through the active catalog."""
        if self._translations is None:
            return text
        return self._translations.tr(text)

    def set_tokens(self, tokens: dict[str, str]) -> None:
        """Store the current theme colors used by the next draw."""
        self._tokens = dict(tokens)
        self.canvas.set_background(self._card_color())
        self._layout_key = None
        if self._expandable:
            self.expand_button.setIcon(
                icon("maximize", self._muted_color(), 15)
            )

    def set_expandable(self, expandable: bool = True) -> None:
        """Show a button that lets the caller open a larger chart."""
        self._expandable = bool(expandable)
        self.expand_button.setVisible(self._expandable)
        if self._expandable:
            self.expand_button.setIcon(icon("maximize", self._muted_color(), 15))

    def set_compact(self, compact: bool) -> None:
        """Collapse the canvas when there is nothing to draw yet."""
        self.canvas.setMinimumHeight(130 if compact else 190)

    def set_subtitle(self, text: str) -> None:
        """Update the caption below the title."""
        self._subtitle = text
        self.subtitle_label.setText(text)
        self.subtitle_label.setVisible(bool(text))

    def show_message(self, text: str) -> None:
        """Show a centered message instead of a chart."""
        self._last = None
        self.canvas.clear()
        self._paint_canvas()
        axes = self.canvas.axes
        axes.set_axis_off()
        color = self._text_color()
        axes.text(
            0.5,
            0.5,
            text,
            ha="center",
            va="center",
            color=color,
            fontsize=10,
            wrap=True,
        )
        self.canvas.draw_idle()

    @_recorded
    def plot_balance(
        self,
        labels: Sequence[str],
        values: Sequence[float],
        accent: str | None = None,
        unit: str = "NVC",
    ) -> None:
        """Draw a filled balance line with a subtle area tint."""
        if not values:
            self.show_message(self._tr("Недостаточно данных для графика"))
            return
        accent = accent or self._tokens.get("accent", "#E6EAF0")
        self.canvas.clear()
        axes = self.canvas.axes
        x = list(range(len(values)))
        axes.plot(x, list(values), color=accent, linewidth=2.0, solid_capstyle="round")
        axes.fill_between(x, list(values), color=accent, alpha=0.13)
        axes.scatter([x[-1]], [values[-1]], color=accent, s=18, zorder=3)
        axes.set_xlim(0, max(1, len(values) - 1))
        self._style_axes(axes)
        self._set_x_labels(axes, labels)
        axes.yaxis.set_major_formatter(
            lambda value, _pos: format_amount(value, trim=True)
        )
        axes.set_ylabel(unit, color=self._muted_color(), fontsize=8, labelpad=6)
        self.canvas.figure.tight_layout(pad=0.6)
        self.canvas.draw_idle()

    @_recorded
    def plot_balance_history(
        self,
        labels: Sequence[str],
        values: Sequence[float],
        accent: str | None = None,
        unit: str = "NVC",
    ) -> None:
        """Draw the persisted daily balance history as a step-like line."""
        if not values:
            self.show_message(self._tr("История баланса пока пуста"))
            return
        accent = accent or self._tokens.get("accent", "#E6EAF0")
        self.canvas.clear()
        axes = self.canvas.axes
        x = list(range(len(values)))
        axes.plot(x, list(values), color=accent, linewidth=1.9, solid_capstyle="round")
        axes.fill_between(x, list(values), color=accent, alpha=0.10)
        axes.scatter([x[-1]], [values[-1]], color=accent, s=16, zorder=3)
        axes.annotate(
            format_amount(values[-1], trim=True),
            xy=(x[-1], values[-1]),
            xytext=(6, 6),
            textcoords="offset points",
            color=accent,
            fontsize=8,
        )
        axes.set_xlim(0, max(1, len(values) - 1))
        self._style_axes(axes)
        self._set_x_labels(axes, labels)
        axes.yaxis.set_major_formatter(
            lambda value, _pos: format_amount(value, trim=True)
        )
        axes.set_ylabel(unit, color=self._muted_color(), fontsize=8, labelpad=6)
        self.canvas.figure.tight_layout(pad=0.6)
        self.canvas.draw_idle()

    def enable_market_advanced(self) -> None:
        """Enable in-widget controls and indicator overlays for the market chart."""
        self._advanced = True
        self._metrics = ["MA", "EMA"]
        self.controls.setVisible(self._expanded)
        for name in self._metrics:
            button = self._metric_buttons.get(name)
            if button is not None:
                button.blockSignals(True)
                button.setChecked(True)
                button.blockSignals(False)
        self._update_metric_counter()

    def current_market_window(self) -> tuple[int, float, float]:
        """Return (days, last price, change %) for the window on screen."""
        data = self._market_data
        if not data:
            return (0, 0.0, 0.0)
        prices = [float(v) for v in data[1] if v == v and v > 0]
        if not prices:
            return (0, 0.0, 0.0)
        count = len(prices) if not self._range_days else min(len(prices), self._range_days)
        window = prices[-count:]
        first = window[0]
        change = (window[-1] - first) / first * 100.0 if first else 0.0
        return (len(window), window[-1], change)

    def is_expanded(self) -> bool:
        """Return True while the card occupies the whole overview page."""
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        """Switch between the compact card and the large in-page chart."""
        self._expanded = bool(expanded)
        self.controls.setVisible(self._expanded and self._advanced)
        self.range_combo.setVisible(not self._expanded)
        self.candle_box.setVisible(self._expanded and self._advanced)
        self.reset_button.setVisible(self._expanded)
        self._visible_days = 30 if self._expanded else self._range_days
        self._window_offset = 0
        self.canvas.setMinimumHeight(0 if self._expanded else 140)
        if self._expanded:
            self.expand_button.setIcon(icon("minimize", self._muted_color(), 15))
            self.expand_button.setToolTip("Свернуть график")
        else:
            self.expand_button.setIcon(icon("maximize", self._muted_color(), 15))
            self.expand_button.setToolTip("Развернуть график")
        if self._market_data is not None:
            self._redraw_market()

    def _on_metric_toggled(self, name: str, checked: bool) -> None:
        if name == "VOL":
            self._show_volume = checked
            self.volume_box.blockSignals(True)
            self.volume_box.setChecked(checked)
            self.volume_box.blockSignals(False)
            self._redraw_market()
            return
        if checked:
            if name not in self._metrics:
                if len(self._metrics) >= 5:
                    button = self._metric_buttons.get(name)
                    if button is not None:
                        button.blockSignals(True)
                        button.setChecked(False)
                        button.blockSignals(False)
                    return
                self._metrics.append(name)
        else:
            if name in self._metrics:
                self._metrics.remove(name)
        self._update_metric_counter()
        self._redraw_market()

    def _update_metric_counter(self) -> None:
        self.metric_counter.setText(f"Метрики {len(self._metrics)}/5")

    def _draw_candles(self, axes, x, closes) -> None:
        """Draw daily candles synthesised from close prices and volume."""
        if len(closes) < 2:
            return
        opens = [closes[0]] + list(closes[:-1])
        highs = [max(o, c) * 1.004 for o, c in zip(opens, closes)]
        lows = [min(o, c) * 0.996 for o, c in zip(opens, closes)]
        up = self._tokens.get("positive", "#58C99A")
        down = self._tokens.get("negative", "#E06C7B")
        colours = [up if c >= o else down for o, c in zip(opens, closes)]
        axes.vlines(x, lows, highs, color=colours, linewidth=0.9, zorder=3)
        bodies = [abs(c - o) for o, c in zip(opens, closes)]
        floor = max(highs) * 0.0006
        axes.bar(
            x,
            [max(body, floor) for body in bodies],
            bottom=[min(o, c) for o, c in zip(opens, closes)],
            width=0.62,
            color=colours,
            edgecolor=colours,
            linewidth=0.4,
            zorder=3,
        )

    def pan_by_pixels(self, delta: int) -> None:
        """Shift the visible window by a horizontal drag."""
        if not (self._expanded and self._market_data):
            return
        total = len(self._market_data[1])
        days = min(self._visible_days, total)
        step = max(1, round(abs(delta) * days / max(1, self.canvas.width())))
        limit = max(0, total - days)
        new_offset = self._window_offset + (step if delta > 0 else -step)
        self._window_offset = max(0, min(limit, new_offset))
        if self._window_offset >= limit and days < 365:
            self.moreDataRequested.emit(min(365, days + 14))
        self._apply_view()

    def pan_finished(self) -> None:
        """Rebase percent mode after the drag is over."""
        if self._expanded and self._percent and self._market_data:
            self._redraw_market()

    def zoom_by(self, direction: int) -> None:
        """Zoom the window in (direction > 0) or out around the right edge."""
        if not (self._expanded and self._market_data):
            return
        total = len(self._market_data[1])
        factor = 0.82 if direction > 0 else 1.22
        self._visible_days = max(5, min(min(365, total), int(self._visible_days * factor)))
        self._window_offset = min(self._window_offset, max(0, total - self._visible_days))
        self._apply_view()
        self.canvas.setFocus()

    def reset_view(self) -> None:
        """Return to the last 30 days with automatic vertical scaling."""
        self._visible_days = min(30, len(self._market_data[1])) if self._market_data else 30
        self._window_offset = 0
        if self._percent and self._market_data:
            self._redraw_market()
        else:
            self._apply_view()

    def _on_market_control_changed(self, *_args) -> None:
        self._range_days = int(self.range_combo.currentData())
        self._percent = self.percent_box.isChecked()
        self._show_volume = self.volume_box.isChecked()
        self._candles = self.candle_box.isChecked()
        self._window_offset = 0
        if not self._expanded:
            total = len(self._market_data[1]) if self._market_data else 0
            self._visible_days = min(self._range_days or total or 30, total or 30)
        self._redraw_market()

    @_recorded
    def plot_market(
        self,
        labels: Sequence[str],
        prices: Sequence[float],
        volumes: Sequence[float],
        accent: str | None = None,
    ) -> None:
        """Draw the market chart; panning and zooming reuse these artists."""
        if not prices:
            self.show_message(self._tr("Курс NovaCoin пока недоступен"))
            return
        self._market_data = (list(labels), list(prices), list(volumes))
        self._window_offset = 0
        if not self._expanded:
            total = len(self._market_data[1])
            self._visible_days = min(self._range_days or total, total)
        self._redraw_market(accent)

    @staticmethod
    def _clean_series(values: Sequence[float]) -> list[float]:
        """Forward-fill missing or non-finite samples (the feed has gaps)."""
        out: list[float] = []
        last: float | None = None
        for raw in values:
            try:
                value = float(raw)
            except (TypeError, ValueError):
                value = float("nan")
            if value == value and abs(value) != float("inf") and value >= 0.0:
                last = value
                out.append(value)
            else:
                out.append(last if last is not None else float("nan"))
        first = next((value for value in out if value == value), None)
        if first is None:
            return out
        return [first if value != value else value for value in out]

    def _redraw_market(self, accent: str | None = None) -> None:
        """Rebuild the artists for the full series; the view is set separately."""
        data = self._market_data
        if not data:
            return
        labels_all, prices_all, volumes_all = data
        accent = accent or self._tokens.get("accent", "#FF8A1F")
        prices = self._clean_series(prices_all)
        volumes = self._clean_series(volumes_all)
        total = len(prices)
        if total < 2:
            self.show_message(self._tr("Недостаточно данных для графика"))
            return
        if len(volumes) < total:
            volumes = list(volumes) + [0.0] * (total - len(volumes))
        self._labels = list(labels_all)
        self._prices = prices
        self._volumes = volumes
        self._visible_days = max(5, min(self._visible_days or 30, total))
        days = min(self._visible_days, total)
        end = total - 1 - max(0, self._window_offset)
        start = max(0, end - days + 1)
        base = prices[start] if prices[start] > 0 else next(
            (value for value in prices if value > 0), 0.0
        )
        self._percent_mode = bool(self._percent and base)
        if self._percent_mode:
            self._display = [(value / base - 1.0) * 100.0 for value in prices]
        else:
            self._display = list(prices)

        self.canvas.clear()
        self._paint_canvas()
        axes = self.canvas.axes
        x = list(range(total))

        if self._show_volume and any(volumes):
            volume_axes = axes.twinx()
            volume_axes.bar(
                x,
                [max(0.0, float(value)) for value in volumes],
                color=self._tokens.get("muted", "#A7B1C2"),
                width=0.68,
                alpha=0.10,
                linewidth=0,
            )
            volume_axes.patch.set_alpha(0.0)
            volume_axes.set_facecolor("none")
            volume_axes.set_yticks([])
            volume_axes.set_ylim(0, max(1e-9, max(volumes, default=0.0) * 2.4))
            volume_axes.set_zorder(0)
            axes.set_zorder(1)
            for side in ("top", "right", "left", "bottom"):
                volume_axes.spines[side].set_visible(False)

        if self._candles and self._expanded:
            self._draw_candles(axes, x, self._display)
        else:
            axes.plot(x, self._display, color=accent, linewidth=1.9, zorder=4)
            axes.fill_between(
                x,
                self._display,
                min(self._display) * 0.999,
                color=accent,
                alpha=0.08,
                zorder=2,
            )
            axes.scatter(
                [x[-1]],
                [self._display[-1]],
                color=accent,
                s=16,
                zorder=5,
                edgecolors=self._card_color(),
                linewidths=1.1,
            )

        if self._expanded:
            self._overlay_indicators(
                axes,
                x,
                prices,
                volumes,
                0,
                base,
                self._percent_mode,
                min(self._display),
                max(self._display),
            )

        axes.tick_params(axis="x", labelbottom=True, pad=3)
        self._style_axes(axes)
        from matplotlib.ticker import FuncFormatter, MaxNLocator

        label = "%" if self._percent_mode else "USD"
        axes.set_ylabel(label, color=self._muted_color(), fontsize=8, labelpad=6)
        if self._percent_mode:
            axes.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:+.1f}%"))
        else:
            axes.yaxis.set_major_formatter(
                FuncFormatter(lambda v, _p: f"{v:.5g}" if abs(v) < 1 else f"{v:,.2f}")
            )
        axes.yaxis.set_major_locator(MaxNLocator(4))
        axes.tick_params(axis="y", labelsize=8, colors=self._muted_color())
        self._apply_view()
        layout_key = (len(self._metrics), self.canvas.width(), self.canvas.height())
        if getattr(self, "_layout_key", None) != layout_key:
            self.canvas.figure.tight_layout(pad=0.45)
            self._layout_key = layout_key
        self.canvas.draw_idle()

    def _apply_view(self) -> None:
        """Apply the current window to the existing artists (cheap pan/zoom)."""
        display = getattr(self, "_display", None)
        if not display:
            return
        total = len(display)
        days = max(5, min(self._visible_days, total))
        end = total - 1 - max(0, self._window_offset)
        start = max(0, end - days + 1)
        axes = self.canvas.axes
        axes.set_xlim(start - 0.3, end + 0.3)
        window = display[start : end + 1]
        low, high = min(window), max(window)
        span = (high - low) or (abs(high) * 0.02) or 1.0
        axes.set_ylim(low - 0.012 * span, high + 0.012 * span)
        self._apply_x_ticks(start, end)

    def _apply_x_ticks(self, start: int, end: int) -> None:
        """Label the visible window with real dates."""
        count = end - start + 1
        ticks = 4 if self._expanded else 3
        positions = sorted(
            {start + round(index * (count - 1) / ticks) for index in range(ticks + 1)}
        )
        labels = getattr(self, "_labels", [])
        texts = [
            labels[index] if 0 <= index < len(labels) else "" for index in positions
        ]
        axes = self.canvas.axes
        axes.set_xticks(positions)
        axes.set_xticklabels(texts, fontsize=7, color=self._muted_color())

    _INDICATOR_STYLE = {
        "MA": ("#FFB066", "-"),
        "EMA": ("#FFD8A8", "--"),
        "BOLL": ("#FFC15E", "-"),
        "SAR": ("#FF7A45", "."),
        "MACD": ("#FFB066", "-"),
        "KDJ": ("#FFD43B", "-"),
        "RSI": ("#74C0FC", "-"),
        "StochRSI": ("#A5D8FF", "--"),
        "OBV": ("#63E6BE", "-"),
        "MFI": ("#96F2D7", "--"),
        "TRIX": ("#FFA94D", "-"),
        "EMV": ("#FFD43B", "--"),
        "WR": ("#B197FC", "-"),
        "ROC": ("#F783AC", "-"),
        "MTM": ("#FF8787", "--"),
        "DMI": ("#4DABF7", "-"),
        "CCI": ("#E599F7", "-"),
    }

    def _overlay_indicators(
        self, axes, x, full_prices, full_volumes, offset, base, percent_mode,
        low, high,
    ) -> None:
        """Overlay up to five indicators, each with its own visual style."""
        if not self._metrics:
            return
        span = (high - low) or (abs(high) * 0.01) or 1.0

        def to_percent(values):
            if not percent_mode or not base:
                return list(values)
            return [
                (v / base - 1.0) * 100.0 if v == v else float("nan") for v in values
            ]

        def band_values(values):
            finite = [v for v in values if v == v]
            if not finite:
                return None
            lo, hi = min(finite), max(finite)
            scale = (hi - lo) or 1.0
            origin = low + 0.04 * span
            return [
                (origin + (v - lo) / scale * 0.12 * span) if v == v else float("nan")
                for v in values
            ]

        for name in self._metrics:
            indicator = compute_indicator(name, full_prices, full_volumes)
            if indicator is None:
                continue
            colour, style = self._INDICATOR_STYLE.get(
                name, (self._tokens.get("muted", "#A7B1C2"), "-")
            )
            try:
                if name in ("MA", "EMA"):
                    for line in indicator.lines:
                        values = to_percent(list(line.values)[offset:])
                        axes.plot(x, values, color=colour, linewidth=1.2,
                                  alpha=0.9, linestyle=style, label=line.label,
                                  zorder=6)
                elif name == "BOLL":
                    lines = [to_percent(list(line.values)[offset:])
                             for line in indicator.lines]
                    for line, values in zip(indicator.lines, lines):
                        axes.plot(x, values, color=colour, linewidth=1.0,
                                  alpha=0.85, linestyle=style,
                                  label=line.label, zorder=6)
                    if len(lines) >= 3:
                        axes.fill_between(x, lines[0], lines[-1], color=colour,
                                          alpha=0.08, zorder=1)
                elif name == "SAR":
                    values = to_percent(list(indicator.lines[0].values)[offset:])
                    axes.scatter(x, values, s=7, color=colour, marker="o",
                                 zorder=7, label=indicator.lines[0].label)
                elif name in ("MACD", "KDJ", "StochRSI", "DMI"):
                    for line_index, line in enumerate(indicator.lines):
                        values = band_values(list(line.values)[offset:])
                        if values is None:
                            continue
                        axes.plot(x, values, color=colour, linewidth=1.1,
                                  alpha=0.9,
                                  linestyle=("-", "--", ":")[line_index % 3],
                                  label=line.label, zorder=6)
                    hist = getattr(indicator, "histogram", None)
                    if hist is not None:
                        values = band_values(list(hist)[offset:])
                        if values:
                            pos = self._tokens.get("positive", "#58C99A")
                            neg = self._tokens.get("negative", "#E06C7B")
                            base_line = low + 0.10 * span
                            axes.bar(
                                x,
                                [v - base_line if v == v else 0 for v in values],
                                bottom=base_line,
                                width=0.6,
                                color=[pos if v >= base_line else neg for v in values],
                                alpha=0.55,
                                zorder=5,
                            )
                elif name == "OBV":
                    values = band_values(list(indicator.lines[0].values)[offset:])
                    if values is None:
                        continue
                    axes.plot(x, values, color=colour, linewidth=1.2, label=name,
                              zorder=6)
                    axes.fill_between(x, values, min(values), color=colour,
                                      alpha=0.10, zorder=1)
                else:
                    values = band_values(list(indicator.lines[0].values)[offset:])
                    if values is None:
                        continue
                    axes.plot(x, values, color=colour, linewidth=1.3, alpha=0.9,
                              linestyle=style,
                              label=indicator.lines[0].label or name, zorder=6)
            except (IndexError, ValueError, TypeError):
                continue

    def plot_activity(
        self,
        labels: Sequence[str],
        received: Sequence[float],
        sent: Sequence[float],
    ) -> None:
        """Draw stacked bars for incoming and outgoing volume."""
        if not labels:
            self.show_message(self._tr("Нет операций за выбранный период"))
            return
        self.canvas.clear()
        axes = self.canvas.axes
        x = list(range(len(labels)))
        negative_sent = [-abs(value) for value in sent]
        axes.bar(
            x,
            received,
            color=self._tokens.get("positive", "#4ED19E"),
            width=0.62,
            label=self._tr("Получено"),
        )
        axes.bar(
            x,
            negative_sent,
            color=self._tokens.get("negative", "#FF6B7A"),
            width=0.62,
            label=self._tr("Отправлено"),
        )
        axes.axhline(0, color=self._grid_color(), linewidth=0.8)
        self._style_axes(axes)
        self._set_x_labels(axes, labels)
        axes.yaxis.set_major_formatter(
            lambda value, _pos: format_amount(value, trim=True)
        )
        legend = axes.legend(
            loc="upper left",
            frameon=False,
            fontsize=8,
            ncols=2,
            handlelength=1.0,
            columnspacing=1.0,
        )
        for text in legend.get_texts():
            text.set_color(self._muted_color())
        self.canvas.figure.tight_layout(pad=0.6)
        self.canvas.draw_idle()

    @_recorded
    def plot_distribution(
        self,
        items: Sequence[tuple[str, float]],
        colors: Sequence[str],
        center_title: str = "Всего",
        center_value: str = "",
    ) -> None:
        """Draw a donut chart for balance composition."""
        visible = [(self._tr(label), value) for label, value in items if value > 0]
        if not visible:
            self.show_message(self._tr("Нет средств для распределения"))
            return
        self.canvas.clear()
        axes = self.canvas.axes
        values = [value for _label, value in visible]
        wedges, _texts = axes.pie(
            values,
            colors=list(colors)[: len(values)],
            startangle=90,
            counterclock=False,
            wedgeprops={"width": 0.38, "edgecolor": self._card_color(), "linewidth": 2},
        )
        axes.text(
            0,
            0.1,
            self._tr(center_title),
            ha="center",
            va="center",
            color=self._muted_color(),
            fontsize=8,
        )
        axes.text(
            0,
            -0.1,
            center_value,
            ha="center",
            va="center",
            color=self._text_color(),
            fontsize=11,
            fontweight="bold",
        )
        legend = axes.legend(
            wedges,
            [f"{label}  {format_amount(value, trim=True)}" for label, value in visible],
            loc="center left",
            bbox_to_anchor=(1.0, 0.5),
            frameon=False,
            fontsize=7.5,
            handlelength=0.7,
            borderaxespad=0.0,
        )
        for text in legend.get_texts():
            text.set_color(self._muted_color())
        axes.set_aspect("equal")
        self.canvas.figure.subplots_adjust(left=0.0, right=0.68, top=0.96, bottom=0.04)
        self.canvas.draw_idle()

    @_recorded
    def plot_top_addresses(
        self,
        items: Sequence[tuple[str, float]],
        accent: str | None = None,
    ) -> None:
        """Draw a horizontal bar chart for the busiest addresses."""
        visible = [(self._tr(label), value) for label, value in items if value > 0]
        if not visible:
            self.show_message(self._tr("Недостаточно данных по адресам"))
            return
        accent = accent or self._tokens.get("accent", "#E6EAF0")
        self.canvas.clear()
        axes = self.canvas.axes
        labels = [label for label, _value in visible]
        values = [value for _label, value in visible]
        positions = list(range(len(values)))
        axes.barh(positions, values, color=accent, height=0.58, alpha=0.9)
        axes.set_yticks(positions)
        axes.set_yticklabels(labels, color=self._muted_color(), fontsize=8)
        axes.invert_yaxis()
        axes.xaxis.set_major_formatter(
            lambda value, _pos: format_amount(value, trim=True)
        )
        self._style_axes(axes, grid_axis="x")
        self.canvas.figure.tight_layout(pad=0.6)
        self.canvas.draw_idle()

    def _paint_canvas(self) -> None:
        """Paint the figure and axes with the solid card colour.

        Transparency composites to white on some Windows/OpenGL paths, which
        made the plot area look like a light theme. A solid figure background
        keeps the chart on the card surface and the lines crisp.
        """
        color = self._card_color()
        self.canvas.set_background(color)
        figure = self.canvas.figure
        figure.set_facecolor(color)
        figure.patch.set_alpha(1.0)
        self.canvas.axes.set_facecolor(color)
        self.canvas.axes.patch.set_alpha(1.0)
        self.canvas.setStyleSheet(f"background: {color};")
        palette = self.canvas.palette()
        palette.setColor(self.canvas.backgroundRole(), QColor(color))
        self.canvas.setPalette(palette)
        self.canvas.setAutoFillBackground(True)

    def _style_axes(self, axes, grid_axis: str = "y") -> None:
        """Apply theme colors, grid and spines to an axes."""
        muted = self._muted_color()
        grid = self._grid_color()
        axes.set_facecolor(self._card_color())
        axes.patch.set_alpha(1.0)
        axes.tick_params(colors=muted, labelsize=8, length=0)
        axes.grid(True, axis=grid_axis, color=grid, linewidth=0.6,
                  alpha=0.45, linestyle=":")
        axes.set_axisbelow(True)
        for side in ("top", "right", "left", "bottom"):
            axes.spines[side].set_visible(False)
        for label in axes.get_xticklabels() + axes.get_yticklabels():
            label.set_color(muted)

    def _set_x_labels(self, axes, labels: Sequence[str]) -> None:
        """Place a few readable labels under the x axis."""
        count = len(labels)
        if count == 0:
            return
        if count <= 4:
            positions = list(range(count))
        elif not getattr(self, "_expanded", False):
            positions = [0, count // 2, count - 1]
        elif count <= 45:
            positions = [0, count // 2, count - 1]
        else:
            step = max(1, (count - 1) // 5)
            positions = sorted({0, step, 2 * step, 3 * step, 4 * step, count - 1})
        axes.set_xticks(positions)
        axes.set_xticklabels(
            [labels[index] for index in positions],
            color=self._muted_color(),
            fontsize=8,
        )

    def _text_color(self) -> str:
        """Return the main text color."""
        return self._tokens.get("text", "#E7ECF5")

    def _muted_color(self) -> str:
        """Return the muted text color."""
        return self._tokens.get("muted", "#8B97AA")

    def _grid_color(self) -> str:
        """Return the grid color."""
        return self._tokens.get("chart_grid", self._tokens.get("border", "#243043"))

    def _card_color(self) -> str:
        """Return the card background color."""
        return self._tokens.get("surface", "#131C29")


class Sparkline(QWidget):
    """A compact painted trend line for metric cards."""

    def __init__(self, parent: QWidget | None = None, color: str = "#E6EAF0") -> None:
        """Initialize the Sparkline instance."""
        super().__init__(parent)
        self._values: list[float] = []
        self._flat = True
        self._color = QColor(color)
        self.setMinimumHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_values(self, values: Iterable[float], color: str | None = None) -> None:
        """Replace the series and repaint."""
        self._values = [float(value) for value in values]
        if color:
            self._color = QColor(color)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        """Draw a smooth line with a flat translucent fill."""
        if len(self._values) < 2:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1, 4, -1, -2)
        low = min(self._values)
        high = max(self._values)
        span = high - low or 1.0
        step = rect.width() / (len(self._values) - 1)
        points = [
            QPointF(
                rect.left() + index * step,
                rect.bottom() - (value - low) / span * rect.height(),
            )
            for index, value in enumerate(self._values)
        ]
        path = QPainterPath(points[0])
        for point in points[1:]:
            path.lineTo(point)
        fill = QPainterPath(path)
        fill.lineTo(points[-1].x(), rect.bottom())
        fill.lineTo(points[0].x(), rect.bottom())
        fill.closeSubpath()
        area = QColor(self._color)
        area.setAlpha(38)
        painter.fillPath(fill, area)
        painter.setPen(QPen(self._color, 1.8))
        painter.drawPath(path)
        painter.end()


def compact_date(timestamp: int) -> str:
    """Format a unix timestamp as a short day and month label."""
    return datetime.fromtimestamp(timestamp).strftime("%d.%m") if timestamp else "--"
