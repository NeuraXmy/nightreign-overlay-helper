"""Capture backend regression tests without Windows or desktop permissions."""

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEventLoop, QPoint, QThread, QTimer
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QWidget

from nightreign_overlay.core.config import ConfigStore
from nightreign_overlay.core.events import EventBus
from nightreign_overlay.core.game_window import ForegroundPolicy
from nightreign_overlay.core.i18n import Translator
from nightreign_overlay.core.services import ServiceRegistry
from nightreign_overlay.plugin.context import PluginContext
from nightreign_overlay.plugins.capture import plugin as capture
from nightreign_overlay.plugins.capture.config import CaptureConfig
from nightreign_overlay.plugins.capture.win32 import SCREENCAP_METHOD_MASKS, Manager


def _request(plugin: capture.CapturePlugin):
    result = []
    loop = QEventLoop()

    def done(frame):
        result.append(frame)
        loop.quit()

    plugin.request_frame(done)
    QTimer.singleShot(1000, loop.quit)
    loop.exec()
    assert result, "capture request timed out"
    return result[0]


@pytest.fixture
def plugin(store, tmp_path, monkeypatch):
    services = ServiceRegistry()
    services.register(ForegroundPolicy, SimpleNamespace(detection_allowed=True))
    plugin = capture.CapturePlugin(
        PluginContext("capture", tmp_path, store, Translator("zh_CN"), services, EventBus())
    )
    plugin.on_load()
    monkeypatch.setattr(capture, "sys", SimpleNamespace(platform="win32"))
    yield plugin
    plugin.on_deactivate()


def _stub_backend(image, closed):
    return lambda *args, **kwargs: SimpleNamespace(
        connect=lambda: None,
        selected_method="test",
        grab=lambda: image,
        close=lambda: closed.append(True),
    )


def test_auto_prefers_maa_on_windows(tmp_path, monkeypatch):
    image = QImage(2, 2, QImage.Format.Format_RGB32)
    image.fill(0xFF112233)
    monkeypatch.setattr(capture, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        capture,
        "_MaaCapture",
        lambda *_args, **_kwargs: SimpleNamespace(
            connect=lambda: None, selected_method="auto", grab=lambda: image, close=lambda: None
        ),
    )
    monkeypatch.setattr(capture, "_MssCapture", lambda: pytest.fail("mss must be fallback on Windows"))
    backend = capture._AutoCapture(tmp_path, "", SimpleNamespace(info=lambda *_args, **_kwargs: None))
    assert backend.grab() is image
    backend.close()


def test_auto_propagates_maa_backend_errors_to_the_capture_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        capture, "_MaaCapture", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("unavailable"))
    )
    monkeypatch.setattr(capture, "_MssCapture", lambda: pytest.fail("auto must not use mss"))
    backend = capture._AutoCapture(tmp_path, "", SimpleNamespace(info=lambda *_args, **_kwargs: None))
    with pytest.raises(RuntimeError, match="unavailable"):
        backend.grab()
    backend.close()


def test_selected_mode_uses_dll_and_switch_releases_backend(plugin, monkeypatch):
    closed = []
    image = QImage(2, 2, QImage.Format.Format_RGB32)
    image.fill(0xFF112233)
    monkeypatch.setattr(capture, "_MaaCapture", _stub_backend(image, closed))
    plugin.on_activate()
    plugin.config.mode.set("framepool")
    callback_thread = []
    result = []
    loop = QEventLoop()

    def done(frame):
        result.append(frame)
        callback_thread.append(QThread.currentThread())
        loop.quit()

    plugin.request_frame(done)
    QTimer.singleShot(1000, loop.quit)
    loop.exec()
    assert result[0].image.pixelColor(0, 0).name() == "#112233"
    assert callback_thread == [QThread.currentThread()]  # Results are delivered on the GUI thread.
    plugin.config.mode.set("dxgi_desktop_dup_window")
    QTimer.singleShot(100, loop.quit)
    loop.exec()
    assert closed == [True] and plugin.latest_frame is None
    assert plugin._worker is not None  # Switching does not run native connect until a frame is needed.


@pytest.mark.parametrize("mode", ["dxgi_desktop_dup_window", "screendc"])
def test_foreground_activation_switch_reopens_same_method(plugin, store, monkeypatch, mode):
    plugin.ctx.services.register(capture.HotkeyApi, SimpleNamespace(binding=lambda _action, default: default))
    received = []
    closed = []
    image = QImage(2, 2, QImage.Format.Format_RGB32)
    image.fill(0xFF112233)

    def open_backend(path, mode, process, *, allow_foreground_activation):
        received.append((mode, allow_foreground_activation))
        return _stub_backend(image, closed)()

    monkeypatch.setattr(capture, "_MaaCapture", open_backend)
    plugin.config.mode.set(mode)
    parent = QWidget()
    panel = plugin.create_settings_widget(parent)
    card = next(
        card
        for card in panel.findChildren(capture.ConfigSwitchCard)
        if card.item is plugin.config.allow_foreground_activation
    )
    assert card.switchButton.isChecked()
    assert _request(plugin).image is image

    card.switchButton.setChecked(False)
    assert plugin.latest_frame is None
    assert plugin.config.allow_foreground_activation.value is False
    store.flush()
    reloaded = ConfigStore(store.path).bind(CaptureConfig, plugin.config.namespace)
    assert reloaded.allow_foreground_activation.value is False
    assert _request(plugin).image is image
    assert received == [(mode, True), (mode, False)]
    assert closed == [True]

    card.switchButton.setChecked(True)
    assert _request(plugin).image is image
    assert received[-1] == (mode, True)
    assert closed == [True, True]


def test_selected_mss_mode_uses_mss_backend(plugin, monkeypatch):
    image = QImage(2, 2, QImage.Format.Format_RGB32)
    image.fill(0xFF112233)
    opened = []

    def make_mss():
        opened.append(True)
        return SimpleNamespace(grab=lambda: image, close=lambda: None)

    monkeypatch.setattr(capture, "_MssCapture", make_mss)
    plugin.on_activate()
    plugin.config.mode.set("mss")
    frame = _request(plugin)
    assert frame is not None
    assert frame.image.pixelColor(0, 0).name() == "#112233"
    assert opened == [True]


def test_worker_publishes_owned_image_without_a_second_copy(plugin, monkeypatch):
    old_image = QImage(2, 2, QImage.Format.Format_RGB32)
    old_image.fill(0xFF112233)
    old_image.setOffset(QPoint(-2, 5))
    new_image = QImage(2, 2, QImage.Format.Format_RGB32)
    new_image.fill(0xFF445566)
    images = iter((old_image, new_image))
    monkeypatch.setattr(capture._CaptureWorker, "_grab", lambda *_: next(images))

    old_frame = _request(plugin)
    assert old_frame.image is old_image
    assert _request(plugin).image is new_image
    plugin.on_deactivate()
    assert old_frame.image.offset() == QPoint(-2, 5)
    assert old_frame.image.pixelColor(0, 0).name() == "#112233"


def test_capture_test_pauses_requests_without_publishing_test_frames(plugin, monkeypatch):
    monkeypatch.setattr(plugin, "_ensure_worker", lambda: pytest.fail("test must pause production capture"))
    plugin._set_capture_testing(True)
    assert _request(plugin) is None
    assert plugin.latest_frame is None
    plugin._set_capture_testing(False)


def test_collection_switch_pauses_stream_and_resumes_existing_owner(plugin, monkeypatch):
    image = QImage(2, 2, QImage.Format.Format_RGB32)
    image.fill(0xFF112233)
    monkeypatch.setattr(capture, "_MaaCapture", _stub_backend(image, []))
    plugin.config.mode.set("gdi")
    plugin.acquire_stream("test")
    assert _request(plugin) is not None
    generation = plugin._generation
    stale = plugin.latest_frame
    plugin.config.collection_enabled.set(False)
    assert not plugin._timer.isActive()
    assert plugin.latest_frame is None
    plugin._on_grabbed(0, generation, stale)
    assert plugin.capture_status == "inactive" and plugin.latest_frame is None
    assert _request(plugin) is None

    plugin.config.collection_enabled.set(True)
    assert plugin._timer.isActive()
    assert _request(plugin) is not None
    assert plugin.capture_status == "running"


def test_capture_status_tracks_maa_success_and_stream_release(plugin, monkeypatch):
    image = QImage(2, 2, QImage.Format.Format_RGB32)
    image.fill(0xFF112233)
    monkeypatch.setattr(capture, "_MaaCapture", _stub_backend(image, []))
    plugin.on_activate()
    plugin.config.mode.set("gdi")

    loop = QEventLoop()
    plugin.statusChanged.connect(lambda status: loop.quit() if status == "running" else None)
    plugin.acquire_stream("test")
    assert plugin.capture_status == "waiting"
    QTimer.singleShot(1000, loop.quit)
    loop.exec()
    assert plugin.capture_status == "running"
    assert plugin.capture_method == "test"

    plugin.release_stream("test")
    assert plugin.capture_status == "inactive"
    assert plugin.capture_method is None


def test_mss_capture_status_only_tracks_stream_enabled(plugin):
    plugin.on_activate()
    plugin.config.mode.set("mss")
    plugin.acquire_stream("test")
    assert plugin.capture_status == "running"
    assert plugin.capture_method == "mss"
    plugin.release_stream("test")
    assert plugin.capture_status == "inactive"


def test_fixed_method_returns_to_waiting_when_game_frames_stop(plugin):
    plugin.config.mode.set("gdi")
    plugin._stream_owners["test"] = 1
    plugin._set_capture_status("running", "GDI")
    plugin._on_grabbed(0, plugin._generation, None)
    assert plugin.capture_status == "waiting"
    assert plugin.capture_method is None


def test_backend_lifecycle_is_confined_to_capture_thread(plugin, monkeypatch):
    main_thread = threading.get_ident()
    calls = []
    image = QImage(2, 2, QImage.Format.Format_RGB32)

    class Backend:
        def __init__(self):
            calls.append(("open", threading.get_ident()))

        def connect(self):
            pass

        selected_method = "test"

        def grab(self):
            calls.append(("grab", threading.get_ident()))
            return image

        def close(self):
            calls.append(("close", threading.get_ident()))

    monkeypatch.setattr(capture, "_MaaCapture", lambda *args, **kwargs: Backend())
    plugin.config.mode.set("dxgi_desktop_dup_window")
    assert _request(plugin) is not None
    plugin.on_deactivate()
    assert [name for name, _ident in calls] == ["open", "grab", "close"]
    assert len({ident for _name, ident in calls}) == 1
    assert calls[0][1] != main_thread


def test_mode_switch_discards_an_in_flight_old_generation(plugin, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    image = QImage(2, 2, QImage.Format.Format_RGB32)

    class Backend:
        def connect(self):
            pass

        selected_method = "test"

        def grab(self):
            started.set()
            assert release.wait(1)
            return image

        def close(self):
            pass

    monkeypatch.setattr(capture, "_MaaCapture", lambda *args, **kwargs: Backend())
    plugin.config.mode.set("dxgi_desktop_dup_window")
    result = []
    loop = QEventLoop()
    plugin.request_frame(lambda frame: (result.append(frame), loop.quit()))
    assert started.wait(1)
    plugin.config.mode.set("framepool")
    release.set()
    QTimer.singleShot(1000, loop.quit)
    loop.exec()
    assert result == [None]
    assert plugin.latest_frame is None


def test_result_is_discarded_if_detection_becomes_disallowed(plugin, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    image = QImage(2, 2, QImage.Format.Format_RGB32)

    class Backend:
        def connect(self):
            pass

        selected_method = "test"

        def grab(self):
            started.set()
            assert release.wait(1)
            return image

        def close(self):
            pass

    monkeypatch.setattr(capture, "_MaaCapture", lambda *args, **kwargs: Backend())
    plugin.config.mode.set("dxgi_desktop_dup_window")
    result = []
    loop = QEventLoop()
    plugin.request_frame(lambda frame: (result.append(frame), loop.quit()))
    assert started.wait(1)
    plugin.ctx.services.require(ForegroundPolicy).detection_allowed = False
    release.set()
    QTimer.singleShot(1000, loop.quit)
    loop.exec()
    assert result == [None]
    assert plugin.latest_frame is None


def test_failure_retries_selected_backend_without_desktop_fallback(plugin, monkeypatch):
    attempts = []
    clock = [0.0]
    monkeypatch.setattr(capture, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def unavailable(*args, **kwargs):
        attempts.append((args, kwargs))
        raise RuntimeError("Game not started")

    monkeypatch.setattr(capture, "_MaaCapture", unavailable)
    plugin.config.mode.set("framepool")
    assert _request(plugin) is None
    assert _request(plugin) is None
    assert len(attempts) == 1
    clock[0] = 1.0
    assert _request(plugin) is None
    assert len(attempts) == 2


@pytest.mark.parametrize(
    "mode,mask",
    [
        ("auto", 2**64 - 1),
        ("foreground", 40),
        ("background", 18),
        ("gdi", 1),
        ("dxgi_desktop_dup_window", 8),
        ("screendc", 32),
    ],
)
@pytest.mark.parametrize("allow_foreground_activation", [True, False])
def test_dll_receives_only_requested_methods(tmp_path, monkeypatch, mode, mask, allow_foreground_activation):
    from nightreign_overlay.plugins.capture import win32

    (tmp_path / "native").mkdir()
    (tmp_path / "native" / "MaaWin32Screencap.dll").touch()
    calls = []

    class FakeManager:
        METHOD_FOREGROUND = Manager.METHOD_FOREGROUND
        METHOD_BACKGROUND = Manager.METHOD_BACKGROUND

        def __init__(self, path, hwnd, methods, *, allow_foreground_activation):
            calls.append((hwnd, methods, allow_foreground_activation))

        def connect(self):
            return True

        def selected_unit_name(self):
            return "test-method"

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(win32, "Manager", FakeManager)
    monkeypatch.setattr(win32, "_is_game_window", lambda hwnd: hwnd == 123)

    def find_game_window(title, accept):
        assert title == "ELDEN RING NIGHTREIGN"
        # A browser window can have the game name in its title, but the process check rejects it.
        matching_windows = [122, 123]
        return next((hwnd for hwnd in matching_windows if accept(hwnd)), None)

    monkeypatch.setattr(win32, "find_window_by_title", find_game_window)
    backend = capture._MaaCapture(tmp_path, mode, allow_foreground_activation=allow_foreground_activation)
    backend.connect()
    assert calls == [(123, mask, allow_foreground_activation)]
    assert backend.selected_method == "test-method"
    backend.close()
    assert calls[-1] == "closed"


@pytest.mark.skipif(sys.platform != "win32", reason="requires the bundled Windows DLL")
@pytest.mark.parametrize("mode", ["dxgi_desktop_dup_window", "screendc"])
def test_bundled_dll_can_disable_foreground_activation(mode):
    # Exercise the exported constructor without grabbing pixels or touching a real window.
    dll_dir = Path(capture.__file__).parent / "native"
    manager = Manager(dll_dir, 0, SCREENCAP_METHOD_MASKS[mode], allow_foreground_activation=False)
    manager.close()


def test_pinned_capture_process_resolves_hwnd_by_process(tmp_path, monkeypatch):
    from nightreign_overlay.plugins.capture import win32

    (tmp_path / "native").mkdir()
    (tmp_path / "native" / "MaaWin32Screencap.dll").touch()
    calls = []

    class FakeManager:
        def __init__(self, path, hwnd, methods, *, allow_foreground_activation):
            calls.append((hwnd, methods))

        def connect(self):
            return True

        def selected_unit_name(self):
            return "gdi"

        def close(self):
            pass

    monkeypatch.setattr(win32, "Manager", FakeManager)
    monkeypatch.setattr(win32, "find_hwnd_by_process", lambda _name: 777)

    def forbidden(title):
        pytest.fail("A pinned capture process must not fall back to title lookup")

    monkeypatch.setattr(win32, "find_window_by_title", forbidden)
    backend = capture._MaaCapture(tmp_path, "gdi", process="RemotePlay.exe")
    backend.connect()
    assert calls == [(777, win32.SCREENCAP_METHOD_MASKS["gdi"])]
    backend.close()


def test_repeated_capture_failures_are_throttled_and_recovery_is_logged(qapp, monkeypatch, caplog):
    import logging

    from nightreign_overlay.plugins.capture import plugin as capture

    clock = [0.0]
    monkeypatch.setattr(capture.time, "monotonic", lambda: clock[0])
    worker = capture._CaptureWorker(Path(), logging.getLogger("test.capture.retries"))
    frames = []
    worker.grabbed.connect(lambda *_args: frames.append(_args[-1]))

    def fail(mode, process, allow_foreground_activation):
        raise RuntimeError("game window not found")

    monkeypatch.setattr(worker, "_grab", fail)
    with caplog.at_level(logging.INFO):
        for index in range(100):
            worker.grab(index, 0, "background", "", False, True)
        assert sum("Capture failed" in message for message in caplog.messages) == 1
        clock[0] = 61
        worker.grab(100, 0, "background", "", False, True)
        assert sum("Capture failed" in message for message in caplog.messages) == 1
        image = QImage(2, 2, QImage.Format.Format_RGB32)
        image.fill(0)
        monkeypatch.setattr(worker, "_grab", lambda *_args: image)
        clock[0] = 62
        worker.grab(101, 0, "background", "", False, True)
        assert frames[-1] is not None
        assert "Capture recovered in background mode after 2 failures" in caplog.messages
        monkeypatch.setattr(worker, "_grab", fail)
        worker.grab(102, 0, "background", "", False, True)
        assert sum("Capture failed" in message for message in caplog.messages) == 2


def test_missing_window_logs_debug_once_and_backs_off_until_recovery(qapp, monkeypatch, caplog):
    import logging

    clock = [0.0]
    monkeypatch.setattr(capture.time, "monotonic", lambda: clock[0])
    worker = capture._CaptureWorker(Path(), logging.getLogger("test.capture.waiting"))
    attempts, frames = [], []
    worker.grabbed.connect(lambda *_args: frames.append(_args[-1]))

    def unavailable(mode, process, allow_foreground_activation):
        attempts.append(clock[0])
        raise capture._CaptureWindowUnavailableError("Game window not found")

    monkeypatch.setattr(worker, "_grab", unavailable)
    with caplog.at_level(logging.DEBUG, logger=worker._log.name):
        for tick in range(241):
            clock[0] = tick / 4
            worker.grab(tick, 0, "dxgi_desktop_dup", "", False, True)
        assert attempts == [0, *range(1, 60, 2)]
        assert len(frames) == 241 and all(frame is None for frame in frames)
        assert len(caplog.records) == 1
        assert caplog.records[0].levelno == logging.DEBUG
        assert caplog.records[0].exc_info is None
        image = QImage(2, 2, QImage.Format.Format_RGB32)
        image.fill(0)
        monkeypatch.setattr(worker, "_grab", lambda *_args: image)
        clock[0] = 62
        worker.grab(241, 0, "dxgi_desktop_dup", "", False, True)
        assert frames[-1] is not None
        monkeypatch.setattr(worker, "_grab", unavailable)
        worker.grab(242, 0, "dxgi_desktop_dup", "", False, True)
        assert worker._retry_at == 63  # A new waiting episode starts at one second again.
        assert sum(record.levelno == logging.DEBUG for record in caplog.records) == 2
    worker.close()


@pytest.mark.parametrize("change", ["mode", "process", "foreground_activation", "close"])
def test_capture_retry_wait_is_reset_when_target_changes(qapp, monkeypatch, change):
    import logging

    monkeypatch.setattr(capture.time, "monotonic", lambda: 0.0)
    worker = capture._CaptureWorker(Path(), logging.getLogger("test.capture.reset"))
    attempts = []

    def unavailable(mode, process, allow_foreground_activation):
        attempts.append((mode, process))
        raise capture._CaptureWindowUnavailableError("No window")

    monkeypatch.setattr(worker, "_grab", unavailable)
    worker.grab(0, 0, "framepool", "", False, True)
    worker.grab(1, 0, "framepool", "", False, True)
    assert len(attempts) == 1
    if change == "close":
        worker.close()
    worker.grab(
        2,
        0,
        "mss" if change == "mode" else "framepool",
        "other.exe" if change == "process" else "",
        False,
        change != "foreground_activation",
    )
    assert len(attempts) == 2
    worker.close()


@pytest.mark.parametrize("process", ["", "RemotePlay.exe"])
def test_absent_game_or_pinned_process_is_expected_waiting(tmp_path, monkeypatch, process):
    from nightreign_overlay.plugins.capture import win32

    (tmp_path / "native").mkdir()
    (tmp_path / "native" / "MaaWin32Screencap.dll").touch()
    monkeypatch.setattr(win32, "find_window_by_title", lambda *args, **kwargs: None)
    monkeypatch.setattr(win32, "find_hwnd_by_process", lambda *args: None)
    backend = capture._MaaCapture(tmp_path, "dxgi_desktop_dup", process)
    with pytest.raises(capture._CaptureWindowUnavailableError):
        backend.connect()
    backend.close()


@pytest.mark.parametrize("exists", [False, True])
def test_window_teardown_enters_waiting_but_other_geometry_errors_propagate(tmp_path, monkeypatch, exists):
    from nightreign_overlay.plugins.capture import win32

    def invalid_geometry(hwnd):
        raise OSError("GetClientRect failed")

    backend = capture._MaaCapture(tmp_path, "dxgi_desktop_dup")
    backend._hwnd = 123
    monkeypatch.setattr(win32, "client_geometry", invalid_geometry)
    monkeypatch.setattr(win32, "window_exists", lambda hwnd: exists)
    expected = OSError if exists else capture._CaptureWindowUnavailableError
    with pytest.raises(expected):
        backend._geometry()
