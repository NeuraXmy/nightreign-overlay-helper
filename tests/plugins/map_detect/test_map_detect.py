"""Map orchestration tests; actual screen recognition still needs game captures."""

from __future__ import annotations

import sys
from pathlib import Path
from threading import Event

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QContextMenuEvent
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from nightreign_overlay.core.app_config import AppConfig
from nightreign_overlay.core.config import ConfigStore
from nightreign_overlay.core.game_window import GameWindowMonitor
from nightreign_overlay.core.i18n import Translator
from nightreign_overlay.core.input import InputDevice
from nightreign_overlay.plugin.context import PluginContext
from nightreign_overlay.plugins.capture.api import FrameCaptured
from nightreign_overlay.plugins.day_timer.api import DayStarted
from nightreign_overlay.plugins.input.api import HotkeyApi, HotkeyBinding
from nightreign_overlay.plugins.map_detect import detector as detector_module
from nightreign_overlay.plugins.map_detect import plugin as module
from nightreign_overlay.plugins.map_detect.api import MapRecognitionApi
from nightreign_overlay.plugins.map_detect.detector import MapDetectResult
from nightreign_overlay.plugins.map_detect.manual_catalog import ManualFilterCatalog, PoiChoice
from nightreign_overlay.plugins.map_detect.overlay import MapOverlayState
from nightreign_overlay.plugins.map_detect.plugin import MapDetectPlugin, MatchFlag, _Job
from nightreign_overlay.plugins.map_detect.resources import MMV_2_19, VANILLA
from nightreign_overlay.ui.components import (
    ConfigChoiceCard,
    ConfigDoubleSpinCard,
    ConfigRangeCard,
    HotkeySettingCard,
)
from nightreign_overlay.ui.overlay import OverlayManager
from tests.support.feature_fakes import FeatureServices, solid_image
from tests.support.platform import FakeBackend
from tests.support.qt import process_events

_REGION = "map_detect.map_region"
_ROOT = Path(module.__file__).parent


@pytest.fixture
def maps(store, tmp_path, monkeypatch):
    fakes = FeatureServices(store, tmp_path)
    backend = FakeBackend()
    manager = OverlayManager(backend, store.bind(AppConfig, "app"), GameWindowMonitor(backend, fakes.events))
    fakes.services.register(OverlayManager, manager)
    plugin = MapDetectPlugin(fakes.context("map_detect", _ROOT))
    plugin.on_load()
    clock = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    yield plugin, fakes, manager, clock
    plugin.on_deactivate()
    plugin.ctx.release()
    fakes.input.ctx.release()


def test_game_version_is_applied_only_on_next_load(maps, store, tmp_path, monkeypatch):
    plugin, fakes, _, _ = maps
    notices = []
    monkeypatch.setattr(module.InfoBar, "warning", lambda *args, **kwargs: notices.append(args))
    parent = QWidget()
    panel = plugin.create_settings_widget(parent)
    card = next(card for card in panel.findChildren(ConfigChoiceCard) if card.item.key == "game_version")
    assert card.comboBox.currentData() == VANILLA
    card.comboBox.setCurrentIndex(card.comboBox.findData(MMV_2_19))
    assert plugin.config.game_version.value == MMV_2_19
    assert plugin._game_version == VANILLA
    assert len(notices) == 1
    store.flush()
    saved = ConfigStore(tmp_path / "settings.yaml")
    context = PluginContext("map_detect", _ROOT, saved, Translator("zh_CN"), fakes.services, fakes.events)
    reloaded = MapDetectPlugin(context)
    reloaded.on_load()
    assert reloaded._game_version == MMV_2_19


def _job(plugin, stage="check", *, captured_at=1000.0, image=None):
    return _Job(
        plugin._generation,
        (0, 0, 100, 100),
        np.zeros((100, 100, 3), np.uint8) if image is None else image,
        False,
        plugin.config.snapshot(),
        5,
        stage,
        captured_at=captured_at,
    )


def _finish(plugin, job, result):
    plugin._pending_job = job
    plugin._busy = True
    plugin._on_completed(job, result, None)


def _ready(maps, monkeypatch):
    plugin, fakes, _, _ = maps
    plugin.on_activate()
    fakes.region.regions[_REGION] = plugin._region = QRect(0, 0, 100, 100)
    submitted = []
    monkeypatch.setattr(plugin, "_submit", submitted.append)
    return plugin, fakes, submitted


def test_browser_filters_ids_without_querying_and_accepts_any_typed_id(maps, monkeypatch):
    if sys.platform == "darwin":
        # The offscreen Qt backend has no NSView for qframelesswindow to configure.
        from qframelesswindow import FramelessWindow

        for method in ("updateFrameless", "setSystemTitleBarButtonVisible", "_updateSystemTitleBar"):
            monkeypatch.setattr(FramelessWindow, method, lambda *_: None)
    plugin, _, _, _ = maps
    plugin._open_browser()
    browser = plugin._browser
    queries = []
    monkeypatch.setattr(browser, "_draw", queries.append)
    patterns = browser._detector.info.patterns
    browser.terrain.setCurrentIndex(1)
    browser.nightlord.setCurrentIndex(1)
    ids = sorted(
        p.id
        for p in patterns
        if p.earth_shifting == browser.terrain.currentData()
        and p.nightlord == browser.nightlord.currentData()
    )
    assert [browser.map_id.itemData(i) for i in range(browser.map_id.count())] == ids
    process_events()
    assert not queries and not browser.input.text()
    browser.map_id.activated.emit(0)
    process_events()
    other = next(p.id for p in patterns if p.id not in ids)
    browser.input.setText(str(other))
    browser.input.returnPressed.emit()
    process_events()
    assert queries == [ids[0], other]


def test_lifecycle_settings_and_resources(maps):
    plugin, fakes, manager, _ = maps
    parent = QWidget()
    panel = plugin.create_settings_widget(parent)
    assert panel is not None
    algorithm = next(
        card for card in panel.findChildren(ConfigChoiceCard) if card.item.key == "earth_shifting_algorithm"
    )
    assert algorithm.item.key == "earth_shifting_algorithm"
    assert algorithm.comboBox.currentData() == "ncc"
    algorithm.comboBox.setCurrentIndex(1)
    assert plugin.config.snapshot().earth_shifting_algorithm == "template"
    plugin.config.earth_shifting_algorithm.reset()
    assert algorithm.comboBox.currentData() == "ncc"
    poi_algorithm = next(
        card for card in panel.findChildren(ConfigChoiceCard) if card.item.key == "poi_algorithm"
    )
    assert poi_algorithm.comboBox.currentData() == "cnn"
    poi_algorithm.comboBox.setCurrentIndex(0)
    assert plugin.config.snapshot().poi_algorithm == "template"
    plugin.config.poi_algorithm.reset()
    assert poi_algorithm.comboBox.currentData() == "cnn"
    advanced = {card.item.key: card for card in panel.findChildren(ConfigDoubleSpinCard)}
    assert set(advanced) == {
        "full_map_error_threshold",
        "map_stability_change_threshold",
        "map_stability_duration",
        "earth_shifting_ncc_threshold",
        "earth_shifting_error_threshold",
        "subicon_template_match_threshold",
        "poi_match_sample_ratio_w_nightlord",
        "poi_match_sample_ratio_wo_nightlord",
    }
    advanced["subicon_template_match_threshold"].spinBox.setValue(0.123)
    assert plugin.config.subicon_template_match_threshold.value == pytest.approx(0.123)
    plugin.config.subicon_template_match_threshold.reset()
    assert advanced["subicon_template_match_threshold"].spinBox.value() == pytest.approx(0.06)
    assert plugin.config.snapshot().subicon_template_match_threshold == pytest.approx(0.06)
    assert plugin.config.snapshot().map_stability_change_threshold == pytest.approx(2.0)
    assert plugin.config.snapshot().map_stability_duration == pytest.approx(0.6)
    hotkey_cards = {card._action_id: card for card in panel.findChildren(HotkeySettingCard)}
    assert set(hotkey_cards) == {f"map_detect.{action}" for action in module._ACTIONS}
    calibration = hotkey_cards.pop("map_detect.calibrate_region")
    assert calibration.parent().titleLabel.text() == plugin.ctx.tr("settings.basic")
    action_buttons = [
        button for button in calibration.findChildren(QPushButton) if button is not calibration.captureButton
    ]
    assert [button.text() for button in action_buttons] == ["标定"]
    shortcut_section = hotkey_cards["map_detect.manual_filter"].parent()
    assert shortcut_section.titleLabel.text() == "快捷键"
    for card in hotkey_cards.values():
        assert card.parent() is shortcut_section
        assert card.findChildren(QPushButton) == [card.captureButton]
    width_card = next(
        card for card in panel.findChildren(ConfigRangeCard) if card.item.key == "english_text_width_percent"
    )
    assert width_card.parent() is calibration.parent()
    assert width_card.slider.minimum() == 10 and width_card.slider.maximum() == 100
    assert width_card.slider.value() == 50 and width_card.valueLabel.text() == "50%"
    width_card.slider.setValue(75)
    assert plugin.config.snapshot().english_text_width_percent == 75
    plugin.config.english_text_width_percent.reset()
    assert width_card.slider.value() == 50 and width_card.valueLabel.text() == "50%"
    assert plugin.config.return_topk.value == 3
    plugin.on_activate()
    overlay = plugin._overlay
    assert overlay is not None and overlay.crystal_layout_count == 5
    assert not overlay.isVisible()
    assert manager.windows() == [overlay, plugin._manual_overlay, plugin._controls]
    assert fakes.capture.streams == {plugin.id}
    assert fakes.services.require(MapRecognitionApi).ready()
    hotkeys = fakes.services.require(HotkeyApi)
    for action in module._ACTIONS:
        assert hotkeys.binding(f"map_detect.{action}", HotkeyBinding(None)) == HotkeyBinding(None)
    plugin.on_deactivate()
    plugin.ctx.release()

    assert not overlay._timer.isActive()
    assert manager.windows() == [] and fakes.capture.streams == set()
    assert fakes.services.get(MapRecognitionApi) is None


def test_prepare_clears_then_reuses_snapshot_for_terrain_and_pattern(maps, monkeypatch):
    plugin, _, submitted = _ready(maps, monkeypatch)
    overlay = plugin._overlay
    overlay.set_overlay_images([Image.new("RGBA", (10, 10))])
    job = _job(plugin)
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    assert plugin._flag == MatchFlag.TRUE and overlay.overlay_images is None
    assert submitted == []
    for offset in (0.25, 0.5, 0.75):
        job = _job(plugin, captured_at=1000.0 + offset)
        _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
        assert submitted == []
    job = _job(plugin, captured_at=1001.0)
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    terrain = submitted.pop()
    assert terrain.stage == "terrain" and terrain.image is job.image
    assert terrain.captured_at == job.captured_at
    _finish(plugin, terrain, MapDetectResult(img=job.image, earth_shifting=None))
    assert plugin._flag == MatchFlag.TRUE and submitted == []
    _finish(plugin, terrain, MapDetectResult(img=job.image, earth_shifting=4))
    pattern = submitted.pop()
    assert pattern.stage == "4" and pattern.image is job.image
    assert pattern.captured_at == job.captured_at
    assert plugin._flag == MatchFlag.FALSE and overlay.map_pattern_matching
    images = [Image.new("RGBA", (10, 10)) for _ in range(3)]
    _finish(plugin, pattern, MapDetectResult(overlay_images=images))
    assert overlay.overlay_images == images and overlay.map_pattern_idx == 0
    assert overlay.crystal_layout_idx == 0 and not overlay.map_pattern_matching
    assert not plugin.ctx.services.require(MapRecognitionApi).ready()
    assert overlay.map_pattern_match_time > 0


def test_manual_visibility_survives_until_full_map_transition(maps, monkeypatch):
    plugin, _, _ = _ready(maps, monkeypatch)
    plugin._flag = MatchFlag.FALSE
    job = _job(plugin)
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    plugin._toggle_overlay()
    assert not plugin._map_overlay_visible
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    assert not plugin._map_overlay_visible
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=False))
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    assert plugin._map_overlay_visible


def test_stability_uses_capture_time_even_when_callbacks_arrive_late(maps, monkeypatch):
    plugin, _, submitted = _ready(maps, monkeypatch)
    plugin._flag = MatchFlag.TRUE
    for offset in (0.0, 0.1, 0.2):
        maps[3][0] += 10
        job = _job(plugin, captured_at=1000.0 + offset)
        _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
        assert submitted == []
    job = _job(plugin, captured_at=1000.75)
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    assert [task.stage for task in submitted] == ["terrain"]
    assert submitted[0].image is job.image


def test_stability_uses_raw_pixels_when_hdr_normalization_hides_fades(maps, monkeypatch):
    plugin, _, submitted = _ready(maps, monkeypatch)
    plugin._flag = MatchFlag.TRUE
    normalized = np.full((100, 100, 3), 120, np.uint8)
    for index in range(8):
        raw = np.full((100, 100, 3), index * 10, np.uint8)
        job = _job(plugin, captured_at=1000.0 + index * 0.25, image=raw)
        _finish(plugin, job, MapDetectResult(img=normalized, is_full_map=True))
        assert submitted == []
    for offset in (2.0, 2.25, 2.5):
        job = _job(plugin, captured_at=1000.0 + offset, image=raw)
        _finish(plugin, job, MapDetectResult(img=normalized, is_full_map=True))
    assert [task.stage for task in submitted] == ["terrain"]
    assert submitted[0].image is normalized
    assert submitted[0].captured_at == 1002.5


@pytest.mark.parametrize("interrupt", ["request", "manual", "region", "check_error"])
def test_stability_window_is_discarded_when_recognition_context_changes(maps, monkeypatch, interrupt):
    plugin, fakes, submitted = _ready(maps, monkeypatch)
    plugin._flag = MatchFlag.TRUE
    for offset in (0.0, 0.25, 0.5):
        job = _job(plugin, captured_at=1000.0 + offset)
        _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    assert submitted == []
    if interrupt == "request":
        plugin._request_match()
    elif interrupt == "manual":
        plugin._toggle_manual_filter()
        plugin._exit_manual_filter()
    elif interrupt == "region":
        fakes.region.regions[_REGION] = None
        plugin._on_frame(FrameCaptured(solid_image(100, 100, (0, 0, 0)), 1000.6))
        fakes.region.regions[_REGION] = plugin._region = QRect(0, 0, 100, 100)
    else:
        job = _job(plugin, captured_at=1000.6)
        plugin._pending_job = job
        plugin._on_completed(job, None, RuntimeError("capture check failed"))
    if plugin._flag == MatchFlag.PREPARE:
        job = _job(plugin, captured_at=1000.65)
        _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    job = _job(plugin, captured_at=1000.75)
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    assert submitted == []
    for offset in (1.0, 1.25, 1.5):
        job = _job(plugin, captured_at=1000.0 + offset)
        _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    assert [task.stage for task in submitted] == ["terrain"]


def test_day_one_interval_and_stale_results(maps, monkeypatch):
    plugin, fakes, submitted = _ready(maps, monkeypatch)
    plugin._flag = MatchFlag.FALSE
    fakes.events.publish(DayStarted(2))
    assert plugin._flag == MatchFlag.FALSE
    old = _job(plugin, "4")
    fakes.events.publish(DayStarted(1))
    assert plugin._flag == MatchFlag.PREPARE
    _finish(plugin, old, MapDetectResult(overlay_images=[Image.new("RGBA", (1, 1))]))
    assert plugin._overlay.overlay_images is None
    plugin._flag = MatchFlag.FALSE
    maps[3][0] += 2101
    job = _job(plugin)
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    assert plugin._flag == MatchFlag.TRUE and submitted == []


def test_cycle_wraps_and_opacity_fades(maps, monkeypatch):
    plugin, _, _ = _ready(maps, monkeypatch)
    overlay = plugin._overlay
    overlay.set_overlay_images([Image.new("RGBA", (10, 10)) for _ in range(2)])
    plugin._set_overlay_visible(True)
    overlay._tick()
    plugin._cycle("last_overlay_image")
    assert overlay.map_pattern_idx == 1
    plugin._cycle("next_overlay_image")
    assert overlay.map_pattern_idx == 0
    overlay.crystal_layout_idx = 0
    plugin._cycle("last_crystal_layout")
    assert overlay.crystal_layout_idx == 4
    plugin._cycle("next_crystal_layout")
    assert overlay.crystal_layout_idx == 0
    plugin._set_overlay_visible(True)
    overlay._tick()
    assert overlay.isVisible()
    plugin._set_overlay_visible(False)
    for _ in range(10):
        overlay._tick()
    assert not overlay.isVisible() and overlay._real_opacity == 0


def test_controls_clicks_share_shortcuts_without_showing_main_window(maps, monkeypatch):
    plugin, _, _ = _ready(maps, monkeypatch)
    overlay, controls = plugin._overlay, plugin._controls
    main = QWidget()
    requested = QSignalSpy(overlay.manager.mainWindowRequested)
    restored = QSignalSpy(overlay.manager.mainWindowShowRequested)
    overlay.manager.mainWindowRequested.connect(main.show)
    overlay.manager.mainWindowShowRequested.connect(main.show)
    overlay.set_overlay_images([Image.new("RGBA", (10, 10)) for _ in range(3)])
    overlay.crystal_layout_idx = 0
    plugin._set_overlay_visible(True)
    overlay._tick()
    controls.sync_from_map()
    assert controls.isVisible()
    assert overlay.config.input_mode.value == "passthrough"
    assert controls.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert not controls.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert controls.next_candidate.text() == "" and not controls.next_candidate.icon().isNull()
    QTest.mouseClick(controls.previous_candidate, Qt.MouseButton.LeftButton)
    controls.sync_from_map()
    assert overlay.map_pattern_idx == 2 and controls.candidate_index.text() == "#3/3"
    QTest.mouseClick(controls.next_candidate, Qt.MouseButton.LeftButton)
    assert overlay.map_pattern_idx == 0
    QTest.mouseClick(controls.previous_crystal, Qt.MouseButton.LeftButton)
    assert overlay.crystal_layout_idx == 4
    QTest.mouseClick(controls.next_crystal, Qt.MouseButton.LeftButton)
    assert overlay.crystal_layout_idx == 0
    plugin._flag = MatchFlag.FALSE
    generation = plugin._generation
    QTest.mouseClick(controls.recognize, Qt.MouseButton.LeftButton)
    assert plugin._flag == MatchFlag.PREPARE and plugin._generation == generation + 1
    assert not main.isVisible() and len(requested) == len(restored) == 0


def test_manual_filter_mode_hides_map_blocks_detection_and_toggles_from_controls(maps, monkeypatch):
    plugin, fakes, submitted = _ready(maps, monkeypatch)
    overlay, manual, controls = plugin._overlay, plugin._manual_overlay, plugin._controls
    plugin._set_overlay_visible(True)
    plugin._current_is_full_map = True
    overlay._tick()
    assert overlay.isVisible() and not manual.isVisible()

    generation = plugin._generation
    QTest.mouseClick(controls.manual_filter, Qt.MouseButton.LeftButton)
    assert plugin._manual_filtering and plugin._generation == generation + 1
    assert manual.isVisible() and not overlay.isVisible() and controls.isVisible()
    assert manual.pos() == overlay.pos() and manual.size() == overlay.size()
    assert not manual.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert controls.manual_filter.text() == "退出筛选"
    assert controls.candidate_group.isHidden() and controls.crystal_group.isHidden()
    assert not controls.recognize.isEnabled()
    assert manual.status_label.text() == plugin.ctx.tr("manual_filter.recognizing_entry")
    assert manual.filter_hint.isHidden()
    assert "color: white" in manual.status_label.styleSheet()
    assert manual.layout().contentsMargins().top() == 10
    assert manual.layout().contentsMargins().left() == 10
    assert "rgba(53, 69, 87, 235)" in manual.earth_shifting_combo.styleSheet()
    assert not fakes.services.require(MapRecognitionApi).ready()

    frame = FrameCaptured(solid_image(100, 100, (0, 0, 0)), 1.0)
    plugin._on_frame(frame)
    assert [job.stage for job in submitted] == ["check"]
    blocked_generation = plugin._generation
    fakes.events.publish(DayStarted(1))
    assert plugin._generation == blocked_generation

    labels = [manual.earth_shifting_combo.itemText(index) for index in range(6)]
    assert labels == ["无地形", "雪山", "火山", "腐败森林", "大空洞", "隐城"]
    assert manual.nightlord_combo.itemText(0) == "所有"
    assert [manual.nightlord_combo.itemText(index) for index in range(1, 11)] == [
        "三头野兽",
        "碎身巨鳄",
        "慧心虫",
        "征兆",
        "平衡律法的魔物",
        "暗中飞驰的猎人",
        "雾中裂缝",
        "黑夜化形者",
        "安定者们",
        "废弃物之王",
    ]
    changed = QSignalSpy(manual.earthShiftingChanged)
    manual.earth_shifting_combo.setCurrentIndex(4)
    assert manual.earth_shifting == 4 and len(changed) == 1
    expected_candidates = len(plugin._manual_catalog.candidates(4, None, {}))
    assert manual.status_label.text() == f"剩余候选地图数量：{expected_candidates}"
    assert manual.filter_hint.isVisible()
    assert manual.filter_hint.text() == "点击+号按钮并填入实际的据点类型与Boss以进行筛选"
    assert manual.filter_hint.geometry().bottom() < manual.status_label.geometry().top()
    assert "color: white" in manual.status_label.styleSheet()
    visible_position = next(button for button in manual.position_buttons.values() if not button.isHidden())
    visible_position.click()
    assert manual._popup is not None and manual._popup.isVisible()
    manual.close_popup()
    boss_changed = QSignalSpy(manual.nightlordChanged)
    manual.nightlord_combo.setCurrentIndex(3)
    assert manual.nightlord == 2 and len(boss_changed) == 1

    manual.set_map_open(False)
    assert not manual.isVisible() and not controls.isVisible()
    assert manual.earth_shifting == 4 and manual.nightlord == 2
    manual.set_map_open(True)
    assert manual.isVisible() and controls.isVisible()
    assert manual.earth_shifting == 4 and manual.nightlord == 2

    QTest.mouseClick(controls.manual_filter, Qt.MouseButton.LeftButton)
    assert not plugin._manual_filtering
    assert not manual.isVisible() and overlay.isVisible() and controls.isVisible()
    assert controls.manual_filter.text() == "手动筛选"
    assert controls.recognize.isEnabled()

    QTest.mouseClick(controls.manual_filter, Qt.MouseButton.LeftButton)
    assert manual.earth_shifting_combo.currentIndex() == -1
    assert manual.earth_shifting is None
    assert manual.nightlord_combo.currentIndex() == 0
    assert manual.nightlord is None


def test_manual_filter_can_select_map_with_screenshot_collection_disabled(maps, monkeypatch):
    plugin, fakes, submitted = _ready(maps, monkeypatch)
    monkeypatch.setattr(fakes.capture, "collection_enabled", lambda: False)
    plugin._toggle_force_display()
    plugin._toggle_manual_filter()
    assert plugin._manual_filtering and not plugin._manual_entry_recognition
    manual = plugin._manual_overlay
    manual.earth_shifting_combo.setCurrentIndex(0)
    plugin._request_manual_auto_recognition(next(iter(manual.position_buttons)))
    assert not plugin._manual_auto_in_flight and not submitted
    manual.mapIdSelected.emit(0)
    assert not plugin._manual_filtering and submitted[-1].pattern_ids == (0,)


def test_manual_filter_hotkey_is_a_toggle_and_requires_a_region(maps, monkeypatch):
    plugin, fakes, _ = _ready(maps, monkeypatch)
    hotkeys = fakes.services.require(HotkeyApi)
    hotkeys.set_binding("map_detect.manual_filter", HotkeyBinding(InputDevice.KEYBOARD, ("f9",)))

    def press():
        hotkeys.trigger_for_test(InputDevice.KEYBOARD, ("f9",))
        hotkeys.trigger_for_test(InputDevice.KEYBOARD, ())

    press()
    assert plugin._manual_filtering
    press()
    assert not plugin._manual_filtering
    fakes.region.regions.pop(_REGION)
    press()
    assert not plugin._manual_filtering


def test_manual_poi_constraints_converge_or_reset_without_losing_filters(maps, monkeypatch):
    plugin, _, submitted = _ready(maps, monkeypatch)
    plugin._current_is_full_map = True
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    catalog = plugin._manual_catalog
    assert all(button.isHidden() for button in manual.position_buttons.values())
    manual.earth_shifting_combo.setCurrentIndex(0)
    manual.nightlord_combo.setCurrentIndex(1)
    assert manual.earth_shifting == 0 and manual.nightlord == 0

    badge_pos, badge_base = next(
        (pos, base)
        for pos in catalog.positions(0, 0)
        for base in catalog.base_options(0, 0, {}, pos)
        if base and any(value is not None for value in catalog.subicon_options(0, 0, {}, pos, base))
    )
    manual.set_filter_state({badge_pos: PoiChoice(badge_base)}, {})
    assert not manual.badge_buttons[badge_pos].isHidden()
    manual.badge_buttons[badge_pos].click()
    assert manual._popup is not None and manual._popup.isVisible()
    manual.close_popup()

    target = catalog.candidates(0, 0, {})[0]
    explicit = {pos: PoiChoice(*catalog.value(target, pos)) for pos in catalog.positions(0, 0)}
    manual.set_filter_state(explicit, {})
    plugin._rematch_manual_filter()
    assert not plugin._manual_filtering
    assert submitted[-1].stage == "draw" and submitted[-1].pattern_ids == (target.id,)

    # Re-entering starts clean; an impossible setting resets only strongholds and shows the warning.
    plugin._toggle_manual_filter()
    manual.earth_shifting_combo.setCurrentIndex(0)
    manual.nightlord_combo.setCurrentIndex(1)
    pos = catalog.positions(0, 0)[0]
    impossible_base = next(
        base for base in catalog.groups() if base not in catalog.base_options(0, 0, {}, pos)
    )
    revision = plugin._manual_revision
    plugin._on_manual_poi_choice(pos, PoiChoice(impossible_base))
    assert plugin._manual_filtering and not manual.explicit_choices
    assert manual.status_label.isVisible()
    assert manual.status_label.text() == "筛选为空，请重新设置"
    assert manual.filter_hint.isHidden()
    assert "#ff4242" in manual.status_label.styleSheet()
    assert manual.earth_shifting == 0 and manual.nightlord == 0
    assert plugin._manual_revision == revision + 1


@pytest.mark.parametrize("keep_game_focus", [False, True])
def test_manual_map_id_selects_one_current_candidate(maps, monkeypatch, keep_game_focus):
    plugin, fakes, manager, _ = maps
    monkeypatch.setattr(manager.backend, "supports_nonactivating_mouse", True)
    plugin.config.keep_game_focus.set(keep_game_focus)
    plugin, _, submitted = _ready(maps, monkeypatch)
    fakes.region.regions[_REGION] = QRect(0, 0, 320, 320)
    plugin._current_is_full_map = True
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    catalog = plugin._manual_catalog
    combo = manual.map_id_combo

    def assert_ids(earth_shifting, nightlord):
        expected = sorted(
            p.id
            for p in catalog.info.patterns
            if (earth_shifting is None or p.earth_shifting == earth_shifting)
            and (nightlord is None or p.nightlord == nightlord)
        )
        assert combo.isEnabled()
        assert [combo.itemData(i) for i in range(combo.count())] == expected

    assert_ids(None, None)
    manual.nightlord_combo.setCurrentIndex(1)
    assert_ids(None, 0)
    manual.nightlord_combo.setCurrentIndex(0)
    manual.earth_shifting_combo.setCurrentIndex(0)
    assert_ids(0, None)
    manual.nightlord_combo.setCurrentIndex(1)
    initial = catalog.candidates(0, 0, {})
    assert len(initial) > 5
    assert_ids(0, 0)
    assert combo.geometry().top() > manual.nightlord_combo.geometry().bottom()
    assert combo.geometry().right() < manual.width()
    first_row = manual.layout().itemAt(0).layout()
    for i in range(1, 4):
        assert first_row.itemAt(i).geometry().left() - first_row.itemAt(i - 1).geometry().right() == 9
    assert manual.filter_hint.isVisible() and not manual.filter_hint.wordWrap()

    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    panel = manual._popup
    assert panel.isWindow() != keep_game_focus
    choices = panel.widget().layout().itemAt(0).widget()
    assert choices.model() is manual.map_id_model
    assert choices.model().rowCount() == len(initial)
    assert panel.verticalScrollBar().maximum() > 0
    first, second, third = (choices.visualRect(choices.model().index(i, 0)) for i in range(3))
    assert first.y() == second.y() < third.y()
    assert first.x() == third.x() < second.x()
    last_index = choices.model().index(choices.model().rowCount() - 1, 0)
    choices.scrollTo(last_index)
    assert choices.visualRect(last_index).isValid()
    if keep_game_focus:
        assert panel.parentWidget() is manual
        assert manual.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
        QTest.mouseClick(manual, Qt.MouseButton.LeftButton, pos=QPoint(10, 200))
    else:
        # Qt sends outside mouse events to the popup while it holds the mouse grab.
        QTest.mouseClick(panel.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(-10, 40))
    assert manual._popup is None and not panel.isVisible()
    assert plugin._manual_filtering and not submitted

    manual.set_candidate_ids([2878, 2880, 2882, 5250])
    combo.showPopup()
    panel = manual._popup
    choices = panel.widget().layout().itemAt(0).widget()
    for i in range(combo.count()):
        index = choices.model().index(i, 0)
        rect = choices.visualRect(index)
        assert rect.width() >= choices.fontMetrics().horizontalAdvance(index.data()) + 16
    assert panel.horizontalScrollBar().maximum() == 0
    manual.close_popup()
    manual.set_candidate_ids([pattern.id for pattern in initial])

    target = initial[0]
    for pos in catalog.positions(0, 0):
        choice = PoiChoice(*catalog.value(target, pos))
        remaining = catalog.candidates(0, 0, {pos: choice})
        if 1 < len(remaining) < len(initial):
            break
    else:
        pytest.fail("Expected a POI choice that narrows the real map pool")
    plugin._on_manual_poi_choice(pos, choice)
    expected_ids = sorted(p.id for p in remaining)
    assert [combo.itemData(i) for i in range(combo.count())] == expected_ids
    button = manual.position_buttons[pos]
    menu_requests = []
    monkeypatch.setattr(manual, "_open_context_menu", menu_requests.append)
    center = button.rect().center()
    for widget, position in ((button, center), (manual, QPoint(0, 0))):
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, position, widget.mapToGlobal(position))
        QApplication.sendEvent(widget, event)
        assert event.isAccepted()
    assert not menu_requests
    manual.set_filter_state({pos: PoiChoice(0, None)}, {})
    assert button.text() == "∅" and button.icon().isNull()
    QTest.mouseClick(button, Qt.MouseButton.RightButton)
    assert pos not in manual.explicit_choices
    assert_ids(0, 0)
    plugin._on_manual_poi_choice(pos, choice)
    excluded_id = next(p.id for p in initial if p.id not in expected_ids)
    manual.mapIdSelected.emit(excluded_id)
    assert plugin._manual_filtering

    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    choices = manual._popup.widget().layout().itemAt(0).widget()
    displayed_ids = [
        choices.model().data(choices.model().index(i, 0)) for i in range(choices.model().rowCount())
    ]
    assert displayed_ids == list(map(str, expected_ids))
    choice_index = choices.model().index(1, 0)
    QTest.mouseClick(
        choices.viewport(), Qt.MouseButton.LeftButton, pos=choices.visualRect(choice_index).center()
    )
    assert not plugin._manual_filtering and manual._popup is None
    assert submitted[-1].stage == "draw" and submitted[-1].pattern_ids == (expected_ids[1],)

    plugin._toggle_manual_filter()
    assert_ids(None, None)
    revision = plugin._manual_revision
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    plugin._capture_manual_entry(revision)
    assert manual.map_id_choices_open and not plugin._manual_capture_in_progress
    choices = manual._popup.widget().layout().itemAt(0).widget()
    first_index = choices.model().index(0, 0)
    assert first_index.data(Qt.ItemDataRole.DisplayRole) == "0"
    QTest.mouseClick(
        choices.viewport(), Qt.MouseButton.LeftButton, pos=choices.visualRect(first_index).center()
    )
    assert not plugin._manual_filtering
    assert submitted[-1].stage == "draw" and submitted[-1].pattern_ids == (0,)

    plugin._toggle_manual_filter()
    plugin._capture_manual_entry(revision)
    assert plugin._manual_entry_recognition
    assert_ids(None, None)


def test_manual_apply_now_draws_up_to_five_candidates_sorted_by_id(maps, monkeypatch):
    plugin, _, submitted = _ready(maps, monkeypatch)
    plugin._current_is_full_map = True
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    catalog = plugin._manual_catalog
    manual.earth_shifting_combo.setCurrentIndex(0)
    assert manual.status_label.isVisible() and manual.apply_button.isHidden()

    # Narrow with real stronghold values until 2..5 candidates remain.
    explicit, candidates = None, []
    for target in catalog.candidates(0, None, {}):
        constraints = {}
        for pos in catalog.positions(0, None):
            constraints[pos] = PoiChoice(*catalog.value(target, pos))
            candidates = catalog.candidates(0, None, constraints)
            if len(candidates) <= 5:
                break
        if 2 <= len(candidates) <= 5:
            explicit = constraints
            break
    assert explicit is not None

    manual.set_filter_state(explicit, {})
    plugin._rematch_manual_filter()
    assert plugin._manual_filtering
    assert manual.status_label.text() == f"剩余候选地图数量：{len(candidates)}"
    assert not manual.apply_button.isHidden()
    assert manual.apply_button.geometry().right() < manual.status_label.geometry().left()

    manual.apply_button.click()
    assert not plugin._manual_filtering
    job = submitted[-1]
    assert job.stage == "draw" and job.earth_shifting == 0 and job.nightlord is None
    assert job.pattern_ids == tuple(sorted(pattern.id for pattern in candidates))

    drawn = []
    monkeypatch.setattr(
        detector_module.MapDetector,
        "_draw_overlay_image",
        lambda _self, match, _size, index: drawn.append((match.pattern.id, index)) or index,
    )
    result = plugin._run_job(job)
    assert [pattern.id for pattern in result.patterns] == list(job.pattern_ids)
    assert drawn == [(pattern_id, index) for index, pattern_id in enumerate(job.pattern_ids)]
    assert result.overlay_images == list(range(len(job.pattern_ids)))


def test_manual_single_poi_auto_recognition_submits_and_applies_choice(maps, monkeypatch):
    plugin, fakes, submitted = _ready(maps, monkeypatch)
    plugin._current_is_full_map = True
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    catalog = plugin._manual_catalog
    manual.earth_shifting_combo.setCurrentIndex(0)
    manual.nightlord_combo.setCurrentIndex(1)
    pos = catalog.positions(0, 0)[0]
    ctype = next(ctype for ctype in catalog.info.possible_poi_types[(0, 0, pos)] if ctype != 0)
    fakes.capture.frame = FrameCaptured(solid_image(100, 100, (20, 30, 40)), 1.0, hdr=True)
    monkeypatch.setattr(module.QTimer, "singleShot", lambda _delay, callback: callback())

    plugin._request_manual_auto_recognition(pos)
    assert fakes.capture.captures == 1
    assert not manual._capture_hidden
    poi_job = submitted[-1]
    assert poi_job.stage == "poi" and poi_job.poi_position == pos
    assert poi_job.captured_at == fakes.capture.frame.captured_at
    assert poi_job.earth_shifting == 0 and poi_job.nightlord == 0 and poi_job.hdr

    _finish(plugin, poi_job, MapDetectResult(poi_types={pos: ctype}))
    assert manual.explicit_choices[pos] == catalog.choice_from_ctype(ctype)
    assert not plugin._manual_auto_in_flight


@pytest.mark.parametrize("unique", [False, True])
def test_detect_visible_pois_skips_empty_and_conflicts_and_applies_unique_map(maps, monkeypatch, unique):
    plugin, fakes, submitted = _ready(maps, monkeypatch)
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    catalog = plugin._manual_catalog
    assert not manual.visible_pois_button.isEnabled()
    manual.earth_shifting_combo.setCurrentIndex(0)
    manual.set_map_region(QRect(0, 0, 750, 750))
    process_events()
    assert manual.visible_pois_button.geometry().left() > manual.map_id_combo.geometry().right()
    assert manual.visible_pois_button.text() == "识别可见据点"

    patterns = catalog.candidates(0, None, {})[:3]
    positions = catalog.positions(0, None)
    manual_pos, empty, first, conflict, last = positions[:5]
    ctypes = [
        ctype
        for possible in catalog.info.possible_poi_types.values()
        for ctype in possible
        if catalog.choice_from_ctype(ctype).base
    ]
    first_type = min(ctypes)
    first_choice = catalog.choice_from_ctype(first_type)
    other_type = min(ctype for ctype in ctypes if catalog.choice_from_ctype(ctype) != first_choice)
    other_choice = catalog.choice_from_ctype(other_type)
    mocked_values = {
        manual_pos: [other_choice] * 3,
        empty: [first_choice] * 3,
        first: [first_choice, first_choice, other_choice],
        conflict: [other_choice, other_choice, first_choice],
        last: [first_choice, other_choice, other_choice],
    }
    original_values = catalog.values

    def values(pattern, pos):
        if pos in mocked_values:
            choice = mocked_values[pos][patterns.index(pattern)]
            return ((choice.base, choice.subicon),)
        return original_values(pattern, pos)

    monkeypatch.setattr(catalog, "_pool", lambda *_: patterns)
    monkeypatch.setattr(catalog, "values", values)
    manual.set_filter_state({manual_pos: other_choice}, {})
    fakes.capture.frame = FrameCaptured(solid_image(100, 100, (20, 30, 40)), 1.0)
    monkeypatch.setattr(module.QTimer, "singleShot", lambda _delay, callback: callback())

    manual.visible_pois_button.click()
    assert fakes.capture.captures == 1
    assert not manual.visible_pois_button.isEnabled() and not manual._capture_hidden
    job = submitted[-1]
    assert job.stage == "poi" and job.poi_position is None and job.poi_positions == tuple(positions)
    types = {manual_pos: first_type, empty: 0, first: first_type, conflict: first_type}
    if unique:
        types[last] = first_type
    scores = {point: 1.0 - index / 10 for index, point in enumerate(types)}

    _finish(plugin, job, MapDetectResult(poi_types=types, poi_scores=scores))
    expected = {manual_pos: other_choice, first: first_choice}
    if unique:
        expected[last] = first_choice
        assert not plugin._manual_filtering
        assert submitted[-1].stage == "draw"
        assert submitted[-1].pattern_ids == (patterns[0].id,)
    else:
        assert plugin._manual_filtering and manual.visible_pois_button.isEnabled()
        assert manual.map_id_combo.count() == 2
    assert manual.explicit_choices == expected


def test_detect_visible_pois_discards_result_after_changing_terrain(maps, monkeypatch):
    plugin, fakes, submitted = _ready(maps, monkeypatch)
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    manual.earth_shifting_combo.setCurrentIndex(0)
    fakes.capture.frame = FrameCaptured(solid_image(100, 100, (20, 30, 40)), 1.0)
    monkeypatch.setattr(module.QTimer, "singleShot", lambda _delay, callback: callback())

    manual.visible_pois_button.click()
    job = submitted[-1]
    manual.earth_shifting_combo.setCurrentIndex(1)
    assert manual.visible_pois_button.isEnabled() and not manual._capture_hidden
    _finish(plugin, job, MapDetectResult(poi_types={job.poi_positions[0]: 511}))
    assert manual.earth_shifting == 1 and not manual.explicit_choices
    assert plugin._manual_filtering


def test_controls_follow_geometry_scale_fade_and_hidden_state(maps, monkeypatch):
    plugin, _, _ = _ready(maps, monkeypatch)
    overlay, controls = plugin._overlay, plugin._controls
    plugin._region = QRect(30, 40, 750, 750)
    plugin._set_overlay_visible(True)
    overlay._tick()
    controls.sync_from_map()
    height = controls.height()
    assert controls.x() == overlay.frameGeometry().left()
    assert controls.y() == overlay.frameGeometry().bottom() + 1
    assert controls.width() == overlay.width()
    assert controls.windowOpacity() == pytest.approx(overlay.windowOpacity())
    overlay.config.scale.set(150)
    controls.sync_from_map()
    assert controls.height() == round(height * 1.5)
    assert controls.width() == overlay.width()
    assert controls.y() == overlay.frameGeometry().bottom() + 1
    plugin._set_overlay_visible(False)
    for _ in range(10):
        overlay._tick()
        controls.sync_from_map()
        assert controls.isVisible() == overlay.isVisible()
        assert controls.windowOpacity() == pytest.approx(overlay.windowOpacity())
    assert not controls.isVisible()


@pytest.mark.parametrize("scale", [50, 100, 150, 200])
def test_controls_scale_every_dimension_proportionally(maps, monkeypatch, scale):
    plugin, _, _ = _ready(maps, monkeypatch)
    overlay, controls = plugin._overlay, plugin._controls
    plugin._region = QRect(0, 0, 750, 750)
    plugin._set_overlay_visible(True)
    overlay.config.scale.set(scale)
    controls.sync_from_map()
    factor = scale / 100
    assert controls.width() == round(750 * factor)
    assert controls.height() == round(45 * factor)
    assert controls.recognize.height() == round(29 * factor)
    assert controls.previous_candidate.size().width() == round(36 * factor)
    assert controls.candidate_index.height() == round(29 * factor)
    assert controls.previous_candidate.iconSize().height() == round(16 * factor)
    assert controls.row.spacing() == round(8 * factor)


def test_automatic_map_draw_collects_once_per_five_successful_candidates(monkeypatch):
    detector = detector_module.MapDetector()
    patterns = detector.info.patterns[:4]
    candidates = [detector_module.MapPatternMatchResult(pattern, None, 0, 0) for pattern in patterns]
    monkeypatch.setattr(detector, "_match_nightlord", lambda *_: (None, 0.0))
    monkeypatch.setattr(detector, "_match_map_pattern", lambda *_, **__: candidates)
    successful = 0
    collected = []

    def draw(result, *_):
        nonlocal successful
        if result.pattern is patterns[0]:
            raise ValueError("bad candidate")
        successful += 1
        return Image.new("RGBA", (1, 1))

    monkeypatch.setattr(detector, "_draw_overlay_image", draw)
    monkeypatch.setattr(
        detector_module, "gc", type("GC", (), {"collect": lambda: collected.append(successful)})
    )
    param = detector_module.MapDetectParam(
        map_region=(0, 0, 8, 8), img=np.zeros((8, 8, 3), np.uint8), do_match_pattern=True
    )
    for _ in range(4):
        result = detector.detect(param)
        assert result.patterns == patterns[1:]
        assert len(result.overlay_images) == 3
    assert collected == [5, 10]


def test_overlay_styles_only_update_when_needed_and_keep_live_labels(maps, monkeypatch):
    plugin, _, _, _ = maps
    plugin.on_activate()
    overlay = plugin._overlay
    assert overlay is not None
    overlay._timer.stop()  # Drive each tick explicitly.
    labels = (overlay.map_pattern_label, overlay.crystal_layout_label, overlay.match_time_label)
    styles = []
    for label in labels:
        setter = label.setStyleSheet

        def record(style, *, setter=setter):
            styles.append(style)
            setter(style)

        monkeypatch.setattr(label, "setStyleSheet", record)

    overlay.set_map_region(QRect(0, 0, 750, 750))
    overlay._tick()
    assert len(styles) == 3
    size = max(8, 24 * overlay.height() // 750)
    assert all(label.styleSheet() == f"color: white; font-size: {size}px;" for label in labels)
    overlay._tick()
    assert len(styles) == 3

    overlay.update_ui_state(
        MapOverlayState(
            opacity=1.0,
            map_pattern_matching=True,
            display_crystal_layout=True,
            overlay_images=[Image.new("RGBA", (8, 8))],
        )
    )
    for _ in range(10):
        overlay._tick()
    assert overlay.isVisible()
    assert all(label.text() for label in labels)
    assert len(styles) == 3
    overlay.set_suppressed(True)
    assert not overlay.isVisible()
    overlay.set_suppressed(False)
    assert overlay.isVisible()

    overlay.set_map_region(QRect(0, 0, 400, 400))
    overlay._tick()
    assert len(styles) == 6
    assert all(label.styleSheet() == styles[-1] for label in labels)
    # A stylesheet replaced externally should be restored even at the same size.
    labels[-1].setStyleSheet("color: black;")
    overlay._tick()
    assert len(styles) == 8
    assert labels[-1].styleSheet() == labels[0].styleSheet()


def test_controls_crystals_only_when_applicable_and_no_results_disable_cycling(maps, monkeypatch):
    plugin, _, _ = _ready(maps, monkeypatch)
    overlay, controls = plugin._overlay, plugin._controls
    controls.sync_from_map()
    assert controls.crystal_group.isHidden()
    assert controls.candidate_index.text() == "#0/0"
    assert not controls.previous_candidate.isEnabled() and not controls.next_candidate.isEnabled()
    overlay.crystal_layout_idx = 1
    controls.sync_from_map()
    assert not controls.crystal_group.isHidden() and controls.crystal_index.text() == "#1/4"
    overlay.crystal_layout_idx = None
    controls.sync_from_map()
    assert controls.crystal_group.isHidden()


@pytest.mark.parametrize("scale", [50, 67, 85, 100, 115, 125, 150, 175, 200])
def test_controls_buttons_fit_inside_toolbar_and_groups(maps, monkeypatch, scale):
    plugin, _, _ = _ready(maps, monkeypatch)
    overlay, controls = plugin._overlay, plugin._controls
    plugin._region = QRect(0, 0, 750, 750)
    overlay.crystal_layout_idx = 1
    plugin._set_overlay_visible(True)
    overlay.config.scale.set(scale)
    overlay._tick()
    controls.sync_from_map()
    process_events(1)
    for button in controls._buttons:
        top = button.mapTo(controls, QPoint()).y()
        assert top >= 0
        assert top + button.height() <= controls.height(), (
            scale,
            button.geometry(),
            button.parentWidget().geometry(),
            top,
            controls.height(),
        )
        assert button.y() >= 0
        assert button.geometry().bottom() < button.parentWidget().height()


def test_calibration_square_cancel_and_reset(maps, monkeypatch):
    plugin, fakes, _ = _ready(maps, monkeypatch)
    fakes.region.regions[_REGION] = QRect(3, 4, 100, 80)
    plugin._calibrate_region()
    assert fakes.region.region(_REGION) == QRect(3, 4, 80, 80)
    plugin._flag = MatchFlag.FALSE
    plugin._overlay.map_pattern_matching = True
    monkeypatch.setattr(fakes.region, "request_region", lambda *args, **kwargs: None)
    plugin._calibrate_region()
    assert plugin._flag == MatchFlag.PREPARE and not plugin._overlay.map_pattern_matching
    plugin.config.return_topk.set(10)
    plugin.reset_settings()
    assert plugin.config.return_topk.value == plugin.config.return_topk.option.default
    assert fakes.region.region(_REGION) is None


def test_worker_drops_busy_frames_and_queued_results_after_deactivation(maps, monkeypatch):
    plugin, fakes, _, _ = maps
    plugin.on_activate()
    fakes.region.regions[_REGION] = QRect(0, 0, 100, 100)
    started, release = Event(), Event()
    calls = []

    def run(job):
        calls.append(job)
        started.set()
        assert release.wait(5)
        return MapDetectResult(img=job.image, is_full_map=False)

    monkeypatch.setattr(plugin, "_run_job", run)
    frame = FrameCaptured(solid_image(100, 100, (0, 0, 0)), 1.0)
    plugin._on_frame(frame)
    assert started.wait(5)
    plugin._on_frame(frame)
    assert len(calls) == 1 and plugin._busy
    assert calls[0].captured_at == frame.captured_at
    release.set()
    process_events()
    assert not plugin._busy and plugin._flag == MatchFlag.TRUE
    # A completion queued by the previous activation cannot alter a new activation.
    old = calls[0]
    plugin.on_deactivate()
    plugin.ctx.release()
    plugin.on_activate()
    new = _job(plugin)
    plugin._pending_job, plugin._busy = new, True
    plugin._on_completed(old, MapDetectResult(), None)
    assert plugin._pending_job is new and plugin._busy


def test_day_timer_start_refresh_rewind_and_hud_readiness(maps):
    from nightreign_overlay.plugins.day_timer import plugin as day_module
    from nightreign_overlay.plugins.day_timer.plugin import DayTimerPlugin

    plugin, fakes, _, clock = maps
    plugin.on_activate()
    day = DayTimerPlugin(fakes.context("day_timer", Path(day_module.__file__).parent))
    day.on_load()
    day.on_activate()
    try:
        label = day._hud.label
        day._start_day(1)
        assert plugin._flag == MatchFlag.PREPARE
        assert "地图识别就绪" in label.text()
        plugin._flag = MatchFlag.FALSE
        day._detected_day(1)  # Repeated DAY I banner also refreshes map readiness.
        assert plugin._flag == MatchFlag.PREPARE
        plugin._flag = MatchFlag.FALSE
        clock[0] += 300
        day._update_timer()
        day._shift(300, "rewound", "test")
        assert plugin._flag == MatchFlag.FALSE
        assert "地图识别就绪" not in label.text()
    finally:
        day.on_deactivate()
        day.ctx.release()


@pytest.mark.parametrize(
    "action", ["previous_result", "next_result", "previous_crystal", "next_crystal", "recognize"]
)
@pytest.mark.parametrize("hidden_by", ["manual", "foreground"])
def test_map_hotkeys_only_respond_when_overlay_is_displayed(maps, monkeypatch, action, hidden_by):
    plugin, fakes, _ = _ready(maps, monkeypatch)
    overlay = plugin._overlay
    overlay.set_overlay_images([Image.new("RGBA", (10, 10)) for _ in range(2)])
    overlay.crystal_layout_idx = 0
    plugin._flag = MatchFlag.FALSE
    plugin._set_overlay_visible(True)
    overlay._tick()
    assert overlay.isVisible()
    hotkeys = fakes.services.require(HotkeyApi)
    hotkeys.set_binding(f"map_detect.{action}", HotkeyBinding(InputDevice.KEYBOARD, ("f8",)))

    def state():
        return (overlay.map_pattern_idx, overlay.crystal_layout_idx, plugin._flag, plugin._generation)

    def press():
        hotkeys.trigger_for_test(InputDevice.KEYBOARD, ("f8",))
        hotkeys.trigger_for_test(InputDevice.KEYBOARD, ())

    before = state()
    if hidden_by == "manual":
        plugin._set_overlay_visible(False)
        # Ignore shortcuts immediately, including while the window is still fading out.
        assert overlay.isVisible()
    else:
        manager = maps[2]
        manager._app_config.only_when_game_foreground.set(True)
        overlay.update_visibility()
        assert not overlay.isVisible()
    press()
    assert state() == before
    if hidden_by == "manual":
        for _ in range(10):
            overlay._tick()
        assert not overlay.isVisible()
        press()
        assert state() == before
        plugin._set_overlay_visible(True)
    else:
        manager._app_config.only_when_game_foreground.set(False)
    overlay._tick()
    assert overlay.isVisible()
    press()
    assert state() != before


def test_force_display_button_keeps_windows_available_without_faking_full_map(maps, monkeypatch):
    plugin, _, submitted = _ready(maps, monkeypatch)
    parent = QWidget()
    panel = plugin.create_settings_widget(parent)
    button = next(
        b
        for b in panel.findChildren(QPushButton)
        if b.text() == plugin.ctx.tr("settings.force_display.enter")
    )
    plugin._flag = MatchFlag.TRUE
    plugin._last_match = 1000.0
    generation = plugin._generation
    button.click()
    assert button.text() == plugin.ctx.tr("settings.force_display.exit")
    assert plugin._force_display and plugin._map_overlay_visible
    assert not plugin._current_is_full_map
    assert plugin._generation == generation and plugin._flag == MatchFlag.TRUE
    plugin._overlay._tick()
    plugin._controls.sync_from_map()
    assert plugin._overlay.isVisible() and plugin._controls.isVisible()
    for _ in range(3):
        job = _job(plugin)
        _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=False))
        assert not plugin._current_is_full_map and plugin._map_overlay_visible
        assert plugin._flag == MatchFlag.TRUE and submitted == []
    plugin._on_frame(FrameCaptured(solid_image(100, 100, (0, 0, 0)), 1.0))
    assert [job.stage for job in submitted] == ["check"]
    plugin._toggle_overlay()
    assert plugin._map_overlay_visible
    button.click()
    assert button.text() == plugin.ctx.tr("settings.force_display.enter")
    assert not plugin._force_display and not plugin._map_overlay_visible
    for _ in range(30):
        plugin._overlay._tick()
    plugin._controls.sync_from_map()
    assert not plugin._overlay.isVisible() and not plugin._controls.isVisible()


def test_force_display_keeps_manual_filter_open_across_failed_checks(maps, monkeypatch):
    plugin, _, _ = _ready(maps, monkeypatch)
    plugin._toggle_force_display()
    plugin._overlay._tick()
    plugin._controls.manual_filter.click()
    manual = plugin._manual_overlay
    assert plugin._manual_filtering and manual.isVisible()
    assert manual.map_open and plugin._controls.isVisible()
    assert not plugin._overlay.isVisible()
    manual.earth_shifting_combo.setCurrentIndex(1)
    earth_shifting = manual.earth_shifting
    job = _job(plugin)
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=False))
    assert not plugin._current_is_full_map and manual.isVisible() and manual.map_open
    plugin._toggle_force_display()
    assert plugin._manual_filtering and not manual.isVisible()
    assert not plugin._controls.isVisible() and not manual.map_open
    assert manual.earth_shifting == earth_shifting
    plugin._toggle_force_display()
    assert manual.isVisible() and plugin._controls.isVisible()
    assert manual.earth_shifting == earth_shifting
    plugin._controls.manual_filter.click()
    assert not plugin._manual_filtering and plugin._overlay.isVisible()
    assert plugin._controls.isVisible() and not manual.isVisible()


def test_force_display_does_not_change_check_terrain_pattern_pipeline(maps, monkeypatch):
    plugin, _, submitted = _ready(maps, monkeypatch)
    plugin._last_match = 1000.0
    plugin._flag = MatchFlag.TRUE
    plugin._toggle_force_display()
    for offset in (0.0, 0.25, 0.5):
        job = _job(plugin, captured_at=1000.0 + offset)
        _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
        assert submitted == []
    job = _job(plugin, captured_at=1000.75)
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=True))
    assert plugin._current_is_full_map
    terrain = submitted.pop()
    assert terrain.stage == "terrain" and terrain.image is job.image
    _finish(plugin, terrain, MapDetectResult(img=job.image, earth_shifting=4))
    pattern = submitted.pop()
    assert pattern.stage == "4" and pattern.image is job.image
    plugin._toggle_force_display()
    assert not plugin._force_display and plugin._map_overlay_visible
    _finish(plugin, _job(plugin), MapDetectResult(img=job.image, is_full_map=False))
    assert not plugin._map_overlay_visible


def test_force_display_keeps_manually_applied_result_visible(maps, monkeypatch):
    plugin, _, submitted = _ready(maps, monkeypatch)
    plugin._toggle_force_display()
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    catalog = plugin._manual_catalog
    manual.earth_shifting_combo.setCurrentIndex(0)
    target = catalog.candidates(0, None, {})[0]
    explicit = {pos: PoiChoice(*catalog.value(target, pos)) for pos in catalog.positions(0, None)}
    manual.set_filter_state(explicit, {})
    plugin._rematch_manual_filter()
    assert not plugin._manual_filtering and not manual.isVisible()
    assert not plugin._current_is_full_map and plugin._map_overlay_visible
    job = submitted.pop()
    assert job.stage == "draw" and job.pattern_ids == (target.id,)
    images = [Image.new("RGBA", (100, 100))]
    _finish(plugin, job, MapDetectResult(overlay_images=images))
    plugin._overlay._tick()
    plugin._controls.sync_from_map()
    assert plugin._overlay.isVisible() and plugin._controls.isVisible()
    assert plugin._overlay.overlay_images == images


def test_force_display_hotkey_restores_on_reactivation_and_clears_on_reset(maps, monkeypatch):
    plugin, fakes, _ = _ready(maps, monkeypatch)
    plugin._toggle_force_display()
    assert plugin._force_display
    plugin.reset_settings()
    assert not plugin._force_display
    plugin._toggle_force_display()
    assert not plugin._force_display
    fakes.region.regions[_REGION] = QRect(0, 0, 100, 100)
    hotkeys = fakes.services.require(HotkeyApi)
    hotkeys.set_binding("map_detect.force_display", HotkeyBinding(InputDevice.KEYBOARD, ("f9",)))
    hotkeys.trigger_for_test(InputDevice.KEYBOARD, ("f9",))
    assert plugin.config.force_display.value
    plugin.on_deactivate()
    plugin.ctx.release()
    assert plugin.config.force_display.value
    plugin.on_activate()
    assert plugin._map_overlay_visible


def test_manual_boss_castle_geometry_name_menu_and_selection(maps, monkeypatch):
    plugin, _, _ = _ready(maps, monkeypatch)
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    catalog = plugin._manual_catalog
    manual.set_map_region(QRect(0, 0, 750, 750))
    manual.set_recognized_parameters(0, None)
    manual.clear_poi_choices()
    selected = QSignalSpy(manual.poiChoiceChanged)
    # Keep the menu test separate from automatic application of a unique result.
    manual.poiChoiceChanged.disconnect(plugin._on_manual_poi_choice)
    poi_size = next(iter(manual.position_buttons.values())).width()
    for kind, factor in (("boss", 1.0), ("castle", 1.2)):
        point = next(p for p in catalog.named_positions(0) if p.kind == kind)
        button = manual.named_buttons[point]
        assert not button.isHidden()
        assert button.width() == round(poi_size * factor)
        assert button.geometry().center().manhattanLength() > 0
        if kind == "boss":
            assert button.mask().contains(QPoint(button.width() // 2, button.height() // 2))
            assert not button.mask().contains(QPoint(0, 0))
        else:
            assert button.mask().isEmpty()
        button.click()
        popup = manual._popup
        values = catalog.named_options(0, None, {}, point)
        options = popup.primary.widget().findChildren(QPushButton) if kind == "boss" else popup.actions()
        assert [option.text() for option in options] == [
            catalog.named_option_label(point, value) if value else manual._tr("manual_filter.empty")
            for value in values
        ]
        if kind == "boss":
            options[0].click()
        else:
            options[0].trigger()
        assert selected[-1] == [point, PoiChoice(values[0], None)]
        assert manual._popup is None
        manual.set_filter_state({point: PoiChoice(values[0], None)}, {})
        assert button.text() == "✓"
        assert button.icon().isNull()
        QTest.mouseClick(button, Qt.MouseButton.RightButton)
        assert selected[-1] == [point, None]
        manual.clear_poi_choices()
        assert button.text() == "+"
    manual.set_recognized_parameters(4, None)
    assert all(button.isHidden() for point, button in manual.named_buttons.items() if point.kind == "castle")


def test_manual_boss_wildcard_tag_and_selection_in_both_popup_modes(maps, monkeypatch):
    plugin, _, manager, _ = maps
    monkeypatch.setattr(manager.backend, "supports_nonactivating_mouse", True)
    plugin, _, _ = _ready(maps, monkeypatch)
    catalog = ManualFilterCatalog.load("zh_CN", MMV_2_19)
    plugin._manual_catalog = catalog
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    manual.set_map_region(QRect(0, 0, 750, 750))
    manual.set_recognized_parameters(0, None)
    point = next(
        point for point in catalog.named_positions(0) if 46513 in catalog.named_options(0, None, {}, point)
    )
    wildcard = next(
        value
        for value in catalog.named_options(0, None, {}, point)
        if catalog.named_option_label(point, value, wildcard_tag="[任意]") == "M - [任意] 米兰达花"
    )
    original_options = catalog.named_options
    other_variants = set(catalog.boss_wildcard_members(wildcard)) - {46513}

    def single_variant_options(earth, nightlord, explicit, named_point):
        options = original_options(earth, nightlord, explicit, named_point)
        return [value for value in options if value not in other_variants]

    for keep_focus in (True, False):
        plugin.config.keep_game_focus.set(keep_focus)
        manual.named_buttons[point].click()
        panel = manual._popup
        assert panel.isWindow() != keep_focus
        primary = panel.primary
        assert primary.verticalScrollBar().maximum() > 0
        rows = primary.widget().findChildren(QPushButton)
        first, second, third = (row.geometry() for row in rows[:3])
        assert first.y() < second.y() < third.y()
        assert first.x() == second.x() == third.x()
        anchor = manual.named_buttons[point]
        previous_height_limit = max(anchor.y(), manual.height() - anchor.y() - anchor.height())
        bounds = manual._popup_bounds(anchor, inline=keep_focus)
        expected_height = min(
            bounds.height(), min(manual.height(), previous_height_limit + manual.height() // 10) * 3 // 2
        )
        assert primary.height() == expected_height
        assert bounds.contains(panel.geometry())
        anchor_top = anchor.y() if keep_focus else anchor.mapToGlobal(QPoint()).y()
        assert panel.y() == max(bounds.top(), min(anchor_top, bounds.bottom() + 1 - panel.height()))
        assert primary.horizontalScrollBar().maximum() == 0
        assert primary.viewport().width() >= primary.widget().layout().sizeHint().width()
        buttons = {button.text(): button for button in rows}
        group_button = buttons["M - 米兰达花..."]
        assert "[任意]" not in group_button.text()
        assert '#ffeb3b;">M - 米兰达花...</span>' in group_button.findChild(QLabel).text()
        primary.ensureWidgetVisible(group_button)
        previous_choices = dict(manual.explicit_choices)
        QTest.mouseClick(group_button, Qt.MouseButton.LeftButton)
        assert manual._popup is panel and manual.explicit_choices == previous_choices
        side = panel.side
        assert side.x() > primary.geometry().right() + 1
        center = panel.mapFromGlobal(group_button.mapToGlobal(group_button.rect().center())).y()
        side_top = max(
            bounds.top(),
            min(panel.y() + center - (side.height() - 1) // 2, bounds.bottom() + 1 - side.height()),
        )
        assert panel.y() + side.y() == side_top
        assert bounds.contains(panel.geometry())
        assert side.horizontalScrollBar().maximum() == 0
        assert side.viewport().width() >= side.widget().layout().sizeHint().width()
        variants = side.widget().findChildren(QPushButton)
        assert [button.text() for button in variants] == [
            "[任意] 米兰达花",
            *(
                catalog.boss_name(value)
                for value in catalog.boss_wildcard_members(wildcard)
                if value in catalog.named_options(0, None, {}, point)
            ),
        ]
        assert '#ffeb3b;">[任意]</span>' in variants[0].findChild(QLabel).text()
        selected = (
            variants[0] if keep_focus else next(button for button in variants if button.text() == "米兰达花")
        )
        side.ensureWidgetVisible(selected)
        QTest.mouseClick(selected, Qt.MouseButton.LeftButton)
        assert manual._popup is None
        assert manual.explicit_choices[point] == PoiChoice(wildcard if keep_focus else 46513, None)
        QTest.mouseClick(manual.named_buttons[point], Qt.MouseButton.RightButton)
        assert point not in manual.explicit_choices
        with monkeypatch.context() as patch:
            patch.setattr(catalog, "named_options", single_variant_options)
            manual.named_buttons[point].click()
            panel = manual._popup
            group_button = next(
                button
                for button in panel.primary.widget().findChildren(QPushButton)
                if button.text() == "M - 米兰达花..."
            )
            panel.primary.ensureWidgetVisible(group_button)
            QTest.mouseClick(group_button, Qt.MouseButton.LeftButton)
            assert manual._popup is None
            assert manual.explicit_choices[point] == PoiChoice(wildcard, None)
        QTest.mouseClick(manual.named_buttons[point], Qt.MouseButton.RightButton)


@pytest.mark.parametrize("map_size", [375, 750, 1125])
def test_manual_castle_controls_stack_without_overlap(maps, monkeypatch, map_size):
    from nightreign_overlay.plugins.map_detect.manual_catalog import NamedPoint

    plugin, _, _ = _ready(maps, monkeypatch)
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    manual.set_map_region(QRect(0, 0, map_size, map_size))
    manual.set_recognized_parameters(0, None)
    castle_point = next(p for p in manual.named_buttons if p.kind == "castle")
    castle = manual.named_buttons[castle_point].geometry()
    scale = manual.width() / 750
    assert castle.x() == round(castle_point.pos[0] * scale) - castle.width() // 2 - round(castle.width() / 2)
    upper = manual.named_buttons[NamedPoint("boss", (328, 409))].geometry()
    lower = manual.named_buttons[NamedPoint("boss", (355, 409))].geometry()
    poi_size = next(iter(manual.position_buttons.values())).width()
    for boss in (upper, lower):
        assert boss.width() == poi_size
        assert abs(boss.center().x() - castle.center().x()) <= 1
        assert not boss.intersects(castle)
    assert upper.y() + upper.height() == castle.y()
    assert lower.y() == castle.y() + castle.height()


@pytest.mark.parametrize("kind", ["boss", "castle", "poi"])
def test_cancel_manual_point_popup_clears_hover_without_changing_choices(maps, monkeypatch, kind):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QApplication

    plugin, _, _ = _ready(maps, monkeypatch)
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    manual.set_map_region(QRect(0, 0, 750, 750))
    manual.set_recognized_parameters(0, None)
    manual.clear_poi_choices()
    if kind == "poi":
        pos = manual.catalog.positions(0, None)[0]
        button = manual.position_buttons[pos]
    else:
        point = next(p for p in manual.catalog.named_positions(0) if p.kind == kind)
        button = manual.named_buttons[point]
    QApplication.sendEvent(button, QEvent(QEvent.Type.Enter))
    button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
    button.click()
    popup = manual._popup
    assert popup.isVisible()
    # Popup mouse capture can leave the anchor with no matching leave event.
    popup.hide()
    assert not button.underMouse()
    assert not button.isDown()
    if kind == "boss":
        assert not button._hovered
    assert not manual.explicit_choices
    manual.close_popup()


def test_keep_game_focus_uses_child_panels_and_can_be_switched_off(maps, monkeypatch):
    plugin, _, manager, _ = maps
    monkeypatch.setattr(manager.backend, "supports_nonactivating_mouse", True)
    plugin, _, submitted = _ready(maps, monkeypatch)
    assert plugin.config.keep_game_focus.value
    plugin._toggle_manual_filter()
    manual = plugin._manual_overlay
    manual.set_map_region(QRect(0, 0, 750, 750))
    assert all(window._keep_game_focus for window in (plugin._overlay, manual, plugin._controls))
    assert manual.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus

    combo = manual.earth_shifting_combo
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
    panel = manual._popup
    assert panel is not None and not panel.isWindow()
    assert panel.parentWidget() is manual
    assert panel.geometry().size() != manual.size()
    job = _job(plugin)
    _finish(plugin, job, MapDetectResult(img=job.image, is_full_map=False))
    assert manual.isVisible() and manual._popup is panel
    plugin._on_frame(FrameCaptured(solid_image(100, 100, (0, 0, 0)), 1000.0))
    assert not submitted
    choices = panel.widget().layout().itemAt(0).widget()
    assert choices.model() is combo.model()
    first, second = (choices.visualRect(combo.model().index(i, 0)) for i in range(2))
    assert first.x() == second.x() and first.y() < second.y()
    QTest.mouseClick(choices.viewport(), Qt.MouseButton.LeftButton, pos=first.center())
    assert combo.currentIndex() == 0
    assert manual._popup is None

    combo.showPopup()
    view = manual._popup.widget().layout().itemAt(0).widget()
    assert view.currentIndex().row() == 0
    QTest.mouseClick(manual, Qt.MouseButton.LeftButton, pos=QPoint(700, 700))
    assert manual._popup is None and combo.currentIndex() == 0

    manual.set_recognized_parameters(0, None)
    point = next(p for p in manual.catalog.named_positions(0) if p.kind == "boss")
    manual.named_buttons[point].click()
    assert manual._popup is not None and manual._popup.window() is manual
    panel_texts = [button.text() for button in manual._popup.primary.widget().findChildren(QPushButton)]
    assert any(text[1:4] == " - " for text in panel_texts)
    plugin.config.keep_game_focus.set(False)
    assert manual._popup is None and not combo.inline
    nightlord = manual.nightlord_combo
    nightlord.showPopup()
    assert manual._popup.isWindow()
    view = manual._popup.widget().layout().itemAt(0).widget()
    first, second = (view.visualRect(nightlord.model().index(i, 0)) for i in range(2))
    assert first.x() == second.x() and first.y() < second.y()
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=second.center())
    assert nightlord.currentIndex() == 1 and manual._popup is None
    manual.set_recognized_parameters(0, None)
    manual.named_buttons[point].click()
    assert manual._popup is not None and manual._popup.isWindow()
