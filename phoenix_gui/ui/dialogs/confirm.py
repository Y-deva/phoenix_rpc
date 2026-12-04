"""Modal confirmation for a send operation."""

from __future__ import annotations

from decimal import Decimal

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...core.formatting import format_nvc, shorten_address
from ...core.security import TransactionRisk, address_similarity
from ..widgets.card import Divider, KeyValueRow, Pill
from ..widgets.icons import icon


class ConfirmSendDialog(QDialog):
    """Show every consequence of a transfer before the user commits."""

    def __init__(
        self,
        address: str,
        amount: Decimal,
        fee: Decimal,
        change: Decimal,
        comment: str,
        input_count: int,
        expert: bool = False,
        risk: TransactionRisk | None = None,
        known_recipients: list[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the ConfirmSendDialog instance."""
        super().__init__(parent)
        self.setWindowTitle("Подтверждение отправки")
        self.setModal(True)
        self.setMinimumWidth(500)
        self._ack: QCheckBox | None = None
        self._build(
            address,
            amount,
            fee,
            change,
            comment,
            input_count,
            expert,
            risk,
            known_recipients or [],
        )
        QShortcut(
            QKeySequence("Ctrl+Return"), self, activated=self._accept_if_allowed
        )
        QShortcut(
            QKeySequence("Ctrl+Enter"), self, activated=self._accept_if_allowed
        )

    def _build(
        self,
        address: str,
        amount: Decimal,
        fee: Decimal,
        change: Decimal,
        comment: str,
        input_count: int,
        expert: bool,
        risk: TransactionRisk | None,
        known_recipients: list[str],
    ) -> None:
        """Create the dialog content."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        heading = QHBoxLayout()
        heading.setSpacing(10)
        badge = QLabel()
        badge.setPixmap(icon("send", "#E6EAF0", 22).pixmap(22, 22))
        badge.setFixedSize(40, 40)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setObjectName("IconBadge")
        title_box = QVBoxLayout()
        title_box.setSpacing(1)
        title = QLabel("Отправить транзакцию?")
        title.setObjectName("SectionTitle")
        subtitle = QLabel(
            "Проверьте адрес и сумму. Отменить подтвержденную транзакцию нельзя."
        )
        subtitle.setObjectName("Muted")
        subtitle.setWordWrap(True)
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        heading.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        heading.addLayout(title_box, 1)
        layout.addLayout(heading)

        amount_label = QLabel(f"{format_nvc(amount)}")
        self.amount_label = amount_label
        amount_label.setObjectName("HeroValue")
        amount_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(amount_label)

        address_card = QWidget()
        address_card.setObjectName("SoftCard")
        address_layout = QVBoxLayout(address_card)
        address_layout.setContentsMargins(14, 12, 14, 12)
        address_layout.setSpacing(3)
        address_caption = QLabel("Получатель")
        address_caption.setObjectName("CardCaption")
        address_value = QLabel(shorten_address(address, 18, 12))
        self.address_label = address_value
        address_value.setObjectName("MonoStrong")
        address_value.setToolTip(address)
        address_value.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        address_full = QLabel(address)
        address_full.setObjectName("HintText")
        address_full.setWordWrap(True)
        address_full.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        address_layout.addWidget(address_caption)
        address_layout.addWidget(address_value)
        address_layout.addWidget(address_full)
        layout.addWidget(address_card)

        rows = QWidget()
        rows_layout = QVBoxLayout(rows)
        rows_layout.setContentsMargins(2, 0, 2, 0)
        rows_layout.setSpacing(6)
        rows_layout.addWidget(KeyValueRow("Комиссия", f"{format_nvc(fee)}"))
        rows_layout.addWidget(KeyValueRow("Итого", f"{format_nvc(amount + fee)}"))
        if change > 0:
            rows_layout.addWidget(KeyValueRow("Сдача", f"{format_nvc(change)}"))
        rows_layout.addWidget(KeyValueRow("Входов", str(input_count)))
        if comment:
            rows_layout.addWidget(KeyValueRow("Комментарий", comment))
        layout.addWidget(rows)

        if expert:
            layout.addWidget(Divider())
            note = QLabel(
                "Экспертный режим: входы выбраны вручную. Подпись выполнит прокси, "
                "приватные ключи не покидают кошелек."
            )
            note.setObjectName("HintText")
            note.setWordWrap(True)
            layout.addWidget(note)

        similar = address_similarity(address, known_recipients)
        needs_ack = bool((risk is not None and risk.requires_ack) or similar)
        if needs_ack:
            warning = QWidget()
            warning.setObjectName("SoftCard")
            warning_layout = QVBoxLayout(warning)
            warning_layout.setContentsMargins(14, 12, 14, 12)
            warning_layout.setSpacing(6)
            if similar:
                warning_layout.addWidget(Pill("Похожий адрес", "danger"))
                similar_label = QLabel(
                    "Адрес отличается на пару символов от недавнего получателя "
                    f"{shorten_address(similar, 10, 8)}. Сверьте адрес целиком."
                )
                similar_label.setObjectName("HintText")
                similar_label.setWordWrap(True)
                warning_layout.addWidget(similar_label)
            elif risk is not None:
                warning_layout.addWidget(
                    Pill(
                        "Крупная транзакция" if risk.is_large else "Высокая комиссия",
                        "warning",
                    )
                )
                reasons = QLabel("\n".join(f"• {item}" for item in risk.reasons))
                reasons.setObjectName("HintText")
                reasons.setWordWrap(True)
                warning_layout.addWidget(reasons)
            self._ack = QCheckBox("Я проверил адрес и сумму, подтверждаю перевод")
            self._ack.setToolTip("Без этой отметки транзакцию отправить нельзя")
            self._ack.toggled.connect(self._update_confirm_state)
            warning_layout.addWidget(self._ack)
            layout.addWidget(warning)
        fee_pill_row = QHBoxLayout()
        fee_pill_row.addStretch(1)
        fee_ratio = (fee / amount * 100) if amount > 0 else Decimal("0")
        if fee_ratio >= 5 and risk is None:
            pill = Pill("Высокая комиссия", "warning")
            pill.setToolTip("Комиссия превышает 5 процентов суммы перевода.")
            fee_pill_row.addWidget(pill)
        fee_pill_row.addStretch(1)
        layout.addLayout(fee_pill_row)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        cancel = QPushButton("Отмена")
        cancel.setObjectName("GhostButton")
        cancel.setToolTip("Закрыть без отправки (Esc)")
        cancel.clicked.connect(self.reject)
        confirm = QPushButton("Подписать и отправить")
        self.confirm_button = confirm
        confirm.setObjectName("AccentButton")
        confirm.setToolTip("Создать, подписать и транслировать транзакцию (Ctrl+Enter)")
        confirm.clicked.connect(self._accept_if_allowed)
        buttons.addWidget(cancel)
        buttons.addStretch(1)
        buttons.addWidget(confirm)
        layout.addLayout(buttons)
        confirm.setDefault(True)
        self._update_confirm_state()

    def _update_confirm_state(self) -> None:
        """Block the primary button until a required acknowledgement is set."""
        allowed = self._ack is None or self._ack.isChecked()
        self.confirm_button.setEnabled(allowed)

    def _accept_if_allowed(self) -> None:
        """Accept only when the risk acknowledgement (if any) is checked."""
        if self._ack is not None and not self._ack.isChecked():
            return
        self.accept()
