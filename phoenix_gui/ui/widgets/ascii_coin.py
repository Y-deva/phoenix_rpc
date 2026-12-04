"""Low-cost ASCII animation of the NovaCoin coin.

The widget paints pre-rendered text frames through QPainter and does no
computation per frame.  It repaints at roughly six frames per second, stops
when hidden, when animations are disabled or when the ASCII backdrop is
switched off in Settings.
"""

from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PyQt6.QtWidgets import QWidget

from phoenix_gui.core.ascii_art import build_frames

FRAME_INTERVAL_MS = 150
MAX_FONT_PX = 18
MIN_FONT_PX = 5


class AsciiCoin(QWidget):
    """Paint a slowly rotating block-character N coin behind the pages."""

    def __init__(
        self,
        settings,
        tokens: dict[str, str] | None = None,
        mono_family: str = "",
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
        self._frames = build_frames()
        self._index = 0
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self._advance)
        settings.changed.connect(self._on_setting_changed)
        self._apply_state()

    # -- public API -----------------------------------------------------
    def set_tokens(self, tokens: dict[str, str]) -> None:
        """Recolour the glyphs from the active theme tokens."""
        self._tokens = dict(tokens or {})
        self.update()

    def set_mono_family(self, family: str) -> None:
        """Update the monospace family after a theme/font change."""
        self._mono_family = str(family or "")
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
        color.setAlpha(70)
        return color

    def _layout_font(self, rows: int, columns: int) -> tuple[QFont, int, int]:
        """Return a monospace font plus glyph advance and line height."""
        family = self._mono_family or "Consolas"
        available_w = max(1, self.width())
        available_h = max(1, self.height())
        size = int(
            min(
                available_w / max(1, columns) / 0.72,
                available_h / max(1, rows) / 1.45,
            )
        )
        size = max(MIN_FONT_PX, min(MAX_FONT_PX, size))
        font = QFont(family)
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPixelSize(size)
        metrics = QFontMetrics(font)
        advance = max(1, metrics.horizontalAdvance("█"))
        while advance * columns > available_w and size > MIN_FONT_PX:
            size -= 1
            font.setPixelSize(size)
            metrics = QFontMetrics(font)
            advance = max(1, metrics.horizontalAdvance("█"))
        return font, advance, max(size + 2, metrics.height())

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        if not self._frames or not self.isVisible():
            return
        frame = self._frames[self._index]
        rows = len(frame)
        columns = len(frame[0]) if rows else 0
        if not rows or not columns:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        font, advance, line_height = self._layout_font(rows, columns)
        painter.setFont(font)
        painter.setPen(self._color())
        width = advance * columns
        height = line_height * rows
        left = (self.width() - width) / 2.0
        top = (self.height() - height) / 2.0
        metrics = QFontMetrics(font)
        baseline = top + metrics.ascent()
        for row, text in enumerate(frame):
            painter.drawText(
                QRectF(left, baseline + row * line_height - metrics.ascent(), width, line_height),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                text,
            )
        painter.end()
