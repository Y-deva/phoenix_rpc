"""Privacy masking for financial data.

The manager replaces readable text with opaque rounded blocks instead of
blurring it: a blur is still legible on screenshots.  Chart widgets are not
covered - they receive :meth:`set_private_mode` and hide only the numeric
labels themselves, keeping the geometry visible.
"""

from __future__ import annotations

import re
from typing import Any

from PyQt6.QtCore import QEvent, QObject, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath
from PyQt6.QtWidgets import (
    QApplication,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from ...settings import Settings

_DIGITS = re.compile(r"\d")
_LONG_TOKEN = re.compile(r"^[A-Za-z0-9]{26,}$")
_SKIP_OBJECTS = {
    "PageTitle",
    "BrandLabel",
    "BrandName",
    "NavButton",
    "PrivacyMask",
    "LockOverlay",
    "Sidebar",
    "StatusBar",
}


class MaskBlock(QWidget):
    """Opaque rounded rectangle painted above a sensitive widget."""

    def __init__(
        self,
        parent: QWidget,
        tokens: dict[str, str] | None = None,
        radius: float = 4.0,
    ) -> None:
        """Create a mask that tracks its parent widget size."""
        super().__init__(parent)
        self.setObjectName("PrivacyMask")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._tokens = dict(tokens or {})
        self._radius = float(radius)
        self.setGeometry(parent.rect())
        parent.installEventFilter(self)

    def set_tokens(self, tokens: dict[str, str]) -> None:
        """Update the fill and border colors."""
        self._tokens = dict(tokens)
        self.update()

    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802 - Qt API
        """Keep the mask aligned when the covered widget resizes."""
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.setGeometry(self.parentWidget().rect())
        return False

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        """Paint a flat rounded rectangle covering the widget text."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QColor(self._tokens.get("border", "#22262D")))
        painter.setBrush(QColor(self._tokens.get("surface_alt", "#15181D")))
        rect = QRectF(self.rect().adjusted(0, 1, -1, -2))
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)
        painter.drawPath(path)
        painter.end()


class PrivacyManager(QObject):
    """Mask registered texts and charts while privacy mode is active.

    ``hidden`` is the user's persistent preference.  ``shielded`` is a short
    temporary state used when a screenshot is requested; it never changes the
    persisted setting and always expires back to the user's preference.
    """

    changed = pyqtSignal(bool)

    SCAN_INTERVAL_MS = 850
    SHIELD_MS = 2200

    def __init__(self, settings: Settings, parent: QObject | None = None) -> None:
        """Create the manager and restore the persisted privacy state."""
        super().__init__(parent)
        self._settings = settings
        self._hidden = bool(settings.get("privacy/hidden", False))
        self._shielded = False
        self._tokens: dict[str, str] = {}
        self._blocks: dict[int, tuple[QWidget, MaskBlock]] = {}
        self._providers: dict[int, QWidget] = {}
        self._root: QWidget | None = None
        self._exempt: list[QWidget] = []
        self._shield_timer = QTimer(self)
        self._shield_timer.setSingleShot(True)
        self._shield_timer.timeout.connect(self._clear_shield)
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(self.SCAN_INTERVAL_MS)
        self._scan_timer.timeout.connect(self.refresh_targets)

    @property
    def hidden(self) -> bool:
        """Return the persisted privacy preference."""
        return self._hidden

    @property
    def shielded(self) -> bool:
        """Return whether a transient screenshot shield is active."""
        return self._shielded

    @property
    def effective(self) -> bool:
        """Return whether sensitive data must be masked right now."""
        return self._hidden or self._shielded

    def set_hidden(self, hidden: bool) -> None:
        """Persist and apply a new privacy state."""
        hidden = bool(hidden)
        if hidden == self._hidden:
            return
        self._hidden = hidden
        self._settings.set("privacy/hidden", hidden)
        self._apply_all()
        self.changed.emit(self.effective)

    def toggle(self) -> None:
        """Flip the user's privacy preference."""
        self.set_hidden(not self._hidden)

    def shield(self, duration_ms: int | None = None) -> None:
        """Temporarily mask data, for example while a screenshot is taken."""
        self._shielded = True
        self._apply_all()
        self._shield_timer.start(int(duration_ms or self.SHIELD_MS))
        self.changed.emit(True)

    def _clear_shield(self) -> None:
        """Drop the temporary screenshot mask and restore user state."""
        if not self._shielded:
            return
        self._shielded = False
        self._apply_all()
        self.changed.emit(self._hidden)

    def set_tokens(self, tokens: dict[str, str]) -> None:
        """Give masks theme colors so they blend into the cards."""
        self._tokens = dict(tokens)
        self._prune_dead()
        for _widget, block in list(self._blocks.values()):
            try:
                block.set_tokens(self._tokens)
            except RuntimeError:
                pass

    def register(self, *widgets: QWidget, radius: float = 4.0) -> None:
        """Register widgets as sensitive and attach masks or providers."""
        for widget in widgets:
            if widget is None:
                continue
            if hasattr(widget, "set_private_mode"):
                self._providers[id(widget)] = widget
            else:
                self._add_block(widget, radius)
        self._apply_all()

    def register_provider(self, widget: QWidget) -> None:
        """Register a widget that knows how to mask itself."""
        self._providers[id(widget)] = widget
        self._apply_all()

    def exclude(self, *widgets: QWidget) -> None:
        """Keep public widgets (market price, network stats) always visible."""
        for widget in widgets:
            if widget is not None and widget not in self._exempt:
                self._exempt.append(widget)
        self.refresh_targets()
        self._apply_all()

    def install_root(self, root: QWidget) -> None:
        """Remember the window to scan for sensitive labels."""
        self._root = root
        self.refresh_targets()

    def refresh_targets(self) -> None:
        """Scan the window for numeric labels and self-masking widgets."""
        root = self._root
        if root is None:
            return
        self._prune_dead()
        found_blocks = set()
        for widget in root.findChildren(QWidget):
            try:
                if widget is self._root or self._skip(widget):
                    continue
                if hasattr(widget, "set_private_mode"):
                    self._providers[id(widget)] = widget
                    continue
                if not widget.isVisible():
                    continue
                text = self._sensitive_text(widget)
                if text:
                    self._add_block(widget, 4.0)
                    found_blocks.add(id(widget))
            except RuntimeError:
                continue
        for key, (widget, block) in list(self._blocks.items()):
            try:
                if widget is None or not widget.isVisible():
                    block.setVisible(False)
                elif self._sensitive_text(widget) or key in found_blocks:
                    block.setVisible(self.effective)
                    block.raise_()
            except RuntimeError:
                self._blocks.pop(key, None)
        self._start_scan_timer()

    def _start_scan_timer(self) -> None:
        if self.effective and self._root is not None:
            if not self._scan_timer.isActive():
                self._scan_timer.start()
        else:
            self._scan_timer.stop()

    def _skip(self, widget: QWidget) -> bool:
        if widget.objectName() in _SKIP_OBJECTS:
            return True
        for exempt in self._exempt:
            try:
                if widget is exempt or exempt.isAncestorOf(widget):
                    return True
            except RuntimeError:
                continue
        parent = widget.parentWidget()
        while parent is not None:
            if parent.objectName() in ("Sidebar", "StatusBar", "LockOverlay"):
                return True
            parent = parent.parentWidget()
        return False

    @staticmethod
    def _sensitive_text(widget: QWidget) -> bool:
        if isinstance(widget, QLabel):
            return bool(_DIGITS.search(widget.text())) or bool(
                _LONG_TOKEN.match(widget.text().strip())
            )
        if isinstance(widget, QLineEdit):
            if widget.echoMode() != QLineEdit.EchoMode.Normal:
                return False
            text = widget.text().strip()
            return bool(_DIGITS.search(text)) or bool(_LONG_TOKEN.match(text))
        if isinstance(widget, (QPlainTextEdit, QTextEdit)):
            text = widget.toPlainText().strip()
            return bool(_DIGITS.search(text))
        return False

    def _add_block(self, widget: QWidget, radius: float) -> None:
        key = id(widget)
        existing = self._blocks.get(key)
        if existing is not None:
            try:
                existing[1].objectName()
                return
            except RuntimeError:
                self._blocks.pop(key, None)
        block = MaskBlock(widget, self._tokens, radius)
        block.setVisible(self.effective)
        block.raise_()
        self._blocks[key] = (widget, block)

    def _prune_dead(self) -> None:
        """Forget masks whose widgets were destroyed by a page rebuild."""
        for key, (widget, block) in list(self._blocks.items()):
            dead = False
            for candidate in (widget, block):
                try:
                    candidate.objectName()
                except RuntimeError:
                    dead = True
                    break
            if dead:
                self._blocks.pop(key, None)
        for key, widget in list(self._providers.items()):
            try:
                widget.objectName()
            except RuntimeError:
                self._providers.pop(key, None)

    def _apply_all(self) -> None:
        """Apply the effective state to masks and self-masking widgets."""
        self._prune_dead()
        for key, (widget, block) in list(self._blocks.items()):
            try:
                if self._skip(widget):
                    block.setVisible(False)
                    continue
                block.setVisible(self.effective)
                if self.effective:
                    block.raise_()
            except RuntimeError:
                self._blocks.pop(key, None)
        for key, widget in list(self._providers.items()):
            try:
                widget.set_private_mode(self.effective)
            except RuntimeError:
                self._providers.pop(key, None)
        self._start_scan_timer()

    def unregister(self, *widgets: QWidget) -> None:
        """Remove widgets from privacy tracking."""
        for widget in widgets:
            key = id(widget)
            entry = self._blocks.pop(key, None)
            if entry is not None:
                entry[1].deleteLater()
            self._providers.pop(key, None)
