"""Main window: navigation between home, plugin pages, settings and about."""

from __future__ import annotations

from PyQt6.QtCore import QByteArray, QEvent, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QCloseEvent, QGuiApplication, QHideEvent, QMoveEvent, QResizeEvent, QShowEvent
from qfluentwidgets import FluentIcon, FluentWindow, NavigationItemPosition

from nightreign_overlay.core.app_config import AppConfig
from nightreign_overlay.core.game_window import GameWindowMonitor
from nightreign_overlay.core.i18n import tr
from nightreign_overlay.core.services import ServiceRegistry
from nightreign_overlay.meta import APP_NAME
from nightreign_overlay.platforms import CpuSchedulingState
from nightreign_overlay.plugin import PLUGIN_KIND_DISPLAY_ORDER, PluginManager, SettingsScope
from nightreign_overlay.ui.components.page import LazyPage
from nightreign_overlay.ui.overlay import OverlayManager
from nightreign_overlay.ui.pages import AboutPage, FaqPage, HomePage, PluginPage, SettingsPage
from nightreign_overlay.ui.theme import app_icon, fluent_icon

DEFAULT_SIZE = (1080, 760)
MINIMUM_WIDTH = 760


class MainWindow(FluentWindow):
    #: Closing or the tray toggle hid the window while the application continues running.
    hiddenToTray = pyqtSignal()
    #: An explicit action requested application exit.
    quitRequested = pyqtSignal()
    #: Whether the window is on screen (shown and not minimized); legacy "settings window opened".
    presenceChanged = pyqtSignal(bool)

    def __init__(
        self,
        config: AppConfig,
        plugins: PluginManager,
        overlays: OverlayManager,
        game_monitor: GameWindowMonitor,
        services: ServiceRegistry | None = None,
        *,
        cpu_scheduling: CpuSchedulingState | None = None,
    ) -> None:
        self._geometry_tracking = False
        self._pending_geometry_restore = False
        super().__init__()
        self._config = config
        self._quitting = False
        self._plugin_pages: dict[str, PluginPage] = {}
        self._services = services or ServiceRegistry(self)

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())
        # A normal window: not kept on top. Detection gating ignores the main window's presence.
        self.setMinimumWidth(MINIMUM_WIDTH)

        self.homePage = HomePage(config, plugins, overlays, game_monitor, self, self._services)
        self.homePage.pluginRequested.connect(self.show_plugin)
        self.addSubInterface(self.homePage, FluentIcon.HOME, tr("nav.home"))
        self._init_plugin_pages(plugins)

        self.faqPage = LazyPage("faqPage", lambda parent: FaqPage(parent, self._services), self)
        self.settingsPage = SettingsPage(
            config, plugins, self, defer_content=True, cpu_scheduling=cpu_scheduling
        )
        self.aboutPage = AboutPage(config, self, store=plugins.config_store)
        self.addSubInterface(self.faqPage, FluentIcon.HELP, tr("nav.faq"), NavigationItemPosition.BOTTOM)
        self.addSubInterface(
            self.settingsPage, FluentIcon.SETTING, tr("nav.settings"), NavigationItemPosition.BOTTOM
        )
        self.addSubInterface(self.aboutPage, FluentIcon.INFO, tr("nav.about"), NavigationItemPosition.BOTTOM)
        self._set_default_geometry()
        self._pending_geometry_restore = True

    def _init_plugin_pages(self, plugins: PluginManager) -> None:
        records = plugins.records()
        for kind in PLUGIN_KIND_DISPLAY_ORDER:
            group = [
                record
                for record in records
                if record.manifest.kind == kind and record.manifest.settings_scope == SettingsScope.PAGE
            ]
            if not group:
                continue
            self.navigationInterface.addItemHeader(
                tr(f"plugin.kind.{kind.value}"), NavigationItemPosition.SCROLL
            )
            for record in group:
                page = PluginPage(plugins, record, self, self._services)
                self._plugin_pages[record.id] = page
                self.addSubInterface(
                    page,
                    fluent_icon(record.manifest.icon),
                    plugins.display_name(record.id),
                    NavigationItemPosition.SCROLL,
                )

    def show_plugin(self, plugin_id: str) -> None:
        page = self._plugin_pages.get(plugin_id)
        if page is not None:
            self.switchTo(page)

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def prepare_quit(self) -> None:
        """Accept subsequent close events without issuing another quit request."""
        self._quitting = True

    def toggle_visibility(self) -> None:
        """Hide a visible main window, or restore a hidden/minimized one."""
        if self.is_present:
            self.hide()
            self.hiddenToTray.emit()
        else:
            self.bring_to_front()

    def setVisible(self, visible: bool) -> None:
        super().setVisible(visible)
        if visible and self._pending_geometry_restore:
            self._pending_geometry_restore = False
            # The native Fluent window already exists while hidden. Windows can deliver its
            # initial 500x500 bounds before the first show, overwriting QWidget's pending geometry.
            self._restore_window_geometry()
            self._geometry_tracking = True
            self._save_window_geometry()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._save_window_geometry()
        self.presenceChanged.emit(self.is_present)

    def moveEvent(self, event: QMoveEvent) -> None:
        super().moveEvent(event)
        self._save_window_geometry()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._save_window_geometry()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self.presenceChanged.emit(self.is_present)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._save_window_geometry()
            self.presenceChanged.emit(self.is_present)

    @property
    def is_present(self) -> bool:
        return self.isVisible() and not self.isMinimized()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._quitting:
            # The Windows frameless base may hide on Alt+F4 when quit-on-close is disabled.
            event.accept()
            return
        event.ignore()
        self.hide()
        self.hiddenToTray.emit()

    def _save_window_geometry(self) -> None:
        # A tray-only startup or native minimized bounds must not replace the last usable geometry.
        if not self._geometry_tracking or not self.is_present:
            return
        self._config.main_window_geometry.set(bytes(self.saveGeometry().toHex()).decode("ascii"))

    def _restore_window_geometry(self) -> None:
        geometry = self._config.main_window_geometry.value
        if geometry and self.restoreGeometry(QByteArray.fromHex(geometry.encode("ascii"))):
            return
        self._set_default_geometry()

    def _set_default_geometry(self) -> None:
        size = QSize(*DEFAULT_SIZE)
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(size)
            return
        area = screen.availableGeometry()
        bounds = QRect(area.topLeft(), size.boundedTo(area.size()))
        bounds.moveCenter(area.center())
        self.setGeometry(bounds)
