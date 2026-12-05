"""UI tests for auto-hide, the wallet lock screen and risk confirmation."""

from __future__ import annotations

import time
from decimal import Decimal

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication

from phoenix_gui.core.security import assess_transaction
from phoenix_gui.ui.dialogs.confirm import ConfirmSendDialog

PASSWORD = "test-password-123"


def test_settings_page_exposes_privacy_controls(window):
    page = window._pages["settings"]
    assert page.auto_hide_box.isChecked() == window.settings.privacy_auto_hide
    assert page.screenshot_box.isChecked() == window.settings.screenshot_protection
    assert page.ascii_box.isChecked() == window.settings.ascii_coin
    assert page.lock_minutes_spin.value() == window.settings.auto_lock_minutes
    assert page.vault_status.text()


def test_setting_changes_reach_the_settings_store(window):
    page = window._pages["settings"]
    page.auto_hide_box.setChecked(False)
    assert window.settings.privacy_auto_hide is False
    page.auto_hide_box.setChecked(True)
    assert window.settings.privacy_auto_hide is True
    page.lock_minutes_spin.setValue(42)
    assert window.settings.auto_lock_minutes == 42
    page.lock_minutes_spin.setValue(15)


def test_window_deactivation_hides_sensitive_data(window):
    window.settings.privacy_auto_hide = True
    window.privacy.set_hidden(False)
    QApplication.sendEvent(window, QEvent(QEvent.Type.ApplicationDeactivate))
    assert window.privacy.hidden is True


def test_print_screen_key_hides_sensitive_data(window):
    window.privacy.set_hidden(False)
    event = QKeyEvent(
        QEvent.Type.KeyPress,
        Qt.Key.Key_Print,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(window, event)
    assert window.privacy.effective is True
    assert window.privacy.shielded is True


def test_screenshot_setting_toggles_from_settings_page(window):
    window.navigate("settings")
    page = window._pages["settings"]
    assert page.screenshot_box.isChecked() == window.settings.screenshot_protection
    page.screenshot_box.setChecked(not page.screenshot_box.isChecked())
    assert window.settings.screenshot_protection is False


def test_lock_overlay_roundtrip(window):
    window.settings.create_vault(PASSWORD)
    window.settings.lock_vault()
    window.lock_wallet()
    assert window.lock_overlay.isVisible()
    assert window.privacy.hidden is True

    window._unlock_wallet("wrong-password")
    assert window.lock_overlay.isVisible()
    assert window.lock_overlay.error_label.isVisible()

    window._unlock_wallet(PASSWORD)
    assert not window.lock_overlay.isVisible()
    assert window.settings.vault_unlocked is True


def test_auto_lock_after_idle(window):
    window.settings.create_vault(PASSWORD)
    assert window.settings.unlock_vault(PASSWORD)
    window.settings.auto_lock_minutes = 1
    window._last_activity = time.monotonic() - 120
    window._check_auto_lock()
    assert window.lock_overlay.isVisible()
    assert window.settings.vault_unlocked is False
    window._unlock_wallet(PASSWORD)
    window.settings.auto_lock_minutes = 15


def test_vault_password_change_from_settings(window):
    page = window._pages["settings"]
    window.settings.create_vault(PASSWORD)
    assert window.settings.vault_unlocked

    page.vault_current.setText(PASSWORD)
    page.vault_new.setText("second-password-456")
    page.vault_repeat.setText("second-password-456")
    page._save_vault_password()
    assert window.settings.vault_unlocked

    window.settings.lock_vault()
    assert window.settings.unlock_vault(PASSWORD) is False
    assert window.settings.unlock_vault("second-password-456") is True


def test_confirm_dialog_requires_ack_for_large_transfer(qtbot):
    risk = assess_transaction(Decimal("2500"), Decimal("0.001"), Decimal("5000"))
    assert risk.requires_ack
    dialog = ConfirmSendDialog(
        "2NRecipient",
        Decimal("2500"),
        Decimal("0.001"),
        Decimal("0"),
        "",
        1,
        risk=risk,
    )
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog._ack is not None
    assert dialog.confirm_button.isEnabled() is False
    dialog._ack.setChecked(True)
    assert dialog.confirm_button.isEnabled() is True


def test_confirm_dialog_warns_about_lookalike_address(qtbot):
    known = ["2Nabcdefghijklmnopqrstuvwxyz12345"]
    dialog = ConfirmSendDialog(
        "2Nabcdefghijklmnopqrstuvwxyz12346",
        Decimal("1"),
        Decimal("0.001"),
        Decimal("0"),
        "",
        1,
        known_recipients=known,
    )
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog._ack is not None
    assert dialog.confirm_button.isEnabled() is False


def test_integrity_check_reports_healthy_stores(window):
    page = window._pages["settings"]
    page._check_integrity()
    assert "история: OK" in page.integrity_status.text()
    assert "секреты:" in page.integrity_status.text()


def test_public_market_data_stays_visible_when_private(window):
    window.navigate("overview")
    page = window.current_page
    window.privacy.set_hidden(True)
    assert window.privacy.hidden is True
    assert page.market_chart._private is False
    assert page.network_card.isVisible() is True
    window.privacy.set_hidden(False)


def test_overview_chart_expands_in_place(window):
    window.navigate("overview")
    page = window.current_page
    from datetime import date, datetime, timezone

    from phoenix_gui.core.market import MarketPoint, MarketSeries

    points = tuple(
        MarketPoint(day=date(2026, 11, 1), price=0.02 + index * 0.0001, volume=3.0)
        for index in range(30)
    )
    page._market_series = MarketSeries(
        points=points,
        fetched_at=datetime.now(tz=timezone.utc),
        source="test",
        stale=False,
        error="",
    )
    assert page.market_chart.controls.isHidden() is True
    page._toggle_market_expanded()
    assert page.market_chart.controls.isHidden() is False
    assert page.market_chart._expanded is True
    assert page.metrics_row.isHidden() is True
    page._toggle_market_expanded()
    assert page.market_chart.controls.isHidden() is True
    assert page.metrics_row.isHidden() is False


def test_lock_wipes_sensitive_clipboard(window):
    clipboard = QApplication.clipboard()
    clipboard.setText("2N" + "a" * 40)
    window.settings.create_vault(PASSWORD)
    window.lock_wallet()
    assert clipboard.text() == ""
    window._unlock_wallet(PASSWORD)


def test_capture_protection_is_applied(window, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "phoenix_gui.ui.main_window.set_capture_exclusion",
        lambda handle: calls.append(handle) or True,
    )
    window.settings.screenshot_protection = True
    window._apply_capture_protection()
    assert calls
