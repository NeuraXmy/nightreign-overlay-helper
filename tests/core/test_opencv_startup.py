"""Process-wide OpenCV limits are applied before application workers start."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from nightreign_overlay import app
from nightreign_overlay.__main__ import parse_args


@pytest.mark.parametrize("initial", [1, 4, 8, 9, 24])
def test_opencv_limit_never_increases_initial_parallelism(monkeypatch, initial):
    cv = Mock()
    cv.getNumThreads.side_effect = [initial, min(initial, 8)]
    monkeypatch.setattr(app, "cv2", cv)
    app._configure_opencv_threads()
    if initial > 8:
        cv.setNumThreads.assert_called_once_with(8)
    else:
        cv.setNumThreads.assert_not_called()


def test_primary_instance_caps_opencv_before_constructing_plugins(monkeypatch):
    calls = []
    qt = SimpleNamespace(
        setApplicationName=lambda _: None,
        setApplicationVersion=lambda _: None,
        setOrganizationName=lambda _: None,
        setWindowIcon=lambda _: None,
        setQuitOnLastWindowClosed=lambda _: None,
        exec=lambda: 0,
    )
    monkeypatch.setattr(app, "QGuiApplication", Mock())
    monkeypatch.setattr(app, "QApplication", lambda _: qt)
    monkeypatch.setattr(app, "app_icon", lambda: None)
    monkeypatch.setattr(app, "configure_taskbar_identity", lambda: None)
    monkeypatch.setattr(app, "SingleInstance", lambda _: SimpleNamespace(acquire=lambda: True))
    monkeypatch.setattr(app, "_configure_opencv_threads", lambda: calls.append("cap"))

    def construct(*_):
        calls.append("construct")
        return SimpleNamespace(start=lambda: calls.append("start"))

    monkeypatch.setattr(app, "Application", construct)
    assert app.run(["helper.exe"], parse_args([])) == 0
    assert calls == ["cap", "construct", "start"]


@pytest.mark.parametrize(
    "efficiency_only,expected_cap",
    [(True, 2), (False, 4)],
)
def test_opencv_runtime_cap_matches_cpu_scheduling_mode(monkeypatch, efficiency_only, expected_cap):
    assert app._opencv_thread_cap(efficiency_only) == expected_cap
    cv = Mock()
    cv.getNumThreads.side_effect = [8, expected_cap]
    monkeypatch.setattr(app, "cv2", cv)
    app._configure_opencv_threads(expected_cap)
    cv.setNumThreads.assert_called_once_with(expected_cap)
