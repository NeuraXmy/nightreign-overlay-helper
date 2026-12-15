"""Main-window diagnostic alerts retain the time of hidden-window failures."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from qfluentwidgets import InfoBarPosition

from nightreign_overlay.app import Application
from nightreign_overlay.core.notifications import DiagnosticNotice
from nightreign_overlay.plugins.steam_recovery.api import RecoveryStopped
from nightreign_overlay.ui.components.notifications import DiagnosticNotices


def test_hidden_alerts_appear_together_with_their_ages(qapp, monkeypatch):
    window = SimpleNamespace(is_present=False)
    notices = DiagnosticNotices(window, clock=lambda: 180)
    monkeypatch.setattr(
        "nightreign_overlay.ui.components.notifications.tr",
        lambda key, **values: f"{values['count']} min ago" if "count" in values else key,
    )
    with patch("nightreign_overlay.ui.components.notifications.InfoBar.error") as show:
        notices.add(DiagnosticNotice("Time", "Connection reset", occurred_at=60))
        notices.add(DiagnosticNotice("Time", "Connection reset", occurred_at=120))
        notices.add(DiagnosticNotice("Comment", "Page timed out", occurred_at=120))
        notices.show_pending(False)
        show.assert_not_called()
        window.is_present = True
        notices.show_pending(True)
        notices.show_pending(True)
        show.assert_called_once()
        assert show.call_args.kwargs["position"] == InfoBarPosition.TOP_RIGHT
        assert show.call_args.kwargs["duration"] == -1
        assert show.call_args.kwargs["content"].splitlines() == [
            "2 min ago · Time · Connection reset",
            "1 min ago · Comment · Page timed out",
        ]


def test_visible_alert_shows_at_once_and_omits_age(qapp):
    notices = DiagnosticNotices(SimpleNamespace(is_present=True))
    with patch("nightreign_overlay.ui.components.notifications.InfoBar.error") as show:
        notices.add(DiagnosticNotice("Time", "Connection reset"))
        assert show.call_args.kwargs["content"] == "Connection reset"
        notices.add(DiagnosticNotice("Time", "Connection reset"))
        show.assert_called_once()


def test_hidden_crash_alert_is_marked_only_when_shown(qapp):
    window = SimpleNamespace(is_present=False)
    notices = DiagnosticNotices(window)
    mark_shown = Mock()
    with patch("nightreign_overlay.ui.components.notifications.InfoBar.error") as show:
        notices.add(DiagnosticNotice("Crash", "Access violation", persistent=True, on_shown=mark_shown))
        mark_shown.assert_not_called()
        window.is_present = True
        notices.show_pending(True)
        notices.show_pending(True)
        assert show.call_args.kwargs["position"] == InfoBarPosition.TOP_RIGHT
        assert show.call_args.kwargs["duration"] == -1
        mark_shown.assert_called_once_with()


def test_stale_capture_alert_is_discarded_before_display(qapp):
    window = SimpleNamespace(is_present=False)
    notices = DiagnosticNotices(window)
    enabled = True
    notices.add(DiagnosticNotice("Audio", "Unsupported", is_current=lambda: enabled))
    enabled = False
    window.is_present = True
    with patch("nightreign_overlay.ui.components.notifications.InfoBar.error") as show:
        notices.show_pending(True)
        show.assert_not_called()


def test_same_recovery_target_only_alerts_once(qapp):
    window = SimpleNamespace(is_present=True)
    owner = SimpleNamespace(_recovery_stop_seen=set(), notices=DiagnosticNotices(window))
    with patch("nightreign_overlay.ui.components.notifications.InfoBar.error") as show:
        Application._on_recovery_stopped(owner, RecoveryStopped("a" * 32, "76561198049468923"))
        Application._on_recovery_stopped(owner, RecoveryStopped("b" * 32, "76561198049468923"))
        show.assert_called_once()
        assert show.call_args.kwargs["duration"] == -1


def test_pending_alerts_are_discarded_on_shutdown(qapp):
    window = SimpleNamespace(is_present=False)
    notices = DiagnosticNotices(window)
    notices.add(DiagnosticNotice("Time", "Connection reset"))
    notices.stop()
    window.is_present = True
    with patch("nightreign_overlay.ui.components.notifications.InfoBar.error") as show:
        notices.show_pending(True)
        notices.add(DiagnosticNotice("Time", "Connection reset"))
        show.assert_not_called()
