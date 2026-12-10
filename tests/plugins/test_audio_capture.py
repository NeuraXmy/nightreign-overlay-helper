from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PyQt6.QtCore import QProcess
from PyQt6.QtWidgets import QWidget

from nightreign_overlay.core.config import ConfigStore
from nightreign_overlay.core.events import EventBus
from nightreign_overlay.core.i18n import Translator
from nightreign_overlay.core.notifications import DiagnosticNotice
from nightreign_overlay.core.services import ServiceRegistry
from nightreign_overlay.plugin import PluginContext
from nightreign_overlay.plugins.audio_capture import plugin as audio_capture_plugin
from nightreign_overlay.plugins.audio_capture.api import AudioCaptured
from nightreign_overlay.plugins.audio_capture.plugin import _PACKET, AudioCapturePlugin
from nightreign_overlay.plugins.day_timer.audio_detector import DayAudioDetector
from nightreign_overlay.ui.components import ConfigChoiceCard, process_picker
from tests.support.paths import PROJECT_ROOT
from tests.support.qt import delete_qobjects

_ASSET = PROJECT_ROOT / "src/nightreign_overlay/plugins/day_timer/audio_templates/reference.npz"


def test_process_capture_starts_helper_on_windows_10(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr(
        audio_capture_plugin,
        "sys",
        SimpleNamespace(platform="win32", getwindowsversion=lambda: SimpleNamespace(build=19045)),
    )
    executable = tmp_path / "NightreignAudioCapture.exe"
    executable.touch()
    monkeypatch.setattr(audio_capture_plugin, "helper_path", lambda: executable)
    starts = []
    monkeypatch.setattr(QProcess, "start", lambda _self, program, args: starts.append((program, args)))
    ctx = PluginContext(
        "audio_capture",
        tmp_path,
        ConfigStore(tmp_path / "settings.yaml"),
        Translator("zh_CN"),
        ServiceRegistry(),
        EventBus(),
    )
    plugin = AudioCapturePlugin(ctx)
    plugin.on_load()
    try:
        plugin.config.mode.set("process")
        plugin.config.process.set("nightreign.exe")
        plugin.on_activate()
        plugin.acquire_stream("test")
        assert starts == [(str(executable), [str(os.getpid()), "--process", "nightreign.exe"])]
    finally:
        plugin.on_deactivate()
        ctx.release()
        delete_qobjects(plugin)


def test_invalid_pcm_notifies_once_and_retries(tmp_path, monkeypatch, qapp, caplog):
    events = EventBus()
    notices = []
    events.subscribe(DiagnosticNotice, notices.append)
    translator = Translator("zh_CN")
    translator.load_dir("audio_capture", Path(audio_capture_plugin.__file__).parent / "i18n")
    ctx = PluginContext(
        "audio_capture",
        tmp_path,
        ConfigStore(tmp_path / "settings.yaml"),
        translator,
        ServiceRegistry(),
        events,
    )
    plugin = AudioCapturePlugin(ctx)
    plugin.on_load()
    delivered = []
    events.subscribe(AudioCaptured, delivered.append)
    try:
        plugin.on_activate()
        plugin._owners.add("test")
        packet = _PACKET.pack(10_000_000, 1, 0) + np.full(2, np.nan, dtype="<f4").tobytes()
        for _ in range(2):
            helper = QProcess(plugin)
            plugin._helper = helper
            monkeypatch.setattr(helper, "readAllStandardOutput", lambda: packet)
            plugin._receive_pcm(helper)
            assert plugin._retry.isActive()
            assert plugin._helper is None
        assert len(notices) == 1
        assert "音频采集失败" in notices[0].content
        assert not delivered
        assert "Could not process captured PCM" in caplog.text
    finally:
        plugin.on_deactivate()
        ctx.release()
        delete_qobjects(plugin)


def test_collection_switch_suppresses_diagnostics_and_resumes_existing_owner(tmp_path, monkeypatch, qapp):
    events = EventBus()
    notices = []
    events.subscribe(DiagnosticNotice, notices.append)
    monkeypatch.setattr(audio_capture_plugin, "sys", SimpleNamespace(platform="unsupported"))
    ctx = PluginContext(
        "audio_capture",
        tmp_path,
        ConfigStore(tmp_path / "settings.yaml"),
        Translator("zh_CN"),
        ServiceRegistry(),
        events,
    )
    plugin = AudioCapturePlugin(ctx)
    plugin.on_load()
    try:
        plugin.config.collection_enabled.set(False)
        plugin.on_activate()
        plugin.acquire_stream("test")
        assert plugin.preview() == ("inactive", ()) and not notices
        plugin.config.collection_enabled.set(True)
        assert plugin.preview() == ("unsupported", ()) and len(notices) == 1
        plugin._retry.start(1000)
        plugin.config.collection_enabled.set(False)
        assert not plugin._retry.isActive() and not notices[0].is_current()
        plugin.acquire_stream("preview-other")
        assert plugin.preview() == ("inactive", ()) and len(notices) == 1
        plugin.config.collection_enabled.set(True)
        assert len(notices) == 2 and notices[1].is_current()
    finally:
        plugin.on_deactivate()
        ctx.release()
        delete_qobjects(plugin)


def test_settings_selects_audio_process_from_the_shared_picker(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr(audio_capture_plugin, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(process_picker, "sys", SimpleNamespace(platform="win32"))

    def list_windows(*, resolve_hosted_apps):
        assert resolve_hosted_apps
        return [("Media Player", "Microsoft.Media.Player.exe")]

    monkeypatch.setattr(process_picker, "list_windows_win32", list_windows)
    translator = Translator("zh_CN")
    translator.load_dir("audio_capture", Path(audio_capture_plugin.__file__).parent / "i18n")
    ctx = PluginContext(
        "audio_capture",
        tmp_path,
        ConfigStore(tmp_path / "settings.yaml"),
        translator,
        ServiceRegistry(),
        EventBus(),
    )
    plugin = AudioCapturePlugin(ctx)
    plugin.on_load()
    parent = QWidget()
    panel = plugin.create_settings_widget(parent)
    process = panel.findChild(process_picker.ProcessSettingCard)
    mode = panel.findChild(ConfigChoiceCard).comboBox

    def select_process(dialog):
        initial = dialog.selected_process()
        assert initial == plugin.config.process.value
        dialog.listWidget.setCurrentRow(0 if initial else 1)
        return 1

    monkeypatch.setattr(process_picker.ProcessPickerDialog, "exec", select_process)
    try:
        assert [mode.itemText(index) for index in range(mode.count())] == ["采集特定进程", "采集特定设备"]
        assert not process.contentLabel.text()
        assert process.button.text() == "自动检测"
        process.button.click()
        assert plugin.config.process.value == "Microsoft.Media.Player.exe"
        assert process.button.text() == "当前：Microsoft.Media.Player.exe"
        process.button.click()
        assert plugin.config.process.value == ""
        assert process.button.text() == "自动检测"
        mode.setCurrentIndex(1)
        assert not process.isEnabled()
    finally:
        delete_qobjects(parent, plugin)


def test_pcm_packets_are_coalesced_and_discontinuities_break_stream(tmp_path, monkeypatch, qapp):
    events = EventBus()
    ctx = PluginContext(
        "audio_capture",
        Path(),
        ConfigStore(tmp_path / "settings.yaml"),
        Translator("zh_CN"),
        ServiceRegistry(),
        events,
    )
    plugin = AudioCapturePlugin(ctx)
    plugin.on_load()
    helper = QProcess()
    plugin._helper = helper
    delivered = []
    events.subscribe(AudioCaptured, delivered.append)
    pcm = np.ones((480, 2), np.float32)
    packet = _PACKET.pack(10_000_000, 480, 0) + pcm.tobytes()
    next_packet = _PACKET.pack(10_100_000, 480, 0) + pcm.tobytes()
    gap = _PACKET.pack(20_000_000, 480, 1) + pcm.tobytes()
    pieces = iter((packet[:17], packet[17:] + next_packet + gap))
    monkeypatch.setattr(helper, "readAllStandardOutput", lambda: next(pieces))
    plugin._read_pcm(helper)
    assert not delivered
    plugin._read_pcm(helper)
    assert [(len(item.samples), item.stream_id) for item in delivered] == [(960, 0), (480, 1)]
    assert [item.captured_at for item in delivered] == [1.0, 2.0]
    assert not delivered[0].samples.flags.writeable
    plugin._helper = None
    delete_qobjects(helper, plugin)


@pytest.mark.parametrize("length", [125, 250, 400])
def test_streaming_bell_matches_across_packets_and_resets_on_source_change(length):
    engine = DayAudioDetector(_ASSET, length)
    with np.load(_ASSET) as data:
        template = data["bell"][300 : 300 + engine._size]

    # Exercise the detector with uneven 48 kHz packets. Invert the pre-emphasis on a
    # 12 kHz signal aligned to a 3 kHz reference to produce the matching raw PCM.
    padded = np.pad(template, (1150, 2000))
    target_at = 30 + 1150 / 3000
    filtered = np.repeat(padded, 4)
    raw = filtered.copy()
    for i in range(1, len(raw)):
        raw[i] += 0.85 * raw[i - 1]
    mono = np.repeat(raw, 4)
    stereo = np.stack((mono, mono), axis=1)

    def packets(stream_id):
        for begin in range(0, len(stereo), 3719):
            yield AudioCaptured(stereo[begin : begin + 3719], 30 + begin / 48000, stream_id)

    hits = [hit for event in packets(10) for hit in engine.feed(event, 0.95)]
    assert len(hits) == 1
    assert hits[0].day is None
    assert hits[0].captured_at == pytest.approx(target_at, abs=1 / 3000)
    hits = [hit for event in packets(11) for hit in engine.feed(event, 0.95)]
    assert len(hits) == 1
