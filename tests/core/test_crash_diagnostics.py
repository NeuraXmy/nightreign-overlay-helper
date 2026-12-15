"""Fatal traceback retention and filtered Windows Event Log evidence."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nightreign_overlay.core import crash_diagnostics as crashes


def test_normal_exit_leaves_no_fatal_log_and_prunes_old_reports(tmp_path: Path) -> None:
    for day in range(1, 12):
        (tmp_path / f"python-fatal-202611{day:02d}-321.log").write_bytes(b"previous evidence")
    other = tmp_path / "other.log"
    other.touch()

    with crashes.record_fatal_tracebacks(tmp_path):
        files = sorted(tmp_path.glob(crashes.FATAL_LOG_PATTERN))
        assert len(files) == 10
        assert sum(file.stat().st_size == 0 for file in files) == 1
    assert len(list(tmp_path.glob(crashes.FATAL_LOG_PATTERN))) == 9
    assert other.is_file()


def test_fatal_signal_leaves_traceback_for_the_next_session(tmp_path: Path) -> None:
    run = """
import os
import sys
from pathlib import Path
from nightreign_overlay.core.crash_diagnostics import record_fatal_tracebacks

if sys.platform == "win32":
    import ctypes
    ctypes.windll.kernel32.SetErrorMode(0x0002)
    ctypes.CDLL("ucrtbase")._set_abort_behavior(0, 3)
else:
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

with record_fatal_tracebacks(Path(sys.argv[1])):
    os.abort()
"""
    process = subprocess.run([sys.executable, "-c", run, str(tmp_path)], capture_output=True, timeout=15)
    assert process.returncode != 0
    (file,) = tmp_path.glob(crashes.FATAL_LOG_PATTERN)
    text = file.read_text(encoding="utf-8")
    assert "Fatal Python error: Aborted" in text
    assert "<string>" in text
    assert crashes.latest_unshown_fatal_log(tmp_path) == (file, "fatal_error")
    assert json.loads(file.with_suffix(".json").read_text(encoding="utf-8"))["pid"] > 0


def test_top_level_exception_preserves_traceback_and_run_metadata(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="test startup error"), crashes.record_fatal_tracebacks(tmp_path):
        raise RuntimeError("test startup error")

    (path,) = tmp_path.glob(crashes.FATAL_LOG_PATTERN)
    assert crashes.latest_unshown_fatal_log(tmp_path) == (path, "python_exception")
    assert "RuntimeError: test startup error" in path.read_text(encoding="utf-8")
    metadata = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    assert metadata["run_id"] in path.name
    assert metadata["started_at_utc"].endswith("+00:00")


def test_only_latest_unshown_crash_is_reported(tmp_path: Path) -> None:
    old = tmp_path / "python-fatal-20261214T030000_000000Z-100.log"
    old.write_bytes(b"Fatal Python error: Aborted\n")
    latest = tmp_path / "python-fatal-20261215T030000_000000Z-101.log"
    latest.write_bytes(b"Windows fatal exception: access violation\r\n")
    (tmp_path / "python-fatal-20261216T030000_000000Z-102.log").touch()
    (tmp_path / "python-fatal-20261217T030000_000000Z-103.log").write_bytes(b"unrecognized data")

    assert crashes.latest_unshown_fatal_log(tmp_path) == (latest, "access_violation")
    crashes.mark_fatal_log_shown(latest)
    assert crashes.latest_unshown_fatal_log(tmp_path) is None
    assert latest.is_file()

    new = tmp_path / "python-fatal-20261218T030000_000000Z-104.log"
    new.write_bytes(b"Fatal Python error: Aborted\n")
    assert crashes.latest_unshown_fatal_log(tmp_path) == (new, "fatal_error")


def _event(name: str, provider: str = "Application Error", event_id: int = 1000) -> str:
    return f'''<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">
  <System>
    <Provider Name="{provider}"/><EventID>{event_id}</EventID>
    <TimeCreated SystemTime="2026-11-25T15:25:35.404Z"/><EventRecordID>42</EventRecordID>
    <Computer>private-machine</Computer><Security UserID="private-user-id"/>
  </System>
  <EventData>
    <Data Name="AppName">{name}</Data><Data Name="AppVersion">1.0.5.0</Data>
    <Data Name="ModuleName">C:\\private\\_imagingft.pyd</Data><Data Name="ExceptionCode">c0000005</Data>
    <Data Name="ProcessId">0x7c</Data><Data Name="FaultingOffset">000000d4</Data>
    <Data Name="ProcessCreationTime">0x1dd008a00000000</Data>
    <Data Name="AppPath">C:\\private\\program.exe</Data><Data Name="ModulePath">C:\\private\\module.dll</Data>
  </EventData>
</Event>'''


def test_windows_crash_summary_filters_programs_and_private_fields(monkeypatch):
    xml = (
        "<Events>"
        + _event("Nightreign-Overlay-Helper.exe")
        + _event("nightreign.exe")
        + _event("NightreignCaptureProbe.exe")
        + _event("NightreignAudioCapture.exe")
        + _event("unrelated.exe")
        + _event("nightreign.exe", provider="Other provider")
        + _event("nightreign.exe", event_id=1001)
        + "</Events>"
    )

    def run(args, **kwargs):
        assert args[1:3] == ["qe", "Application"]
        assert "nightreign.exe" in args[3] and "timediff(@SystemTime)" in args[3]
        assert "NightreignCaptureProbe.exe" in args[3]
        assert "NightreignAudioCapture.exe" in args[3]
        assert "/c:20" in args
        assert kwargs["timeout"] == 5
        return SimpleNamespace(stdout=xml.encode("utf-16"))

    monkeypatch.setattr(crashes.sys, "platform", "win32")
    monkeypatch.setattr(crashes.subprocess, "run", run)
    summary = crashes.read_windows_application_errors()
    assert summary == {
        "status": "ok",
        "lookback_days": 14,
        "events": [
            {
                "application": name,
                "application_version": "1.0.5.0",
                "fault_module": "_imagingft.pyd",
                "exception_code": "c0000005",
                "process_id": "0x7c",
                "process_creation_filetime": "0x1dd008a00000000",
                "fault_offset": "000000d4",
                "time_utc": "2026-11-25T15:25:35.404Z",
                "record_id": "42",
            }
            for name in (
                "Nightreign-Overlay-Helper.exe",
                "nightreign.exe",
                "NightreignCaptureProbe.exe",
                "NightreignAudioCapture.exe",
            )
        ],
    }


def test_windows_errors_are_optional_and_query_failure_is_distinguishable(monkeypatch):
    def run(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(crashes.subprocess, "run", run)
    monkeypatch.setattr(crashes.sys, "platform", "darwin")
    assert crashes.read_windows_application_errors() is None
    monkeypatch.setattr(crashes.sys, "platform", "win32")
    assert crashes.read_windows_application_errors() == {
        "status": "unavailable",
        "lookback_days": 14,
        "events": [],
    }
