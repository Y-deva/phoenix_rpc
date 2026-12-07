"""Main window: navigation shell, daemon lifecycle and sync indicators."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QEvent, QRect, QSize, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QCloseEvent, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core.config import ProjectConfig
from ..core.daemon import STATE_RUNNING, DaemonProcess
from ..core.errors import humanize_error
from ..core.formatting import format_int, format_percent
from ..core.history import BalanceHistoryStore
from ..core.market import MarketClient
from ..core.security import (
    SecretVault,
    clear_capture_exclusion,
    clear_topmost,
    set_capture_exclusion,
)
from ..core.sounds import SoundPlayer
from ..core.sync import SyncStatus, build_sync_status, load_parser_progress
from ..i18n import SOURCE_LANGUAGE, TranslationManager
from ..rpc.client import RPCClient
from ..rpc.service import WalletService
from ..settings import Settings
from .dialogs.shortcuts import ShortcutsDialog
from .dialogs.tx_details import TxDetailsDialog
from .pages.analytics import AnalyticsPage
from .pages.base import PageContext
from .pages.coins import CoinsPage
from .pages.console import ConsolePage
from .pages.overview import OverviewPage
from .pages.receive import ReceivePage
from .pages.send import SendPage
from .pages.settings import SettingsPage
from .pages.storage import StoragePage
from .pages.transactions import TransactionsPage
from .widgets.card import Pill
from .widgets.animations import Motion
from .widgets.ascii_coin import AsciiCoin
from .widgets.icons import app_icon, brand_mark, icon, nav_icon
from .widgets.lock_screen import LockOverlay
from .widgets.progress import Spinner
from .widgets.theme import ThemeManager
from .widgets.toast import ToastManager

PAGE_CLASSES = (
    OverviewPage,
    SendPage,
    ReceivePage,
    TransactionsPage,
    CoinsPage,
    StoragePage,
    AnalyticsPage,
    ConsolePage,
    SettingsPage,
)

NAV_META: tuple[tuple[str, str, str], ...] = (
    ("overview", "Обзор", "home"),
    ("send", "Отправить", "send"),
    ("receive", "Получить", "receive"),
    ("transactions", "История", "transactions"),
    ("coins", "Монеты", "coins"),
    ("storage", "Хранилище", "file"),
    ("analytics", "Аналитика", "chart"),
    ("console", "Консоль", "terminal"),
    ("settings", "Настройки", "settings"),
)


class _LazyPages(dict):
    """Dict-like page registry that instantiates a page on first access."""

    def __init__(self, factory) -> None:
        """Store the factory used to create pages on demand."""
        super().__init__()
        self._factory = factory

    def __missing__(self, key):
        page = self._factory(key)
        self[key] = page
        return page

    def get(self, key, default=None):
        """Return an existing page without forcing lazy creation."""
        return super().get(key, default)


class MainWindow(QMainWindow):
    """Coordinate pages, the background daemon and the local RPC proxy."""

    closing = pyqtSignal()

    def __init__(
        self,
        project: ProjectConfig,
        settings: Settings,
        service: WalletService,
        themes: ThemeManager,
        demo: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        """Initialize the MainWindow instance."""
        super().__init__(parent)
        self.project = project
        self.settings = settings
        self.service = service
        self.themes = themes
        self.demo = demo
        self.translations = TranslationManager(settings, self)
        profile_dir = settings.path.parent
        try:
            self.history = BalanceHistoryStore(profile_dir / "balance_history.db")
        except Exception:  # corrupted or locked history must not block the wallet
            self.history = None
        self.market = MarketClient(profile_dir / "market_cache.json")
        self.vault = settings.vault or SecretVault(profile_dir / "secrets.vault")
        if settings.vault is None:
            settings.attach_vault(self.vault)
        self._last_activity = time.monotonic()
        self.context = PageContext(
            service=service,
            settings=settings,
            themes=themes,
            config=project,
            translations=self.translations,
            history=self.history,
            market=self.market,
            vault=self.vault,
        )
        self._online = False
        self._checking = False
        self._busy_count = 0
        self._really_quit = False
        self._daemon: DaemonProcess | None = None
        self._sync: SyncStatus | None = None
        self._pages: dict[str, Any] = {}
        self._sounds = SoundPlayer(settings, self)
        self._motion: Motion | None = None
        self._intro_played = False
        self._nav_buttons: dict[str, QPushButton] = {}
        self._setup_window()
        self._motion = Motion(settings, self)
        self._build_shell()
        self._build_pages()
        self._build_lock_overlay()
        self._build_daemon()
        self._bind_shortcuts()
        if self.translations.language != SOURCE_LANGUAGE:
            self.translations.translate_tree(self)
        self._start_timers()
        self.themes.changed.connect(self._on_theme_changed)
        self.translations.languageChanged.connect(self._on_language_changed)
        self._on_theme_changed(self.themes.theme)
        self._start_translation_timer()
        self._restore_geometry()
        QTimer.singleShot(250, self._check_connection)
        QTimer.singleShot(400, self._maybe_start_daemon)
        QTimer.singleShot(0, self._lock_on_start)
        application = QApplication.instance()
        if application is not None:
            application.installEventFilter(self)

    # ------------------------------------------------------------------
    # Language
    # ------------------------------------------------------------------
    def _start_translation_timer(self) -> None:
        """Language changes are applied explicitly; no periodic rescans."""
        self._translation_timer = QTimer(self)
        self._translation_timer.setInterval(800)
        self._translation_timer.timeout.connect(self._retranslate_visible)

    def _retranslate_visible(self) -> None:
        """Translate the visible page after asynchronous data updates."""
        if self.translations.language == SOURCE_LANGUAGE:
            return
        self.translations.translate_tree(self)

    def _on_language_changed(self, code: str) -> None:
        """Apply a new language to the whole window and its dynamic parts."""
        self.translations.translate_tree(self)
        self._apply_window_title()
        page = self.stack.currentWidget()
        if page is not None and getattr(page, "page_id", "") != "settings":
            page.refresh()
        if code == SOURCE_LANGUAGE:
            self._translation_timer.stop()
        else:
            self._translation_timer.start()
        language = self.translations.active_language
        self.toast.info(
            f"{self.translations.tr('Язык интерфейса')}: {language.native_name}",
            title=self.translations.tr("Язык"),
        )

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _apply_window_title(self) -> None:
        """Keep the native title bar in sync with the active language."""
        network = self.translations.tr(self._network_caption())
        self.setWindowTitle(f"Novacoin - {network}")

    def _setup_window(self) -> None:
        """Set titles, size constraints and the central backdrop."""
        self._apply_window_title()
        self.setMinimumSize(1120, 720)
        self.resize(1360, 880)
        self.backdrop = QWidget(self)
        self.backdrop.setObjectName("RootBackdrop")
        self.setCentralWidget(self.backdrop)
        self.toast = ToastManager(
            self.backdrop,
            animations=bool(self.settings.animations),
        )

    def _place_ascii_coin(self) -> None:
        """The coin lives in the sidebar; no extra placement is required."""

    def _build_shell(self) -> None:
        """Create sidebar, header, page stack and footer."""
        shell = QHBoxLayout(self.backdrop)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        shell.addWidget(self._build_sidebar())

        content = QWidget()
        content.setObjectName("Content")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        content_layout.addWidget(self._build_header())
        content_layout.addWidget(self._build_banner())

        self.stack = QStackedWidget()
        self.stack.setObjectName("PageStack")
        content_layout.addWidget(self.stack, 1)
        content_layout.addWidget(self._build_footer())
        shell.addWidget(content, 1)

    def _build_sidebar(self) -> QWidget:
        """Create brand, navigation groups and daemon state."""
        sidebar = QFrame()
        self.sidebar = sidebar
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(236)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(16, 18, 16, 16)
        layout.setSpacing(6)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        self.brand_label = QLabel()
        self.brand_label.setFixedSize(38, 38)
        self.brand_label.setToolTip("Novacoin")
        brand_text = QVBoxLayout()
        brand_text.setSpacing(1)
        brand_name = QLabel("Novacoin")
        brand_name.setObjectName("SectionTitle")
        self.network_name = QLabel(self._network_caption())
        self.network_name.setObjectName("Faint")
        brand_text.addWidget(brand_name)
        brand_text.addWidget(self.network_name)
        brand_row.addWidget(self.brand_label)
        brand_row.addLayout(brand_text, 1)
        layout.addLayout(brand_row)
        layout.addSpacing(16)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self._add_nav_section(layout, "КОШЕЛЕК", NAV_META[:5])
        layout.addSpacing(10)
        self._add_nav_section(layout, "ИНСТРУМЕНТЫ", NAV_META[5:])
        layout.addStretch(1)
        self.daemon_pill = Pill("Демон не запущен", "neutral")
        self.daemon_pill.setToolTip("Состояние процесса novacoind")
        self.ascii_coin = AsciiCoin(
            self.settings,
            self.themes.tokens,
            self.themes.mono_family,
            asset_path=Path(__file__).resolve().parents[1] / "assets" / "coin3d_sidebar.txt",
            parent=sidebar,
        )
        self.ascii_coin.setFixedSize(196, 208)
        self.ascii_coin.setToolTip("NovaCoin")
        layout.addWidget(self.ascii_coin, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(4)
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(8)
        status_row.addWidget(self.daemon_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        status_row.addStretch(1)
        self.version_label = QLabel(f"Версия {__version__}")
        self.version_label.setObjectName("Faint")
        status_row.addWidget(self.version_label, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(status_row)
        return sidebar

    def _add_nav_section(
        self, layout: QVBoxLayout, title: str, entries: tuple[tuple[str, str, str], ...]
    ) -> None:
        """Create a labelled block of navigation buttons."""
        caption = QLabel(title)
        caption.setObjectName("Faint")
        caption.setContentsMargins(8, 0, 0, 2)
        layout.addWidget(caption)
        for page_id, text, icon_name in entries:
            button = QPushButton(text)
            button.setObjectName("NavButton")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setIconSize(QSize(18, 18))
            button.setToolTip(f"Перейти: {text} (Alt+{len(self._nav_buttons) + 1})")
            button.clicked.connect(
                lambda _checked=False, key=page_id: self.navigate(key)
            )
            self.nav_group.addButton(button)
            self._nav_buttons[page_id] = button
            layout.addWidget(button)

    def _build_header(self) -> QWidget:
        """Create title row with connection, sync and quick actions."""
        header = QFrame()
        self.header = header
        header.setObjectName("Header")
        header.setFixedHeight(74)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(24, 12, 20, 12)
        layout.setSpacing(10)
        text_column = QVBoxLayout()
        text_column.setSpacing(1)
        self.title_label = QLabel("Обзор")
        self.title_label.setObjectName("PageTitle")
        self.subtitle_label = QLabel("")
        self.subtitle_label.setObjectName("PageSubtitle")
        text_column.addWidget(self.title_label)
        text_column.addWidget(self.subtitle_label)
        layout.addLayout(text_column, 1)

        self.network_pill = Pill("Проверка связи", "neutral")
        self.network_pill.setToolTip("Состояние соединения с локальным прокси")
        layout.addWidget(self.network_pill)
        self.sync_pill = Pill("Синхронизация", "neutral")
        self.sync_pill.setToolTip("Высота блоков и готовность парсера UTXO")
        layout.addWidget(self.sync_pill)
        self.header_spinner = Spinner(size=16)
        layout.addWidget(self.header_spinner)
        self.refresh_button = QPushButton()
        self.refresh_button.setObjectName("IconButton")
        self.refresh_button.setFixedSize(34, 34)
        self.refresh_button.setToolTip("Обновить данные (Ctrl+R)")
        self.refresh_button.clicked.connect(self.refresh_current)
        self.theme_button = QPushButton()
        self.theme_button.setObjectName("IconButton")
        self.theme_button.setFixedSize(34, 34)
        self.theme_button.setToolTip("Переключить темную и светлую тему (Ctrl+Shift+T)")
        self.theme_button.clicked.connect(self.themes.toggle_light)
        self.settings_button = QPushButton()
        self.settings_button.setObjectName("IconButton")
        self.settings_button.setFixedSize(34, 34)
        self.settings_button.setToolTip("Открыть настройки (Ctrl+,)")
        self.settings_button.clicked.connect(lambda: self.navigate("settings"))
        layout.addWidget(self.refresh_button)
        layout.addWidget(self.theme_button)
        layout.addWidget(self.settings_button)
        return header

    def _build_banner(self) -> QWidget:
        """Create a dismissible banner used for connection problems."""
        self.banner = QFrame()
        self.banner.setObjectName("Banner")
        self.banner.setVisible(False)
        layout = QHBoxLayout(self.banner)
        layout.setContentsMargins(18, 10, 14, 10)
        layout.setSpacing(10)
        self.banner_icon = QLabel()
        self.banner_icon.setFixedSize(18, 18)
        self.banner_label = QLabel("")
        self.banner_label.setWordWrap(True)
        self.banner_label.setObjectName("Muted")
        layout.addWidget(self.banner_icon)
        layout.addWidget(self.banner_label, 1)
        self.retry_button = QPushButton("Повторить")
        self.retry_button.setObjectName("GhostButton")
        self.retry_button.setToolTip("Повторить проверку прокси")
        self.retry_button.clicked.connect(lambda: self._check_connection(manual=True))
        self.banner_settings = QPushButton("Настройки")
        self.banner_settings.setObjectName("GhostButton")
        self.banner_settings.setToolTip("Открыть параметры подключения")
        self.banner_settings.clicked.connect(lambda: self.navigate("settings"))
        layout.addWidget(self.retry_button)
        layout.addWidget(self.banner_settings)
        return self.banner

    def _build_footer(self) -> QWidget:
        """Create the compact status strip."""
        footer = QFrame()
        self.footer = footer
        footer.setObjectName("StatusBar")
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(20, 6, 18, 6)
        layout.setSpacing(8)
        self.footer_spinner = Spinner(size=12)
        self.footer_status = QLabel("Готово")
        self.footer_status.setObjectName("Muted")
        self.footer_parser = QLabel("Парсер: нет данных")
        self.footer_parser.setObjectName("Faint")
        self.footer_sync = QLabel("")
        self.footer_sync.setObjectName("Faint")
        layout.addWidget(self.footer_spinner)
        layout.addWidget(self.footer_status, 1)
        layout.addWidget(self.footer_parser)
        layout.addWidget(self.footer_sync)
        return footer

    def _build_pages(self) -> None:
        """Create a lazy page registry and open the last visited page."""
        self._pages = _LazyPages(self._create_page)
        last = self.settings.last_page
        if last not in {page_id for page_id, _text, _icon in NAV_META}:
            last = "overview"
        self.navigate(last)

    def _create_page(self, page_id: str):
        """Instantiate one page, connect it and apply the current theme."""
        page_class = next(
            (cls for cls in PAGE_CLASSES if cls.page_id == page_id), None
        )
        if page_class is None:
            raise KeyError(page_id)
        page = page_class(self.context)
        self.stack.addWidget(page)
        page.statusMessage.connect(self._on_page_status)
        page.errorRaised.connect(self._on_page_error)
        page.busyChanged.connect(self._on_page_busy)
        page.navigateRequested.connect(self.navigate)
        page.transactionSelected.connect(self._open_transaction)
        if page_id == "coins":
            page.sendRequested.connect(self._on_coins_send_requested)
        if page_id == "settings":
            page.connectionChanged.connect(self._on_connection_settings)
            page.daemonRestartRequested.connect(self._restart_daemon)
            page.lockRequested.connect(self.lock_wallet)
            page.vaultChanged.connect(self._on_vault_changed)
        page.apply_theme()
        if self.translations.language != SOURCE_LANGUAGE:
            self.translations.translate_tree(page)
        return page

    def _build_lock_overlay(self) -> None:
        """Create the full-window lock screen above the shell."""
        self.lock_overlay = LockOverlay(self.themes.tokens, self.backdrop)
        self.lock_overlay.hide()
        self.lock_overlay.unlockRequested.connect(self._unlock_wallet)
        self.lock_overlay.quitRequested.connect(self._quit)

    def _lock_on_start(self) -> None:
        """Ask for the vault password when a configured vault is still locked."""
        vault = self.settings.vault
        if vault is not None and vault.configured and vault.is_locked:
            self.show_lock_screen()

    def show_lock_screen(self) -> None:
        """Cover the wallet with the opaque unlock screen."""
        overlay = getattr(self, "lock_overlay", None)
        if overlay is None:
            return
        overlay.setGeometry(self.backdrop.rect())
        overlay.reset()
        overlay.show()
        overlay.raise_()

    def _build_daemon(self) -> None:
        """Create the owned daemon process controller."""
        if self.demo:
            self.daemon_pill.set_text("Локальные данные")
            self.daemon_pill.set_level("accent")
            settings_page = self._pages.get("settings")
        if settings_page is not None:
            settings_page.set_daemon_status(
                "Демо-режим: novacoind не запускается",
                self.themes.tokens.get("accent", "#E6EAF0"),
            )
            return
        self._daemon = DaemonProcess(self.settings, self.project, self)
        self._daemon.stateChanged.connect(self._on_daemon_state)
        self._daemon.ready.connect(self._on_daemon_ready)
        self._daemon.failed.connect(self._on_daemon_failed)
        self._daemon.stopped.connect(lambda _code: self._check_connection())

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------
    def navigate(self, page_id: str) -> None:
        """Show a page and update navigation, header and persistence."""
        if self._locked:
            return
        page = self._pages[page_id]
        if page is None:
            return
        current = self.stack.currentWidget()
        if current is page:
            self.settings.set("behavior/last_page", page_id)
            return
        if current is not None and current is not page:
            current.deactivate()
        self.stack.setCurrentWidget(page)
        for key, button in self._nav_buttons.items():
            button.setChecked(key == page_id)
        self.title_label.setText(page.page_title)
        self.subtitle_label.setText(page.page_subtitle)
        self.subtitle_label.setVisible(bool(page.page_subtitle))
        self.settings.set("behavior/last_page", page_id)
        self._update_nav_icons()
        page.activate()
        if self._motion is not None:
            self._motion.page_in(page)
        if self.translations.language != SOURCE_LANGUAGE:
            self.translations.translate_tree(self)
            if page_id != "settings":
                page.refresh()

    @property
    def current_page(self) -> Any:
        """Return the page currently visible in the stack."""
        return self.stack.currentWidget()

    @property
    def _locked(self) -> bool:
        """True while the unlock overlay owns the window."""
        overlay = getattr(self, "lock_overlay", None)
        return bool(overlay is not None and overlay.isVisible())

    def refresh_current(self) -> None:
        """Refresh the active page and the connection state."""
        page = self.current_page
        if page is not None and hasattr(page, "refresh"):
            page.refresh()
        self._check_connection(manual=True)

    # ------------------------------------------------------------------
    # Connection and synchronization
    # ------------------------------------------------------------------
    def _network_caption(self) -> str:
        """Return the network label used in the title and sidebar."""
        if self.demo:
            return "Демо-сеть"
        return "Тестовая сеть" if self.project.testnet else "Основная сеть"

    def _check_connection(self, manual: bool = False) -> None:
        """Probe the local proxy without blocking the interface."""
        if self.demo:
            self._online = True
            self._checking = False
            self.banner.setVisible(False)
            self.network_pill.set_text("Демо-сеть")
            self.network_pill.set_level("accent")
            self.network_pill.setToolTip(
                "Данные созданы локально, сеть не используется"
            )
            self.sync_pill.setVisible(False)
            self.footer_status.setText("Локальные данные")
            self.footer_sync.setText("Сеть не используется")
            self.footer_parser.setText("Парсер: демо")
            page = self.current_page
            if page is not None:
                page.activate()
            self._update_tray_state()
            return
        if self._checking:
            return
        self._checking = True
        if manual:
            self.footer_status.setText("Проверка соединения...")
        self.network_pill.set_text("Проверка связи")
        self.network_pill.set_level("neutral")
        from ..core.tasks import run_async

        run_async(
            self._probe_connection,
            self._on_connection_ok,
            lambda error: self._on_connection_error(error, manual),
            self._on_connection_done,
        )

    def _probe_connection(self) -> SyncStatus:
        """Fetch network and chain information in one background step."""
        network = self.service.network_info()
        chain = self.service.chain_info()
        return build_sync_status(network, chain, self.project)

    def _on_connection_ok(self, status: SyncStatus) -> None:
        """Mark online, update indicators and refresh stale content."""
        was_online = self._online
        self._online = True
        self._sync = status
        self.banner.setVisible(False)
        self.network_pill.set_text("В сети")
        self.network_pill.set_level("success")
        network_label = "Тестовая сеть" if status.network.testnet else "Основная сеть"
        self.network_pill.setToolTip(
            f"{network_label}, блок {format_int(status.network.blocks)}, "
            f"соединений {format_int(status.network.connections)}"
        )
        self.network_name.setText(network_label)
        self._apply_sync_status(status)
        self.footer_status.setText("Готово")
        if not was_online:
            page = self.current_page
            if page is not None and hasattr(page, "mark_stale"):
                page.mark_stale()
            QTimer.singleShot(0, self._activate_current)

    def _activate_current(self) -> None:
        """Activate the current page after the first successful connection."""
        page = self.current_page
        if page is not None:
            page.activate()

    def _on_connection_error(self, error: object, manual: bool) -> None:
        """Show an offline banner with an actionable hint."""
        self._online = False
        self.network_pill.set_text("Нет связи")
        self.network_pill.set_level("danger")
        self.network_pill.setToolTip(humanize_error(error))
        self.sync_pill.set_text("Синхронизация")
        self.sync_pill.set_level("neutral")
        self.footer_status.setText("Прокси недоступен")
        self.footer_sync.setText("")
        message = humanize_error(error)
        self._show_banner(
            "Нет связи с локальным прокси. Запустите python main.py в каталоге проекта "
            f"или проверьте настройки. {message}",
            "warning",
        )
        if manual:
            self.toast.error(message, title="Подключение")
        self._update_tray_state()

    def _on_connection_done(self) -> None:
        """Clear the connection guard."""
        self._checking = False

    def _apply_sync_status(self, status: SyncStatus) -> None:
        """Update header and footer with block and parser progress."""
        daemon_percent = float(status.daemon_percent)
        if status.fully_synced:
            self.sync_pill.set_text("Синхронизировано")
            self.sync_pill.set_level("success")
        elif not status.daemon_synced:
            self.sync_pill.set_text(f"Блоки {format_percent(daemon_percent / 100)}")
            self.sync_pill.set_level("warning")
        else:
            self.sync_pill.set_text(
                f"Парсер {format_percent(float(status.parser.percent) / 100)}"
            )
            self.sync_pill.set_level("warning")
        self.sync_pill.setToolTip(
            f"Блок {format_int(status.blocks)} из {format_int(status.headers)}; "
            f"демон {format_percent(daemon_percent / 100)}; "
            f"парсер {format_int(status.parser.last_parsed)} из "
            f"{format_int(status.parser.last_known)}"
        )
        self.footer_sync.setText(
            f"Блок {format_int(status.blocks)} / {format_int(status.headers)}"
        )
        self._update_parser_footer()
        self._update_tray_state()

    def _update_parser_footer(self) -> None:
        """Read local parser height files for the footer."""
        if self.demo:
            self.footer_parser.setText("Парсер: демо")
            return
        progress = load_parser_progress(self.project)
        if progress.available:
            self.footer_parser.setText(
                f"Парсер: {format_int(progress.last_parsed)} / "
                f"{format_int(progress.last_known)}"
            )
            self.footer_parser.setToolTip(
                "Локальный индекс UTXO: "
                f"{format_percent(float(progress.percent) / 100)}"
            )
        else:
            self.footer_parser.setText("Парсер: нет данных")
            self.footer_parser.setToolTip("Файлы индексатора еще не созданы")

    def _show_banner(self, text: str, level: str = "warning") -> None:
        """Show the connection banner with semantic styling."""
        self.banner.setObjectName("ErrorBanner" if level == "error" else "Banner")
        self.banner.style().unpolish(self.banner)
        self.banner.style().polish(self.banner)
        color = self.themes.tokens.get(
            "warning" if level == "warning" else "negative", "#F3C969"
        )
        pixmap = icon("warning" if level == "warning" else "error", color, 18).pixmap(
            18, 18
        )
        self.banner_icon.setPixmap(pixmap)
        self.banner_label.setText(text)
        self.banner.setVisible(True)

    def _on_connection_settings(self) -> None:
        """Rebuild the RPC service after proxy credentials changed."""
        self._rebuild_service()
        self._online = False
        self._check_connection(manual=True)

    def _rebuild_service(self) -> None:
        """Recreate the RPC client and share it with every page."""
        if self.demo:
            self.toast.info("Демо-режим использует локальные данные")
            return
        old = getattr(self.service, "client", None)
        url, user, password = self.settings.effective_proxy()
        client = RPCClient(url, user, password, timeout=self.settings.timeout_seconds)
        self.service = WalletService(client)
        self.context.service = self.service
        for page in self._pages.values():
            page.service = self.service
        if old is not None:
            old.close()

    # ------------------------------------------------------------------
    # Daemon
    # ------------------------------------------------------------------
    def _maybe_start_daemon(self) -> None:
        """Start the owned daemon when the preference is enabled."""
        if self.demo or self._daemon is None:
            return
        if self.settings.daemon_autostart:
            self._daemon.start()
        else:
            self.daemon_pill.set_text("Демон не запущен")
            self.daemon_pill.set_level("neutral")

    def _on_daemon_state(self, state: str) -> None:
        """Mirror daemon state in the sidebar and settings page."""
        mapping = {
            "stopped": ("Демон остановлен", "neutral"),
            "starting": ("Запуск демона", "warning"),
            "running": ("Демон работает", "success"),
            "stopping": ("Остановка демона", "warning"),
            "missing": ("Демон не найден", "danger"),
            "failed": ("Ошибка демона", "danger"),
        }
        text, level = mapping.get(state, (state, "neutral"))
        self.daemon_pill.set_text(text)
        self.daemon_pill.set_level(level)
        color = self.themes.tokens.get(
            {"success": "positive", "warning": "warning", "danger": "negative"}.get(
                level, "muted"
            ),
            "#A7B1C2",
        )
        settings_page = self._pages.get("settings")
        if settings_page is not None:
            settings_page.set_daemon_status(text, color)
        if state == STATE_RUNNING:
            self.daemon_pill.setToolTip(
                "Демон запущен"
                if self._daemon and self._daemon.owned
                else "Подключен внешний демон"
            )
        self._update_tray_state()

    def _on_daemon_ready(self, external: bool) -> None:
        """Refresh connectivity as soon as the daemon answers."""
        self.daemon_pill.setToolTip(
            "Внешний демон" if external else "Демон запущен этим окном"
        )
        QTimer.singleShot(600, self._check_connection)

    def _on_daemon_failed(self, message: str) -> None:
        """Report daemon failures without hiding the rest of the wallet."""
        self.toast.error(message, title="novacoind")
        self.daemon_pill.set_text("Ошибка демона")
        self.daemon_pill.set_level("danger")
        self.daemon_pill.setToolTip(message)
        if not self._online:
            self._show_banner(
                "Демон novacoind не запущен. Укажите путь к бинарнику в настройках "
                f"или запустите его вручную. {message}",
                "error",
            )

    def _restart_daemon(self) -> None:
        """Restart the owned daemon from the settings page."""
        if self._daemon is None:
            self.toast.info("В демо-режиме демон не запускается")
            return
        self._daemon.restart()
        self.toast.info("Перезапуск novacoind...")

    # ------------------------------------------------------------------
    # Page signals
    # ------------------------------------------------------------------
    def _on_page_status(self, message: str, timeout: int) -> None:
        """Forward transient page messages to the toast area."""
        self._sounds.play("notify")
        self.toast.info(message, duration=max(1500, timeout))
        self.footer_status.setText(message)

    def _on_page_error(self, message: str) -> None:
        """Forward page errors to a toast."""
        self._sounds.play("error")
        self.toast.error(message, title="Ошибка")
        self.footer_status.setText("Ошибка")

    def _on_page_busy(self, busy: bool) -> None:
        """Track page refreshes in the header and footer."""
        self._busy_count = max(0, self._busy_count + (1 if busy else -1))
        active = self._busy_count > 0
        if active:
            self.header_spinner.start()
            self.footer_spinner.start()
        else:
            self.header_spinner.stop()
            self.footer_spinner.stop()

    def _open_transaction(self, transaction: object) -> None:
        """Open the transaction detail dialog."""
        dialog = TxDetailsDialog(
            transaction, dict(self.themes.tokens), self.settings.verbosity, self
        )
        dialog.exec()

    def _on_coins_send_requested(self, _utxos: object) -> None:
        """Open the send page after choosing inputs in the coin table."""
        self.navigate("send")
        send_page = self._pages["send"]
        if hasattr(send_page, "preselect"):
            send_page.preselect(_utxos)

    # ------------------------------------------------------------------
    # Timers and shortcuts
    # ------------------------------------------------------------------
    def _start_timers(self) -> None:
        """Start periodic refresh and parser indicators."""
        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self._periodic_refresh)
        self._apply_refresh_interval()
        self.settings.changed.connect(self._on_setting_changed)
        self._parser_timer = QTimer(self)
        self._parser_timer.setInterval(5000)
        self._parser_timer.timeout.connect(self._update_parser_footer)
        self._parser_timer.start()
        self._setup_auto_lock()

    def _apply_refresh_interval(self) -> None:
        """Restart the timer using the configured interval."""
        self._refresh_timer.setInterval(max(5, self.settings.refresh_seconds) * 1000)
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _on_setting_changed(self, key: str, _value: object) -> None:
        """React to settings that affect the shell."""
        if key == "behavior/refresh_seconds":
            self._apply_refresh_interval()
        elif key == "appearance/batch":
            if self.toast is not None:
                self.toast.set_animations(self.settings.animations)
            for page in self._pages.values():
                page.mark_stale()
            current = self.current_page
            if current is not None and current.page_id != "settings":
                current.refresh()
        elif key == "daemon/autostart" and self.settings.daemon_autostart:
            self._maybe_start_daemon()
        elif key == "security/auto_lock_minutes":
            self._last_activity = time.monotonic()

    def _periodic_refresh(self) -> None:
        """Refresh the active page and reconnect if needed."""
        if self._locked:
            return
        if self.isMinimized() or not self.isVisible():
            return
        if not self._online:
            self._check_connection()
            return
        page = self.current_page
        if page is not None and getattr(page, "auto_refresh", False):
            page.refresh()
        self._update_parser_footer()

    def _bind_shortcuts(self) -> None:
        """Register global keyboard shortcuts."""
        self._shortcuts: list[QShortcut] = []
        for index, (page_id, _text, _icon) in enumerate(NAV_META, start=1):
            shortcut = QShortcut(QKeySequence(f"Alt+{index}"), self)
            shortcut.activated.connect(lambda key=page_id: self.navigate(key))
            self._shortcuts.append(shortcut)
        self._shortcut("Ctrl+R", self.refresh_current)
        self._shortcut("F5", self.refresh_current)
        self._shortcut("Ctrl+Q", self._quit)
        self._shortcut("Ctrl+Shift+T", self.themes.cycle)
        self._shortcut("Ctrl+,", lambda: self.navigate("settings"))
        self._shortcut("F1", self._show_shortcuts)

    def _shortcut(self, sequence: str, callback: Any) -> QShortcut:
        """Create and connect one window shortcut."""
        shortcut = QShortcut(QKeySequence(sequence), self)
        shortcut.activated.connect(callback)
        if hasattr(self, "_shortcuts"):
            self._shortcuts.append(shortcut)
        return shortcut

    def _show_shortcuts(self) -> None:
        """Open the keyboard shortcut reference."""
        ShortcutsDialog(dict(self.themes.tokens), self).exec()

    # ------------------------------------------------------------------
    # Theme, geometry and shutdown
    # ------------------------------------------------------------------
    def _on_theme_changed(self, theme: object) -> None:
        """Recolor icons, brand mark and page-specific details."""
        self.setWindowIcon(app_icon(theme))
        self.brand_label.setPixmap(brand_mark(theme, 38))
        self.ascii_coin.set_tokens(theme.tokens)
        self.ascii_coin.set_mono_family(self.themes.mono_family)
        muted = theme.color("muted")
        self.refresh_button.setIcon(icon("refresh", muted, 18))
        self.theme_button.setIcon(icon("sun" if theme.dark else "moon", muted, 18))
        self.settings_button.setIcon(icon("settings", muted, 18))
        self.banner_icon.setPixmap(
            icon("warning", theme.color("warning"), 18).pixmap(18, 18)
        )
        self._update_nav_icons()
        if hasattr(self, "tray"):
            self.tray.setIcon(app_icon(theme))
        for page in self._pages.values():
            if hasattr(page, "apply_theme"):
                page.apply_theme()

    def _update_nav_icons(self) -> None:
        """Tint navigation icons according to active state."""
        current = self.current_page.page_id if self.current_page is not None else ""
        theme = self.themes.theme
        for page_id, button in self._nav_buttons.items():
            button.setIcon(
                nav_icon(
                    NAV_META[[item[0] for item in NAV_META].index(page_id)][2],
                    theme,
                    page_id == current,
                )
            )


    # ------------------------------------------------------------------
    # Privacy and wallet lock
    # ------------------------------------------------------------------
    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802 - Qt API
        """Track activity and run the idle auto-lock check."""
        event_type = event.type()
        if event_type in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseMove,
            QEvent.Type.Wheel,
            QEvent.Type.KeyPress,
            QEvent.Type.TouchBegin,
        ):
            self._last_activity = time.monotonic()
        if event_type == QEvent.Type.ApplicationDeactivate:
            self._check_auto_lock()
        return super().eventFilter(obj, event)

    def _apply_capture_protection(self) -> None:
        """Enable Electrum-style OS screenshot blackout for this window."""
        try:
            handle = int(self.winId())
        except RuntimeError:  # window handle not available yet
            QTimer.singleShot(250, self._apply_capture_protection)
            return
        set_capture_exclusion(handle)

    def _setup_auto_lock(self) -> None:
        """Check idle time periodically while the vault is unlocked."""
        self._auto_lock_timer = QTimer(self)
        self._auto_lock_timer.setInterval(15000)
        self._auto_lock_timer.timeout.connect(self._check_auto_lock)
        self._auto_lock_timer.start()

    def _check_auto_lock(self) -> None:
        """Lock the wallet when the configured idle interval has passed."""
        minutes = self.settings.auto_lock_minutes
        if minutes <= 0 or not self.settings.vault_unlocked:
            return
        if self.lock_overlay.isVisible():
            return
        if time.monotonic() - self._last_activity >= minutes * 60:
            self.lock_wallet()

    def _clear_sensitive_clipboard(self) -> None:
        """Remove wallet data that could leak through the clipboard on lock."""
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return
        mime = clipboard.mimeData()
        if mime is None:
            return
        if mime.hasImage() or mime.hasUrls():
            clipboard.clear()
            return
        if mime.hasText():
            text = mime.text().strip()
            compact = "".join(text.split())
            if len(compact) >= 24 and all(ch.isalnum() for ch in compact):
                clipboard.clear()

    def lock_wallet(self) -> None:
        """Wipe the vault key and show the unlock screen."""
        if not self.settings.vault_configured:
            self.toast.info(
                "Сначала задайте пароль хранилища в настройках",
                title="Блокировка",
            )
            self.navigate("settings")
            return
        self.settings.lock_vault()
        if self._refresh_timer is not None:
            self._refresh_timer.stop()
        if self._parser_timer is not None:
            self._parser_timer.stop()
        if self._auto_lock_timer is not None:
            self._auto_lock_timer.stop()
        self.stack.setEnabled(False)
        self.sidebar.setEnabled(False)
        self.header.setEnabled(False)
        self.footer.setEnabled(False)
        if self._translation_timer is not None:
            self._translation_timer.stop()
        for shortcut in getattr(self, "_shortcuts", []):
            shortcut.setEnabled(False)
        service = getattr(self.context, "service", None)
        client = getattr(service, "client", None)
        if client is not None and hasattr(client, "wipe"):
            try:
                client.wipe()
            except Exception:
                pass
        self.lock_overlay.setFocus()
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, QDialog) and widget.isVisible():
                widget.reject()
        self._clear_sensitive_clipboard()
        QApplication.clipboard().clear()
        self._online = False
        self.show_lock_screen()
        self._update_tray_state()
        self.toast.info("Кошелёк заблокирован", title="Приватность")

    def _unlock_wallet(self, password: str) -> None:
        """Validate the vault password and restore the connected session."""
        if not self.settings.unlock_vault(password):
            self.lock_overlay.set_error("Неверный пароль. Попробуйте ещё раз.")
            return
        self.lock_overlay.hide()
        self.stack.setEnabled(True)
        self.sidebar.setEnabled(True)
        self.header.setEnabled(True)
        self.footer.setEnabled(True)
        for shortcut in getattr(self, "_shortcuts", []):
            shortcut.setEnabled(True)
        if self._refresh_timer is not None:
            self._refresh_timer.start()
        if self._parser_timer is not None:
            self._parser_timer.start()
        if self._auto_lock_timer is not None:
            self._auto_lock_timer.start()
        self._last_activity = time.monotonic()
        self._rebuild_service()
        self._check_connection(manual=True)
        self.refresh_current()
        self._update_tray_state()
        self.toast.success("Хранилище разблокировано", title="Приватность")

    def _on_vault_changed(self) -> None:
        """Reconnect after the vault changes."""
        if self.settings.vault_unlocked:
            self._last_activity = time.monotonic()

    def _restore_geometry(self) -> None:
        """Restore the previous window size and position."""
        geometry = self.settings.window_geometry
        if geometry and not self.restoreGeometry(geometry):
            self.resize(1360, 880)
        state = self.settings.window_state
        if state:
            self.restoreState(state)

    def _save_geometry(self) -> None:
        """Persist window geometry for the next launch."""
        self.settings.window_geometry = self.saveGeometry()
        self.settings.window_state = self.saveState()
        self.settings.sync()
        if self.history is not None:
            self.history.close()

    def _setup_tray(self) -> None:
        """Create a tray icon with quick actions and a live sync line."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(app_icon(self.themes.theme), self)
        self.tray.setToolTip(f"Novacoin - {self._network_caption()}")
        menu = QMenu(self)
        self._tray_sync_action = QAction("Синхронизация: —", self)
        self._tray_sync_action.setEnabled(False)
        self._tray_toggle_action = QAction("Скрыть окно", self)
        self._tray_toggle_action.triggered.connect(self._toggle_window)
        send_action = QAction("Отправить", self)
        send_action.triggered.connect(lambda: self._show_page("send"))
        receive_action = QAction("Получить", self)
        receive_action.triggered.connect(lambda: self._show_page("receive"))
        self._tray_lock_action = QAction("Заблокировать", self)
        self._tray_lock_action.triggered.connect(self._lock_from_tray)
        settings_action = QAction("Настройки", self)
        settings_action.triggered.connect(lambda: self._show_page("settings"))
        refresh_action = QAction("Обновить", self)
        refresh_action.triggered.connect(self.refresh_current)
        quit_action = QAction("Выход", self)
        quit_action.triggered.connect(self._quit)
        menu.addAction(self._tray_sync_action)
        menu.addSeparator()
        menu.addAction(self._tray_toggle_action)
        menu.addAction(send_action)
        menu.addAction(receive_action)
        menu.addAction(self._tray_lock_action)
        menu.addAction(settings_action)
        menu.addAction(refresh_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()
        self._update_tray_state()

    def _update_tray_state(self) -> None:
        """Mirror sync progress and lock availability in the tray menu."""
        if not hasattr(self, "tray"):
            return
        if self.demo:
            state = "Демо-данные"
        elif not self._online:
            state = "Нет связи"
        elif self._sync is not None:
            status = self._sync
            if status.fully_synced:
                state = "Синхронизировано"
            elif not status.daemon_synced:
                state = f"Блоки {format_percent(float(status.daemon_percent) / 100)}"
            else:
                state = f"Парсер {format_percent(float(status.parser.percent) / 100)}"
        else:
            state = "Синхронизация"
        if self._sync is not None:
            blocks = (
                f"Блоки {format_int(self._sync.blocks)} / "
                f"{format_int(self._sync.headers)}"
            )
            line = f"{blocks} · {state}"
        else:
            line = state
        if hasattr(self, "_tray_sync_action"):
            self._tray_sync_action.setText(line)
        self.tray.setToolTip(f"Novacoin - {self._network_caption()}\n{line}")
        if hasattr(self, "_tray_lock_action"):
            self._tray_lock_action.setEnabled(
                bool(self.settings.vault_configured and self.settings.vault_unlocked)
            )

    def _toggle_window(self) -> None:
        """Hide or restore the main window from the tray."""
        if self.isVisible() and not self.isMinimized():
            self.hide()
            if hasattr(self, "_tray_toggle_action"):
                self._tray_toggle_action.setText("Показать окно")
        else:
            self._raise_window()

    def _show_page(self, page_id: str) -> None:
        """Restore the window and open the requested page."""
        self._raise_window()
        self.navigate(page_id)

    def _lock_from_tray(self) -> None:
        """Lock the wallet from the tray menu."""
        if not self.settings.vault_configured:
            self.toast.info("Сначала задайте пароль хранилища в настройках")
            return
        self.lock_wallet()

    def _clear_topmost_later(self) -> None:
        """Drop a stale WS_EX_TOPMOST flag after the native window exists."""
        QTimer.singleShot(0, lambda: clear_topmost(int(self.winId())))

    def _raise_window(self) -> None:
        """Bring the window to the foreground without pinning it on top."""
        self.showNormal()
        clear_topmost(int(self.winId()))
        self.raise_()
        self.activateWindow()
        if hasattr(self, "_tray_toggle_action"):
            self._tray_toggle_action.setText("Скрыть окно")

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        """Restore the window on a double click."""
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._raise_window()

    def _quit(self) -> None:
        """Quit the application through the normal close path."""
        self._really_quit = True
        self.close()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Reposition the ASCII backdrop after a window resize."""
        super().resizeEvent(event)
        self._place_ascii_coin()
        overlay = getattr(self, "lock_overlay", None)
        if overlay is not None and overlay.isVisible():
            overlay.setGeometry(self.backdrop.rect())

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API
        """Save state and stop a daemon owned by this window."""
        self._save_geometry()
        self.closing.emit()
        for timer_name in ("_auto_lock_timer",):
            timer = getattr(self, timer_name, None)
            if timer is not None:
                timer.stop()
        if self._daemon is not None:
            try:
                self._daemon.stop()
            except RuntimeError:
                pass
        if hasattr(self, "tray"):
            self.tray.hide()
        if self._motion is not None:
            self._motion.shutdown()
        if self.toast is not None:
            self.toast.shutdown()
        application = QApplication.instance()
        if application is not None:
            application.removeEventFilter(self)
        self._clear_sensitive_clipboard()
        self.settings.lock_vault()
        event.accept()
        QApplication.instance().quit()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        """Create the tray icon after the window is ready."""
        super().showEvent(event)
        self._apply_capture_protection()
        self._clear_topmost_later()
        if not hasattr(self, "tray"):
            self._setup_tray()
        if not self._intro_played:
            self._intro_played = True
            if self._motion is not None:
                self._motion.fade_in(self.centralWidget(), 320)
