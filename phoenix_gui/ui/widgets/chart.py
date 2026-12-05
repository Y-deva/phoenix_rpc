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
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal  # noqa: E402
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QAbstractScrollArea,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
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


def mask_numeric_artists(figure, tokens: dict[str, str]) -> None:
    """Replace numeric tick/legend/annotation texts with rounded blocks.

    The chart geometry stays visible; only values are covered, which is what
    privacy mode needs on a graph.
    """
    canvas = figure.canvas
    canvas.draw()
    renderer = canvas.get_renderer()
    artists = []
    for axes in figure.axes:
        for label in axes.get_xticklabels() + axes.get_yticklabels():
            if label.get_visible() and _has_digits(label.get_text()):
                artists.append(label)
        for text in axes.texts:
            if text.get_visible() and _has_digits(text.get_text()):
                artists.append(text)
        legend = axes.get_legend()
        if legend is not None:
            for text in legend.get_texts():
                if text.get_visible() and _has_digits(text.get_text()):
                    artists.append(text)
    covered = []
    for artist in artists:
        try:
            bbox = artist.get_window_extent(renderer)
        except Exception:  # noqa: BLE001 - matplotlib artist quirks
            continue
        if bbox.width <= 0 or bbox.height <= 0:
            continue
        covered.append((bbox.x0, bbox.y0, bbox.width, bbox.height))
        artist.set_visible(False)
    if not covered:
        return
    width = float(figure.bbox.width)
    height = float(figure.bbox.height)
    fill = tokens.get("surface_alt", "#15181D")
    border = tokens.get("border", "#22262D")
    for x0, y0, box_width, box_height in covered:
        patch = FancyBboxPatch(
            (x0 / width, y0 / height),
            box_width / width,
            box_height / height,
            boxstyle="round,pad=0.0008,rounding_size=0.0025",
            transform=figure.transFigure,
            facecolor=fill,
            edgecolor=border,
            linewidth=0.6,
            zorder=1000,
            clip_on=False,
        )
        figure.patches.append(patch)
    canvas.draw_idle()


def _has_digits(text: str) -> bool:
    """Return whether a text contains any digit."""
    return any(character.isdigit() for character in str(text))


def _recorded(method):
    """Remember the last plot call so privacy toggles can replay it."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        self._last = (method.__name__, args, kwargs)
        result = method(self, *args, **kwargs)
        if self._private:
            mask_numeric_artists(self.canvas.figure, self._tokens)
        return result

    return wrapper


class MplCanvas(FigureCanvasQTAgg):
    """A transparent matplotlib canvas that fits the card background."""

    def __init__(self, parent: QWidget | None = None) -> None:
        """Initialize the MplCanvas instance."""
        self.figure = Figure(figsize=(4.2, 2.6), dpi=100)
        self.figure.patch.set_alpha(0.0)
        super().__init__(self.figure)
        self.setParent(parent)
        self.setStyleSheet("background: transparent;")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(190)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.axes = self.figure.add_subplot(111)
        self.axes.patch.set_alpha(0.0)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Forward wheel input to the surrounding page so charts never trap it."""
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QAbstractScrollArea):
                QApplication.sendEvent(parent.viewport(), event)
                event.accept()
                return
            parent = parent.parentWidget()
        event.ignore()

    def set_private_mode(self, hidden: bool) -> None:
        """Forward privacy state to the owning ChartPanel."""
        parent = self.parentWidget()
        if isinstance(parent, ChartPanel):
            parent.set_private_mode(hidden)

    def clear(self) -> None:
        """Remove all axes content."""
        self.figure.clear()
        self.axes = self.figure.add_subplot(111)
        self.axes.patch.set_alpha(0.0)


class ChartPanel(QFrame):
    """Card with a title and a themed matplotlib chart."""

    expandRequested = pyqtSignal()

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
        self._private = False
        self._last: tuple[str, tuple, dict] | None = None
        self._expandable = False
        self._advanced = False
        self._expanded = False
        self._market_data: tuple[list[str], list[float], list[float]] | None = None
        self._range_days = 90
        self._percent = False
        self._show_volume = True
        self._metrics: list[str] = []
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
        controls_layout.setContentsMargins(0, 2, 0, 4)
        controls_layout.setSpacing(6)
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(8)
        self.range_combo = QComboBox(self.controls)
        for days, text in ((30, "30 дней"), (90, "90 дней"), (180, "180 дней"), (365, "365 дней"), (0, "Все данные")):
            self.range_combo.addItem(text, days)
        self.range_combo.setCurrentIndex(1)
        self.range_combo.setFixedWidth(128)
        self.percent_box = QCheckBox("Проценты", self.controls)
        self.volume_box = QCheckBox("Объём", self.controls)
        self.volume_box.setChecked(True)
        self.metric_counter = QLabel("Метрики 0/5", self.controls)
        self.metric_counter.setObjectName("HintText")
        toolbar.addWidget(self.range_combo)
        toolbar.addWidget(self.percent_box)
        toolbar.addWidget(self.volume_box)
        toolbar.addStretch(1)
        toolbar.addWidget(self.metric_counter)
        controls_layout.addLayout(toolbar)
        metrics_row = QHBoxLayout()
        metrics_row.setContentsMargins(0, 0, 0, 0)
        metrics_row.setSpacing(4)
        for name, label in INDICATOR_LABELS.items():
            button = QPushButton(label, self.controls)
            button.setObjectName("SegmentButton")
            button.setCheckable(True)
            button.setFixedHeight(24)
            button.setToolTip(f"Наложить индикатор {label} на график (максимум 5)")
            button.toggled.connect(lambda checked, key=name: self._on_metric_toggled(key, checked))
            self._metric_buttons[name] = button
            metrics_row.addWidget(button)
        metrics_row.addStretch(1)
        controls_layout.addLayout(metrics_row)
        self.controls.setVisible(False)
        layout.addWidget(self.controls)
        self.canvas = MplCanvas(self)
        layout.addWidget(self.canvas, 1)
        self.range_combo.currentIndexChanged.connect(self._on_market_control_changed)
        self.percent_box.toggled.connect(self._on_market_control_changed)
        self.volume_box.toggled.connect(self._on_market_control_changed)

    def _tr(self, text: str) -> str:
        """Translate chart text through the active catalog."""
        if self._translations is None:
            return text
        return self._translations.tr(text)

    def set_tokens(self, tokens: dict[str, str]) -> None:
        """Store the current theme colors used by the next draw."""
        self._tokens = dict(tokens)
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

    def set_private_mode(self, hidden: bool) -> None:
        """Hide only numeric labels on the chart while privacy mode is on."""
        hidden = bool(hidden)
        if hidden == self._private:
            return
        self._private = hidden
        if self._last is not None:
            name, args, kwargs = self._last
            self._last = None
            getattr(self, name)(*args, **kwargs)
        elif hidden:
            mask_numeric_artists(self.canvas.figure, self._tokens)

    def set_subtitle(self, text: str) -> None:
        """Update the caption below the title."""
        self._subtitle = text
        self.subtitle_label.setText(text)
        self.subtitle_label.setVisible(bool(text))

    def show_message(self, text: str) -> None:
        """Show a centered message instead of a chart."""
        self._last = None
        self.canvas.clear()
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

    def set_expanded(self, expanded: bool) -> None:
        """Switch between the compact card and the large in-page chart."""
        self._expanded = bool(expanded)
        self.controls.setVisible(self._expanded and self._advanced)
        if self._expanded:
            self.expand_button.setIcon(icon("minimize", self._muted_color(), 15))
            self.expand_button.setToolTip("Свернуть график")
        else:
            self.expand_button.setIcon(icon("maximize", self._muted_color(), 15))
            self.expand_button.setToolTip("Развернуть график")
        if self._market_data is not None:
            self._redraw_market()

    def _on_metric_toggled(self, name: str, checked: bool) -> None:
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

    def _on_market_control_changed(self, *_args) -> None:
        self._range_days = int(self.range_combo.currentData())
        self._percent = self.percent_box.isChecked()
        self._show_volume = self.volume_box.isChecked()
        self._redraw_market()

    @_recorded
    def plot_market(
        self,
        labels: Sequence[str],
        prices: Sequence[float],
        volumes: Sequence[float],
        accent: str | None = None,
    ) -> None:
        """Draw the market chart, optionally with overlayed indicators."""
        if not prices:
            self.show_message(self._tr("Курс NovaCoin пока недоступен"))
            return
        self._market_data = (list(labels), list(prices), list(volumes))
        self._redraw_market(accent)

    def _redraw_market(self, accent: str | None = None) -> None:
        data = self._market_data
        if not data:
            return
        labels, prices, volumes = data
        accent = accent or self._tokens.get("accent", "#E6EAF0")
        count = len(prices)
        if self._range_days:
            count = min(count, self._range_days)
        labels = labels[-count:]
        prices = prices[-count:]
        volumes = volumes[-count:]
        if len(prices) < 2:
            self.show_message(self._tr("Недостаточно данных для графика"))
            return
        base = next((value for value in prices if value), 0.0)
        if self._percent and base:
            prices = [(value / base - 1.0) * 100.0 for value in prices]
            unit = "%"
        else:
            unit = "USD"
        self.canvas.clear()
        axes = self.canvas.axes
        x = list(range(len(prices)))
        if self._show_volume:
            volume_axes = axes.twinx()
            volume_axes.bar(
                x,
                [max(0.0, float(value)) for value in volumes],
                color=self._tokens.get("muted", "#A7B1C2"),
                width=0.68,
                alpha=0.14,
                linewidth=0,
            )
            volume_axes.set_yticks([])
            volume_axes.set_ylim(0, max(1e-9, max(volumes, default=0.0) * 3.4))
            for side in ("top", "right", "left", "bottom"):
                volume_axes.spines[side].set_visible(False)
        axes.plot(x, prices, color=accent, linewidth=1.9, zorder=4)
        axes.fill_between(x, prices, color=accent, alpha=0.06, zorder=2)
        axes.scatter([x[-1]], [prices[-1]], color=accent, s=16, zorder=5)
        if self._expanded:
            self._overlay_indicators(axes, x, prices, volumes, unit)
        axes.set_xlim(0, max(1, len(prices) - 1))
        self._style_axes(axes)
        self._set_x_labels(axes, labels)
        if self._percent:
            axes.yaxis.set_major_formatter(lambda value, _pos: f"{value:+.1f}%")
            axes.set_ylabel("%", color=self._muted_color(), fontsize=8, labelpad=6)
        else:
            axes.yaxis.set_major_formatter(
                lambda value, _pos: (
                    f"{value:,.6f}" if abs(value) < 1 else f"{value:,.2f}"
                )
            )
            axes.set_ylabel("USD", color=self._muted_color(), fontsize=8, labelpad=6)
        axes.tick_params(axis="y", labelsize=7)
        handles, labels_legend = axes.get_legend_handles_labels()
        if handles and self._expanded:
            legend = axes.legend(
                handles,
                labels_legend,
                loc="upper left",
                frameon=False,
                fontsize=7,
                ncols=min(3, len(handles)),
                handlelength=1.2,
                columnspacing=0.9,
            )
            for text in legend.get_texts():
                text.set_color(self._muted_color())
        self.canvas.figure.tight_layout(pad=0.6)
        self.canvas.draw_idle()
        if self._private:
            mask_numeric_artists(self.canvas.figure, self._tokens)

    def _overlay_indicators(self, axes, x, prices, volumes, unit: str) -> None:
        if not self._metrics:
            return
        low = min(prices)
        high = max(prices)
        span = (high - low) or (abs(high) * 0.01) or 1.0
        shades = [
            self._tokens.get("accent", "#E6EAF0"),
            self._tokens.get("muted", "#A7B1C2"),
            self._tokens.get("info", "#7FA9D8"),
            self._tokens.get("positive", "#58C99A"),
            self._tokens.get("warning", "#D6B36A"),
        ]
        for index, name in enumerate(self._metrics):
            indicator = compute_indicator(name, prices, volumes if unit == "USD" else None)
            if indicator is None:
                continue
            color = shades[index % len(shades)]
            if name in ("MA", "EMA", "BOLL", "SAR"):
                for line in indicator.lines:
                    values = list(line.values)
                    if unit == "USD":
                        pass
                    if not any(value == value for value in values):
                        continue
                    axes.plot(
                        x,
                        values,
                        color=color,
                        linewidth=0.95,
                        alpha=0.9,
                        linestyle="--" if line.dashed else "-",
                        label=line.label,
                        zorder=6,
                    )
                if indicator.bands:
                    lower = indicator.bands.get("lower")
                    upper = indicator.bands.get("upper")
                    if lower is not None and upper is not None:
                        axes.fill_between(
                            x,
                            list(lower.values),
                            list(upper.values),
                            color=color,
                            alpha=0.07,
                            zorder=1,
                        )
            else:
                line = indicator.lines[0]
                values = [
                    (value if value == value else float("nan")) for value in line.values
                ]
                finite = [value for value in values if value == value]
                if not finite:
                    continue
                lo = min(finite)
                hi = max(finite)
                scale = ((hi - lo) or 1.0)
                mapped = [
                    (low + (value - lo) / scale * span) if value == value else float("nan")
                    for value in values
                ]
                axes.plot(
                    x,
                    mapped,
                    color=color,
                    linewidth=0.9,
                    alpha=0.72,
                    label=line.label,
                    zorder=6,
                )
                if indicator.histogram is not None and len(indicator.histogram):
                    hist = [
                        (value if value == value else 0.0)
                        for value in indicator.histogram
                    ]
                    h_lo = min(hist)
                    h_hi = max(hist)
                    h_scale = ((h_hi - h_lo) or 1.0)
                    mapped_hist = [
                        low + (value - h_lo) / h_scale * span * 0.6 for value in hist
                    ]
                    axes.bar(
                        x,
                        mapped_hist,
                        width=0.7,
                        color=color,
                        alpha=0.12,
                        linewidth=0,
                        zorder=1,
                    )

    @_recorded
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

    def _style_axes(self, axes, grid_axis: str = "y") -> None:
        """Apply theme colors, grid and spines to an axes."""
        muted = self._muted_color()
        grid = self._grid_color()
        axes.tick_params(colors=muted, labelsize=8, length=0)
        axes.grid(True, axis=grid_axis, color=grid, linewidth=0.7, alpha=0.6)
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
        else:
            positions = [0, count // 2, count - 1]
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
        return self._tokens.get("border", "#243043")

    def _card_color(self) -> str:
        """Return the card background color."""
        return self._tokens.get("surface", "#131C29")


class Sparkline(QWidget):
    """A compact painted trend line for metric cards."""

    def __init__(self, parent: QWidget | None = None, color: str = "#E6EAF0") -> None:
        """Initialize the Sparkline instance."""
        super().__init__(parent)
        self._values: list[float] = []
        self._color = QColor(color)
        self.setMinimumHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_private_mode(self, hidden: bool) -> None:
        """A sparkline has no numeric labels; keep its geometry visible."""
        self._private = bool(hidden)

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
