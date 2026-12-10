"""Small, local crash records for inclusion in opt-in feedback exports."""

from __future__ import annotations

import faulthandler
import ntpath
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree

from nightreign_overlay.core.log import get_logger
from nightreign_overlay.meta import APP_ID

log = get_logger(__name__)

FATAL_LOG_PATTERN = "python-fatal-*.log"
_FATAL_LOG_LIMIT = 10
_WINDOWS_EVENT_LIMIT = 20
_WINDOWS_EVENT_DAYS = 14
_WINDOWS_ERROR_APPLICATIONS = (
    f"{APP_ID}.exe",
    "nightreign.exe",
    "NightreignP2PHelper.exe",
    "NightreignCaptureProbe.exe",
    "NightreignAudioCapture.exe",
)
_WINDOWS_EVENT_NS = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}
_WINDOWS_EVENT_FIELDS = {
    "AppName": "application",
    "AppVersion": "application_version",
    "ModuleName": "fault_module",
    "ModuleVersion": "fault_module_version",
    "ExceptionCode": "exception_code",
    "FaultingOffset": "fault_offset",
    "ProcessId": "process_id",
}


@contextmanager
def record_fatal_tracebacks(directory: Path) -> Iterator[None]:
    """Keep a dedicated file descriptor open for faulthandler; never rotate it in use."""
    path = directory / f"python-fatal-{datetime.now(UTC):%Y%m%dT%H%M%S_%fZ}-{os.getpid()}.log"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        stream = path.open("xb")
    except OSError:
        log.warning("Could not open a file for fatal error diagnostics", exc_info=True)
        yield
        return

    try:
        with stream:
            was_enabled = faulthandler.is_enabled()
            try:
                faulthandler.enable(file=stream, all_threads=True)
            except (OSError, RuntimeError, ValueError):
                log.warning("Could not enable fatal error diagnostics", exc_info=True)
                yield
                return
            try:
                _prune_fatal_logs(directory, path)
                yield
            finally:
                # faulthandler keeps the raw descriptor, not the file's lifetime.
                faulthandler.disable()
                if was_enabled and sys.__stderr__ is not None:
                    try:
                        faulthandler.enable(file=sys.__stderr__)
                    except (OSError, RuntimeError, ValueError):
                        log.debug("Could not restore faulthandler on stderr", exc_info=True)
    finally:
        try:
            if path.stat().st_size == 0:
                path.unlink()
        except OSError:
            log.debug("Could not remove an empty fatal error log", exc_info=True)


def _prune_fatal_logs(directory: Path, current: Path) -> None:
    try:
        previous = sorted(directory.glob(FATAL_LOG_PATTERN), reverse=True)
        previous = [path for path in previous if path != current and not path.is_symlink()]
        for expired in previous[_FATAL_LOG_LIMIT - 1 :]:
            expired.unlink(missing_ok=True)
    except OSError:
        log.debug("Could not prune old fatal error logs", exc_info=True)


def read_windows_application_errors() -> dict[str, object] | None:
    """Read recent Application Error summaries only, without WER dumps or executable paths."""
    if sys.platform != "win32":
        return None

    applications = " or ".join(f"Data[@Name='AppName']='{name}'" for name in _WINDOWS_ERROR_APPLICATIONS)
    now_window = _WINDOWS_EVENT_DAYS * 24 * 60 * 60 * 1000
    query = (
        "*[System[Provider[@Name='Application Error'] and EventID=1000 "
        f"and TimeCreated[timediff(@SystemTime) <= {now_window}]] and EventData[{applications}]]"
    )
    program = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "wevtutil.exe"
    try:
        output = subprocess.run(
            [
                str(program),
                "qe",
                "Application",
                f"/q:{query}",
                "/rd:true",
                f"/c:{_WINDOWS_EVENT_LIMIT}",
                "/f:xml",
                "/e:Events",
                "/uni:true",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=True,
            timeout=5,
        ).stdout
        events = _application_errors(ElementTree.fromstring(output))
    except (OSError, subprocess.SubprocessError, ElementTree.ParseError):
        # Event Log availability/permissions must not prevent exporting other diagnostics.
        return {"status": "unavailable", "lookback_days": _WINDOWS_EVENT_DAYS, "events": []}
    return {"status": "ok", "lookback_days": _WINDOWS_EVENT_DAYS, "events": events}


def _application_errors(root: ElementTree.Element) -> list[dict[str, str]]:
    allowed = {name.casefold() for name in _WINDOWS_ERROR_APPLICATIONS}
    result = []
    for event in root.findall("e:Event", _WINDOWS_EVENT_NS):
        system = event.find("e:System", _WINDOWS_EVENT_NS)
        if system is None or system.findtext("e:EventID", namespaces=_WINDOWS_EVENT_NS) != "1000":
            continue
        provider = system.find("e:Provider", _WINDOWS_EVENT_NS)
        if provider is None or provider.get("Name") != "Application Error":
            continue
        fields = {
            _WINDOWS_EVENT_FIELDS[name]: node.text
            for node in event.findall("e:EventData/e:Data", _WINDOWS_EVENT_NS)
            if (name := node.get("Name")) in _WINDOWS_EVENT_FIELDS and node.text
        }
        if fields.get("application", "").casefold() not in allowed:
            continue
        if "fault_module" in fields:
            fields["fault_module"] = ntpath.basename(fields["fault_module"])
        time = system.find("e:TimeCreated", _WINDOWS_EVENT_NS)
        if time is not None and (timestamp := time.get("SystemTime")):
            fields["time_utc"] = timestamp
        if record_id := system.findtext("e:EventRecordID", namespaces=_WINDOWS_EVENT_NS):
            fields["record_id"] = record_id
        result.append(fields)
    return result[:_WINDOWS_EVENT_LIMIT]
