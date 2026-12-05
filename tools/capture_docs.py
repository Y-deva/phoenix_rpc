"""Capture documentation screenshots for the privacy overhaul.

The script uses the deterministic demo backend and never touches the real
wallet settings: everything lives in a temporary directory.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    os.environ.setdefault(
        "QT_QPA_FONTDIR",
        str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"),
    )
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtCore import QPoint, Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from phoenix_gui.core.config import load_project_config  # noqa: E402
from phoenix_gui.core.market import MarketClient, MarketPoint, MarketSeries  # noqa: E402
from phoenix_gui.core.security import assess_transaction  # noqa: E402
from phoenix_gui.demo import DemoService  # noqa: E402
from phoenix_gui.settings import Settings  # noqa: E402
from phoenix_gui.ui.main_window import MainWindow  # noqa: E402
from phoenix_gui.ui.widgets.theme import ThemeManager  # noqa: E402

BALANCE_TREND = (
    "11.2",
    "11.2",
    "12.4",
    "12.4",
    "13.1",
    "13.1",
    "14.8",
    "15.2",
    "15.9",
    "16.4",
    "17.1",
    "18.3",
    "19.1",
    "19.77",
)


def _wait(milliseconds: int) -> None:
    QTest.qWait(milliseconds)


def _save(widget, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    widget.grab().save(str(path))
    print(f"saved {path}")


def _seed_history(window: MainWindow) -> None:
    """Write a realistic two-week balance trend into the local history."""
    store = window.history
    if store is None:
        return
    today = date.today()
    start = today - timedelta(days=len(BALANCE_TREND) - 1)
    for offset, total in enumerate(BALANCE_TREND):
        day = start + timedelta(days=offset)
        available = Decimal(total) - Decimal("1.5")
        store.record(day, total, available, "1.5", "0")


def _seed_market(window: MainWindow, days: int = 30) -> None:
    """Write a clearly labelled demo curve for reproducible screenshots."""
    client: MarketClient = window.market
    if client is None:
        return
    now = datetime.now(timezone.utc)
    points = [
        MarketPoint(
            day=now.date() - timedelta(days=days - 1 - index),
            price=0.0138 + index * 0.00004 + (index % 5) * 0.00003,
            volume=3.5 + (index % 6) * 1.1,
            market_cap=35000.0,
        )
        for index in range(days)
    ]
    series = MarketSeries(points=points, fetched_at=now, source="Демо-данные")
    client.cache.save(series)
    client.refresh = lambda _days=30: series  # keep the docs shot deterministic
    print("market: demo curve")


def _capture_settings_security(window: MainWindow, out: Path) -> None:
    window.navigate("settings")
    page = window._pages["settings"]
    _wait(400)
    _save(window, out / "settings-appearance.png")

    target = page.auto_hide_box
    position = target.mapTo(page.content, QPoint(0, 0))
    page.scroll.verticalScrollBar().setValue(max(0, position.y() - 220))
    _wait(350)
    _save(window, out / "settings-security.png")


def _capture_lock_screen(window: MainWindow, out: Path) -> None:
    window.settings.create_vault("demo-password-123")
    window.settings.lock_vault()
    window.lock_wallet()
    _wait(350)
    _save(window, out / "lock-screen.png")
    window._unlock_wallet("demo-password-123")
    _wait(300)


def _capture_confirm_dialog(window: MainWindow, out: Path) -> None:
    from PyQt6.QtWidgets import QDialog

    from phoenix_gui.ui.dialogs.confirm import ConfirmSendDialog

    risk = assess_transaction(Decimal("2500"), Decimal("0.001"), Decimal("5000"))
    dialog = ConfirmSendDialog(
        "8f3Kq9zR2mN7pQ4sT6vW1xY5aB8cD3eF2g",
        Decimal("2500"),
        Decimal("0.001"),
        Decimal("0.5"),
        "Оплата за лицензию DeSci",
        3,
        risk=risk,
        parent=window,
    )
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    dialog.show()
    _wait(300)
    _save(dialog, out / "confirm-large-transaction.png")
    dialog.done(int(QDialog.DialogCode.Rejected))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="docs/screenshots")
    parser.add_argument("--width", type=int, default=1360)
    parser.add_argument("--height", type=int, default=880)
    args = parser.parse_args()
    output = Path(args.output)

    app = QApplication(sys.argv[:1])
    profile = Path(tempfile.mkdtemp(prefix="phoenix-docs-"))
    settings = Settings(profile / "settings.ini")
    settings.set("appearance/animations", False)
    settings.set("behavior/refresh_seconds", 3600)
    project = load_project_config(Path.cwd())
    demo = DemoService()
    themes = ThemeManager(settings, app)
    themes.apply("phoenix")
    window = MainWindow(project, settings, demo, themes, demo=True)
    window.resize(args.width, args.height)
    window.show()
    _wait(600)

    window.navigate("overview")
    _seed_history(window)
    _seed_market(window)
    overview = window._pages["overview"]
    overview.refresh()
    _wait(900)
    overview._render_history()
    overview._show_cached_market()
    _wait(200)
    _save(window, output / "overview-dashboard.png")

    overview._toggle_market_expanded()
    _wait(650)
    _save(window, output / "chart-expanded.png")
    overview._toggle_market_expanded()
    _wait(350)

    window.privacy.set_hidden(True)
    _wait(250)
    _save(window, output / "overview-privacy.png")
    window.privacy.set_hidden(False)

    _capture_settings_security(window, output)
    _capture_lock_screen(window, output)
    _capture_confirm_dialog(window, output)

    window.close()
    app.processEvents()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
