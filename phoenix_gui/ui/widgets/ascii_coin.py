"""Low-cost ASCII animation of the NovaCoin coin.

The widget paints pre-rendered text frames through QPainter and does no
computation per frame.  Layout (font, glyph advance, scale) is cached and only
invalidated on resize or theme change, so each tick is a handful of drawText
calls.  The timer stops when the widget is hidden, when animations are disabled
or when the coin is switched off in Settings.
"""

from __future__ import annotations

from PyQt6.QtCore import QElapsedTimer, QEvent, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPixmap
from PyQt6.QtWidgets import QWidget

from phoenix_gui.core.ascii_art import build_frames, load_coin_frames

LOOP_MS = 26_000          # one full 3-axis revolution, independent of the tick rate
MAX_FPS = 60.0            # never repaint faster than this even on 144 Hz screens
MIN_FPS = 30.0            # keep motion smooth on 30 Hz panels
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
        self._pix: QPixmap | None = None
        self._pix_key: tuple | None = None
        self.setObjectName("AsciiCoin")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAutoFillBackground(False)
        self._settings = settings
        self._tokens = dict(tokens or {})
        self._mono_family = mono_family
        self._alpha = max(0, min(255, int(alpha)))
        self._frames = load_coin_frames(asset_path) or build_frames()
        # The asset keeps a square 3D canvas with empty margins; measure the
        # actual ink box once so the coin can be scaled up to fill the widget.
        self._content_columns = max(
            (max((len(line) for line in frame), default=0) for frame in self._frames),
            default=0,
        )
        first_row = len(self._frames[0]) if self._frames else 0
        last_row = 0
        for frame in self._frames:
            for index, line in enumerate(frame):
                if line.strip():
                    first_row = min(first_row, index)
                    last_row = max(last_row, index)
        self._content_first_row = first_row
        self._content_last_row = max(first_row, last_row)
        # Half-block assets resolve two vertical samples per character cell and
        # must be drawn with seamless line spacing.
        self._half_blocks = bool(self._frames) and any(
            ch in "\u2580\u2584\u2588\u2593\u2592\u2591" for ch in "".join(self._frames[0])
        )
        self._index = 0
        self._layout_key: tuple | None = None
        self._layout: tuple | None = None
        self._clock = QElapsedTimer()
        self._clock.start()
        self._screen_signal_connected = False
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._advance)
        self._apply_screen_rate(force=True)
        settings.changed.connect(self._on_setting_changed)
        self._apply_state()

    def _content_interval(self) -> int:
        """Interval that matches the animation's real frame rate."""
        frames = max(1, len(self._frames))
        return max(16, min(200, int(round(LOOP_MS / frames))))

    def _apply_screen_rate(self, force: bool = False) -> None:
        """Match the tick rate to the current monitor's refresh rate."""
        hz = 60.0
        screen = self.screen()
        if screen is not None:
            try:
                hz = float(screen.refreshRate())
            except (AttributeError, TypeError, ValueError):
                hz = 60.0
        if hz <= 0:
            hz = 60.0
        hz = max(MIN_FPS, min(MAX_FPS, hz))
        # Repaint only as often as there is a new frame to show; the monitor
        # refresh rate is the upper bound, not a CPU target.
        target = min(hz, 1000.0 / self._content_interval())
        interval = max(16, int(round(1000.0 / max(1.0, target))))
        self._timer.setTimerType(Qt.TimerType.CoarseTimer)
        if force or interval != self._timer.interval():
            self._timer.setInterval(interval)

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
    @staticmethod
    def _index_for_elapsed(elapsed_ms: int, frames: int) -> int:
        """Map wall-clock time to a frame (rotation speed independent of FPS)."""
        if frames <= 0:
            return 0
        position = (elapsed_ms % LOOP_MS) / LOOP_MS
        return int(position * frames) % frames

    def _advance(self) -> None:
        if not self._frames:
            return
        index = self._index_for_elapsed(self._clock.elapsed(), len(self._frames))
        if index != self._index:
            self._index = index
            self.update()

    def _on_screen_changed(self, _screen) -> None:
        """Re-tune the tick rate after the window moved to another monitor."""
        self._apply_screen_rate()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._layout_key = None
        super().resizeEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._apply_screen_rate()
        handle = self.window().windowHandle()
        if handle is not None and not self._screen_signal_connected:
            try:
                handle.screenChanged.connect(self._on_screen_changed)
                self._screen_signal_connected = True
            except (AttributeError, TypeError, RuntimeError):
                pass
        if self._enabled() and bool(self._settings.get("appearance/animations", True)):
            self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._timer.stop()
        super().hideEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Stop the animation while the window is minimised."""
        if event.type() == QEvent.Type.WindowStateChange:
            if self.window().isMinimized():
                self._timer.stop()
            elif self.isVisible() and self._enabled():
                self._timer.start()
        super().changeEvent(event)

    def _color(self) -> QColor:
        color = QColor(self._tokens.get("muted", "#A7B1C2"))
        if not color.isValid():
            color = QColor("#A7B1C2")
        color.setAlpha(self._alpha)
        return color

    def _layout_for(self, width: int, height: int) -> tuple | None:
        """Return cached (font, baseline, line_height, scale, ox, oy, rows)."""
        frame = self._frames[self._index]
        rows = self._content_last_row - self._content_first_row + 1
        columns = self._content_columns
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
        # Pick a pixel size that fits the widget at scale ~1 so glyphs stay
        # crisp instead of being rasterised large and then shrunk.
        by_width = int(width / max(1, columns * 0.62))
        by_height = int(height / max(1, rows * 1.18))
        size = max(MIN_FONT_PX, min(MAX_FONT_PX, by_width, by_height))
        font = QFont(family)
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPixelSize(size)
        metrics = QFontMetrics(font)
        advance = max(1, metrics.horizontalAdvance("█"))
        # Keep the cell close to the glyph advance ratio so a square 3D
        # render is not stretched into a vertical oval by tall line spacing.
        if self._half_blocks:
            line_height = metrics.height()
        else:
            line_height = max(size + 1, int(round(advance * 1.7)))
        text_width = advance * columns
        text_height = line_height * rows
        scale = min(width / text_width, height / text_height, 1.0) if text_width and text_height else 0.0
        if scale <= 0:
            return None
        origin_x = (width - text_width * scale) / 2.0
        # Anchor the coin to the bottom edge of its slot so the sidebar
        # can keep it glued to the version plate with a fixed small gap.
        origin_y = height - text_height * scale - 2.0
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
        cache_key = (
            self._index, self.width(), self.height(), color.name(),
            self._mono_family, self._half_blocks,
        )
        if cache_key == getattr(self, "_pix_key", None) and self._pix is not None:
            painter = QPainter(self)
            painter.drawPixmap(0, 0, self._pix)
            painter.end()
            return
        pixmap = QPixmap(self.width(), self.height())
        pixmap.fill(Qt.GlobalColor.transparent)
        frame = self._frames[self._index]
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.translate(origin_x, origin_y)
        painter.scale(scale, scale)
        painter.setFont(font)
        painter.setPen(color)
        for row, text in enumerate(
            frame[self._content_first_row : self._content_last_row + 1]
        ):
            if not text.strip():
                continue
            painter.drawText(
                QRectF(0, row * line_height, self.width() / scale, line_height),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                text,
            )
        painter.end()
        self._pix = pixmap
        self._pix_key = cache_key
        painter = QPainter(self)
        painter.drawPixmap(0, 0, pixmap)
        painter.end()
