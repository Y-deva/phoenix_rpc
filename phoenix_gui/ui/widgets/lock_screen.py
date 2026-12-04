"""Full-window privacy lock shown while the encrypted vault is locked."""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPaintEvent
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .fields import PasswordField
from .icons import icon


class LockOverlay(QWidget):
    """Opaque overlay that asks for the vault password before revealing the UI."""

    unlockRequested = pyqtSignal(str)
    quitRequested = pyqtSignal()

    def __init__(
        self,
        tokens: dict[str, str],
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the LockOverlay instance."""
        super().__init__(parent)
        self._tokens = dict(tokens)
        self.setObjectName("LockOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._build()

    def _build(self) -> None:
        """Create the centered unlock card."""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(40, 40, 40, 40)
        outer.addStretch(1)

        row = QHBoxLayout()
        row.addStretch(1)
        card = QFrame()
        card.setObjectName("SoftCard")
        card.setFixedWidth(420)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(28, 26, 28, 24)
        layout.setSpacing(12)

        badge = QLabel()
        self.badge = badge
        badge.setObjectName("IconBadge")
        badge.setFixedSize(46, 46)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setPixmap(icon("lock", self._tokens.get("accent", "#E6EAF0"), 22).pixmap(22, 22))
        layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignHCenter)

        title = QLabel("Кошелёк заблокирован")
        title.setObjectName("SectionTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        subtitle = QLabel(
            "Введите пароль локального хранилища. Балансы, адреса и история "
            "скрыты до разблокировки."
        )
        subtitle.setObjectName("Muted")
        subtitle.setWordWrap(True)
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(subtitle)

        self.password = PasswordField()
        self.password.setPlaceholderText("Пароль хранилища")
        self.password.setToolTip("Пароль, заданный в настройках приватности")
        self.password.returnPressed.connect(self._submit)
        layout.addWidget(self.password)

        self.error_label = QLabel()
        self.error_label.setObjectName("ErrorText")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        layout.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        quit_button = QPushButton("Выйти")
        quit_button.setObjectName("GhostButton")
        quit_button.setToolTip("Закрыть приложение")
        quit_button.clicked.connect(self.quitRequested.emit)
        self.unlock_button = QPushButton("Разблокировать")
        self.unlock_button.setObjectName("AccentButton")
        self.unlock_button.setDefault(True)
        self.unlock_button.setToolTip("Проверить пароль и открыть кошелёк")
        self.unlock_button.clicked.connect(self._submit)
        buttons.addWidget(quit_button)
        buttons.addStretch(1)
        buttons.addWidget(self.unlock_button)
        layout.addLayout(buttons)

        hint = QLabel(
            "Пароль не сохраняется и не передаётся по сети. После пяти ошибок "
            "ввод замедляется."
        )
        hint.setObjectName("HintText")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        row.addWidget(card)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

    def _submit(self) -> None:
        """Emit the entered password and clear the field immediately."""
        password = self.password.text()
        self.password.clear()
        if password:
            self.unlockRequested.emit(password)

    def set_error(self, message: str) -> None:
        """Show a failed-attempt message until the next attempt."""
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))

    def reset(self) -> None:
        """Clear transient state before the overlay is shown again."""
        self.password.clear()
        self.set_error("")
        self.password.setFocus(Qt.FocusReason.OtherFocusReason)

    def apply_theme(self, tokens: dict[str, str]) -> None:
        """Recolor the lock icon after a live theme change."""
        self._tokens = dict(tokens)
        self.badge.setPixmap(
            icon("lock", tokens.get("accent", "#E6EAF0"), 22).pixmap(22, 22)
        )
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        """Paint an opaque graphite shield instead of a translucent scrim."""
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self._tokens.get("bg", "#08090B")))
        accent = QColor(self._tokens.get("border", "#22262D"))
        painter.setPen(accent)
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.end()
        super().paintEvent(event)
