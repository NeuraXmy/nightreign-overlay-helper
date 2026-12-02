"""Page-level "Reset" button of plugin pages and of the general settings page."""

from __future__ import annotations

from pathlib import Path

import pytest
from PyQt6.QtCore import QRect
from PyQt6.QtWidgets import QApplication, QWidget

from nightreign_overlay.core.app_config import AppConfig
from nightreign_overlay.core.config import BoolOption, ConfigGroup, ConfigStore, RangeOption
from nightreign_overlay.core.events import EventBus
from nightreign_overlay.core.game_window import GameWindowMonitor
from nightreign_overlay.core.i18n import Translator
from nightreign_overlay.core.services import ServiceRegistry
from nightreign_overlay.plugin import Plugin, PluginManager, PluginManifest, SettingsScope
from nightreign_overlay.plugins.art_timer import plugin as art_plugin
from nightreign_overlay.plugins.art_timer.plugin import ArtTimerPlugin
from nightreign_overlay.plugins.day_timer import plugin as day_plugin
from nightreign_overlay.plugins.day_timer.plugin import DayTimerPlugin
from nightreign_overlay.plugins.input.api import HotkeyApi, HotkeyBinding, InputDevice
from nightreign_overlay.plugins.rain_timer import plugin as rain_plugin
from nightreign_overlay.plugins.rain_timer.plugin import RainTimerPlugin
from nightreign_overlay.ui.components import (
    ConfigRangeCard,
    ConfigSwitchCard,
    HotkeySettingCard,
    create_reset_button,
    reset_button,
)
from nightreign_overlay.ui.components.setting_cards import _format_binding
from nightreign_overlay.ui.main_window import MainWindow
from nightreign_overlay.ui.overlay import OverlayManager
from nightreign_overlay.ui.pages.faq import FaqPage
from nightreign_overlay.ui.pages.plugin_page import PluginPage
from nightreign_overlay.ui.pages.settings import SettingsPage
from tests.support.feature_fakes import FeatureServices
from tests.support.platform import FakeBackend
from tests.support.qt import delete_qobjects, process_events

_ALT_X = HotkeyBinding(InputDevice.KEYBOARD, ("alt", "x"))


def _confirm(monkeypatch: pytest.MonkeyPatch, answer: bool) -> list[bool]:
    asked: list[bool] = []

    def confirm(_parent: QWidget, _content: str) -> bool:
        asked.append(answer)
        return answer

    monkeypatch.setattr(reset_button, "confirm_reset", confirm)
    return asked


class _SampleConfig(ConfigGroup):
    enabled = BoolOption(True)
    level = RangeOption(5, 0, 10)


def _sample_plugin(scope: SettingsScope) -> type[Plugin]:
    class Sample(Plugin):
        manifest = PluginManifest(id="sample", settings_scope=scope)

        def on_load(self) -> None:
            self.config = self.ctx.config(_SampleConfig)
            self.extra = self.ctx.config(_SampleConfig, "extra")

        def create_settings_widget(self, parent: QWidget) -> QWidget:
            return ConfigSwitchCard(self.config.enabled, "", "enabled", parent=parent)

    return Sample


def _manager(store: ConfigStore, plugin_cls: type[Plugin]) -> PluginManager:
    manager = PluginManager(store, Translator("zh_CN"), ServiceRegistry(), EventBus())
    manager.register(plugin_cls)
    manager.load_all()
    return manager


def test_plugin_page_reset_needs_confirmation_and_restores_every_bound_group(
    store: ConfigStore, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(store, _sample_plugin(SettingsScope.PAGE))
    plugin = manager.get("sample").plugin
    page = PluginPage(manager, manager.get("sample"))
    try:
        assert page.resetButton is None
        plugin.config.enabled.set(False)
        plugin.extra.level.set(9)
        page.show()
        assert page.resetButton is not None
        assert not page.findChild(ConfigSwitchCard).switchButton.isChecked()

        asked = _confirm(monkeypatch, False)
        page.resetButton.click()
        assert asked == [False]
        assert (plugin.config.enabled.value, plugin.extra.level.value) == (False, 9)

        _confirm(monkeypatch, True)
        page.resetButton.click()
        assert (plugin.config.enabled.value, plugin.extra.level.value) == (True, 5)
        assert page.findChild(ConfigSwitchCard).switchButton.isChecked()
    finally:
        delete_qobjects(page, manager)


def test_plugin_page_reset_is_only_shown_on_the_settings_tab(store: ConfigStore, qapp: QApplication) -> None:
    manager = _manager(store, _sample_plugin(SettingsScope.PAGE))
    page = PluginPage(manager, manager.get("sample"))
    try:
        settings, tutorial = page.stack.widget(0), page.stack.widget(1)
        assert settings.layout().count() == tutorial.layout().count() == 0
        page.show()
        assert page.resetButton.isVisible()
        assert settings.layout().count() == 1 and tutorial.layout().count() == 0
        page.segmented.setCurrentItem("tutorial")
        page.stack.setCurrentIndex(1)
        assert not page.resetButton.isVisible()
        assert tutorial.layout().count() == 1
        page.stack.setCurrentIndex(0)
        assert page.resetButton.isVisible()
        assert settings.layout().count() == 1
    finally:
        delete_qobjects(page, manager)


def test_plugin_page_without_settings_has_no_reset(store: ConfigStore, qapp: QApplication) -> None:
    class Bare(Plugin):
        manifest = PluginManifest(id="bare")

    manager = _manager(store, Bare)
    page = PluginPage(manager, manager.get("bare"))
    try:
        page.show()
        assert page.resetButton is None
    finally:
        delete_qobjects(page, manager)


def test_main_window_loads_settings_and_faq_on_first_visit(store, qapp):
    config = store.bind(AppConfig, "app")
    manager = _manager(store, _sample_plugin(SettingsScope.PAGE))
    backend = FakeBackend()
    monitor = GameWindowMonitor(backend, EventBus())
    overlays = OverlayManager(backend, config, monitor)
    window = MainWindow(config, manager, overlays, monitor)
    try:
        window.stackedWidget.setAnimationEnabled(False)
        window.show()
        process_events(10)
        assert window.settingsPage.findChild(ConfigSwitchCard) is None
        assert window.faqPage.findChild(FaqPage) is None
        assert window.findChild(PluginPage).resetButton is None

        window.switchTo(window.settingsPage)
        settings_control = window.settingsPage.findChild(ConfigSwitchCard)
        assert settings_control is not None
        window.switchTo(window.faqPage)
        faq = window.faqPage.findChild(FaqPage)
        assert faq is not None
        window.show_plugin("sample")
        assert window.findChild(PluginPage).resetButton.isVisible()
        window.switchTo(window.settingsPage)
        assert window.settingsPage.findChild(ConfigSwitchCard) is settings_control
        window.switchTo(window.faqPage)
        assert window.faqPage.findChild(FaqPage) is faq
    finally:
        window.prepare_quit()
        delete_qobjects(window, overlays, monitor, manager)


def test_general_settings_reset_keeps_internal_state_and_resets_embedded_plugins(
    store: ConfigStore, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = store.bind(AppConfig, "app")
    manager = _manager(store, _sample_plugin(SettingsScope.GENERAL))
    plugin = manager.get("sample").plugin
    page = SettingsPage(config, manager)
    config.theme.set("light")
    config.master_volume.set(25)
    config.close_to_tray.set(False)
    config.tray_hint_shown.set(True)
    config.main_window_geometry.set("00abcd")
    plugin.config.enabled.set(False)

    _confirm(monkeypatch, True)
    page.resetButton.click()
    assert (config.theme.value, config.close_to_tray.value) == ("dark", True)
    assert config.master_volume.value == 100
    assert config.tray_hint_shown.value is True
    assert config.main_window_geometry.value == "00abcd"
    assert plugin.config.enabled.value is True


def test_master_volume_card_has_no_description_and_binds_both_ways(store, qapp):
    config = store.bind(AppConfig, "app")
    manager = _manager(store, _sample_plugin(SettingsScope.GENERAL))
    page = SettingsPage(config, manager)
    try:
        card = next(card for card in page.findChildren(ConfigRangeCard) if card.item is config.master_volume)
        assert card.slider.value() == 100
        assert card.valueLabel.text() == "100%"
        assert not card.contentLabel.text()
        cards = card.parentWidget().cardLayout
        assert cards.indexOf(card) == cards.count() - 1
        card.slider.setValue(35)
        assert config.master_volume.value == 35
        config.master_volume.set(0)
        assert card.slider.value() == 0
        assert card.valueLabel.text() == "0%"
        store.flush()
        restored = ConfigStore(store.path)
        assert restored.bind(AppConfig, "app").master_volume.value == 0
        restored.deleteLater()
    finally:
        page.deleteLater()


@pytest.mark.parametrize(
    ("plugin_cls", "module", "region", "actions"),
    [
        (
            DayTimerPlugin,
            day_plugin,
            "day_timer.detect_region",
            {
                "day_timer.next_day": HotkeyBinding(None),
                "day_timer.forward": HotkeyBinding(None),
                "day_timer.backward": HotkeyBinding(None),
                "day_timer.calibrate_region": HotkeyBinding(None),
            },
        ),
        (
            RainTimerPlugin,
            rain_plugin,
            "rain_timer.hp_region",
            {
                "rain_timer.toggle": HotkeyBinding(None),
                "rain_timer.calibrate_region": HotkeyBinding(None),
                "rain_timer.calibrate_color": HotkeyBinding(None),
            },
        ),
        (
            ArtTimerPlugin,
            art_plugin,
            "art_timer.art_region",
            {"art_timer.use_art": HotkeyBinding(None), "art_timer.calibrate_region": HotkeyBinding(None)},
        ),
    ],
)
def test_feature_reset_restores_shortcuts_clears_region_and_refreshes_cards(
    store: ConfigStore,
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    plugin_cls: type[Plugin],
    module: object,
    region: str,
    actions: dict[str, HotkeyBinding],
) -> None:
    fakes = FeatureServices(store, tmp_path)
    plugin = plugin_cls(fakes.context(plugin_cls.manifest.id, Path(module.__file__).parent))
    plugin.on_load()
    hotkeys = fakes.services.require(HotkeyApi)
    for action in actions:
        hotkeys.set_binding(action, _ALT_X)
    host = QWidget()
    panel = plugin.create_settings_widget(host)
    fakes.region.save_region_for_test(region, QRect(1, 2, 30, 40))
    other = QRect(5, 5, 5, 5)
    fakes.region.save_region_for_test("other.region", other)
    item = next(iter(plugin.config.items().values()))
    changed = not item.default if isinstance(item.default, bool) else item.option.maximum
    item.set(changed)
    cards = panel.findChildren(HotkeySettingCard)
    assert cards and all(card.captureButton.text() == _format_binding(_ALT_X) for card in cards)

    _confirm(monkeypatch, True)
    button = create_reset_button(plugin.reset_settings, panel, "", panel)
    button.click()
    assert {action: hotkeys.binding(action, HotkeyBinding(None)) for action in actions} == actions
    assert fakes.region.regions == {"other.region": other}
    assert item.value == item.default
    for card in cards:
        assert card.captureButton.text() == _format_binding(card.binding)
        assert card.binding == actions[card._action_id]
