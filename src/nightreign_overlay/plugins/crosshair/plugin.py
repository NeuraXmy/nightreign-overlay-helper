"""General settings and lifecycle for the game-centred crosshair."""

from __future__ import annotations

from PyQt6.QtWidgets import QWidget
from qfluentwidgets import FluentIcon

from nightreign_overlay.core.i18n import tr
from nightreign_overlay.plugin import Plugin, PluginKind, PluginManifest, SettingsScope
from nightreign_overlay.plugins.capture.api import CaptureApi
from nightreign_overlay.plugins.crosshair.config import CrosshairConfig
from nightreign_overlay.plugins.crosshair.overlay import CrosshairOverlay
from nightreign_overlay.ui.components import ConfigRangeCard, ConfigSwitchCard, SettingSection
from nightreign_overlay.ui.overlay import OverlayManager


class CrosshairPlugin(Plugin):
    manifest = PluginManifest(
        id="crosshair",
        kind=PluginKind.INFRASTRUCTURE,
        icon="GAME",
        settings_scope=SettingsScope.GENERAL,
        order=5,
        requires=("capture",),
    )

    def on_load(self) -> None:
        self.config = self.ctx.config(CrosshairConfig)

    def on_activate(self) -> None:
        overlay = CrosshairOverlay(
            self.ctx.services.require(OverlayManager),
            self.ctx.services.require(CaptureApi),
            self.config,
            self.ctx.tr("plugin.name"),
        )
        self.ctx.on_cleanup(overlay.dispose)

    def create_settings_widget(self, parent: QWidget) -> QWidget:
        section = SettingSection(self.ctx.tr("plugin.name"), parent)
        section.addCards(
            ConfigSwitchCard(self.config.enabled, FluentIcon.VIEW, self.ctx.tr("settings.enabled")),
            ConfigRangeCard(
                self.config.size,
                FluentIcon.FIT_PAGE,
                self.ctx.tr("settings.size"),
                formatter=lambda size: f"{size} px",
            ),
            ConfigRangeCard(
                self.config.opacity,
                FluentIcon.TRANSPARENT,
                tr("overlay_settings.opacity.title"),
                formatter=lambda value: f"{value}%",
            ),
        )
        return section
