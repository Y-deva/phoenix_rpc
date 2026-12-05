"""Low-cost ASCII animation of the NovaCoin coin.

The widget paints pre-rendered text frames through QPainter and does no
computation per frame.  Layout (font, glyph advance, scale) is cached and only
invalidated on resize or theme change, so each tick is a handful of drawText
calls.  The timer stops when the widget is hidden, when animations are disabled
or when the coin is switched off in Settings.
"""

from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt6.QtWidgets import QWidget

from phoenix_gui.core.ascii_art import build_frames, load_coin_frames

FRAME_INTERVAL_MS = 90
MAX_FONT_PX = 20
MIN_FONT_PX = 5


class AsciiCoin(QWidget):
    """Paint a slowly rotating block-character N coin behind the pages."""

    def __init__(
        self,
        settings,
        tokens: dict[str, str] | None = None,
        mono_family: str = "",
        asset_path=None,
        alpha: int = 210,
        parent=None,
    ) -> None:
        """Create the backdrop; *settings* drives visibility and animation."""
        super().__init__(parent)
        self.setObjectName("AsciiCoin")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAutoFillBackground(False)
        self._settings = settings
        self._tokens = dict(tokens or {})
        self._mono_family = mono_family
        self._alpha = max(0, min(255, int(alpha)))
        self._frames = load_coin_frames(asset_path) or build_frames()
        self._index = 0
        self._layout_key: tuple | None = None
        self._layout: tuple | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self._advance)
        settings.changed.connect(self._on_setting_changed)
        self._apply_state()

    # -- public API -----------------------------------------------------
    def set_tokens(self, tokens: dict[str, str]) -> None:
        """Recolour the glyphs from the active theme tokens."""
        self._tokens = dict(tokens or {})
        self._layout_key = None
        self.update()

    def set_mono_family(self, family: str) -> None:
        """Update the monospace family after a theme/font change."""
        self._mono_family = str(family or "")
        self._layout_key = None
        self.update()

    @property
    def frame(self) -> tuple[str, ...]:
        """Return the currently painted frame."""
        return self._frames[self._index]

    @property
    def animated(self) -> bool:
        """Return whether the frame timer is running."""
        return self._timer.isActive()

    # -- settings -------------------------------------------------------
    def _on_setting_changed(self, key: str, _value) -> None:
        if key in (
            "appearance/ascii_coin",
            "appearance/animations",
            "appearance/batch",
        ):
            self._apply_state()

    def _enabled(self) -> bool:
        return bool(self._settings.get("appearance/ascii_coin", True))

    def _apply_state(self) -> None:
        enabled = self._enabled()
        self.setVisible(enabled)
        animated = enabled and bool(self._settings.get("appearance/animations", True))
        if animated and self.isVisible():
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    # -- painting -------------------------------------------------------
    def _advance(self) -> None:
        self._index = (self._index + 1) % len(self._frames)
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._layout_key = None
        super().resizeEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if self._enabled() and bool(self._settings.get("appearance/animations", True)):
            self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._timer.stop()
        super().hideEvent(event)

    def _color(self) -> QColor:
        color = QColor(self._tokens.get("muted", "#A7B1C2"))
        if not color.isValid():
            color = QColor("#A7B1C2")
        color.setAlpha(self._alpha)
        return color

    def _layout_for(self, width: int, height: int) -> tuple | None:
        """Return cached (font, baseline, line_height, scale, ox, oy, rows)."""
        frame = self._frames[self._index]
        rows = len(frame)
        columns = max((len(line) for line in frame), default=0)
        if not rows or not columns:
            return None
        key = (
            width,
            height,
            self._mono_family,
            self._alpha,
            self._tokens.get("muted"),
            rows,
            columns,
        )
        if key == self._layout_key:
            return self._layout
        family = self._mono_family or "Consolas"
        size = 18
        font = QFont(family)
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPixelSize(size)
        metrics = QFontMetrics(font)
        advance = max(1, metrics.horizontalAdvance("█"))
        line_height = max(size + 3, metrics.height())
        text_width = advance * columns
        text_height = line_height * rows
        scale = min(width / text_width, height / text_height) if text_width and text_height else 0.0
        if scale <= 0:
            return None
        origin_x = (width - text_width * scale) / 2.0
        origin_y = (height - text_height * scale) / 2.0
        self._layout_key = key
        self._layout = (
            font,
            metrics.ascent(),
            line_height,
            scale,
            origin_x,
            origin_y,
            self._color(),
        )
        return self._layout

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        if not self._frames or not self.isVisible():
            return
        layout = self._layout_for(self.width(), self.height())
        if layout is None:
            return
        font, baseline, line_height, scale, origin_x, origin_y, color = layout
        frame = self._frames[self._index]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.translate(origin_x, origin_y)
        painter.scale(scale, scale)
        painter.setFont(font)
        painter.setPen(color)
        for row, text in enumerate(frame):
            if not text.strip():
                continue
            painter.drawText(
                QRectF(0, row * line_height, self.width() / scale, line_height),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                text,
            )
        painter.end()
