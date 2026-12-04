"""Fetch one anonymous Steam Community page with an installed Windows browser."""

import logging
import os
import sys
from pathlib import Path

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, QTemporaryDir, QTimer, pyqtSignal

from nightreign_overlay.core.steam import public_profile_url

MAX_PAGE_BYTES = 2 * 1024 * 1024
logger = logging.getLogger(__name__)


def installed_browser() -> str | None:
    if sys.platform == "win32":
        for folder in ("ProgramFiles(x86)", "ProgramW6432", "ProgramFiles"):
            root = os.environ.get(folder)
            if root:
                for relative in (
                    "Microsoft/Edge/Application/msedge.exe",
                    "Google/Chrome/Application/chrome.exe",
                ):
                    candidate = Path(root) / relative
                    if candidate.is_file():
                        return str(candidate)
    return None


class BrowserPage(QObject):
    finished = pyqtSignal(bytes, str)

    def __init__(self, parent):
        super().__init__(parent)
        self.profile = QTemporaryDir()
        self.process = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        # The overlay's DPI compatibility shim prevents headless Edge from starting.
        layers = environment.value("__COMPAT_LAYER").split()
        if any(layer.lower() == "highdpiaware" for layer in layers):
            remaining = [layer for layer in layers if layer.lower() != "highdpiaware"]
            if remaining:
                environment.insert("__COMPAT_LAYER", " ".join(remaining))
            else:
                environment.remove("__COMPAT_LAYER")
            self.process.setProcessEnvironment(environment)
        self.process.setStandardErrorFile(QProcess.nullDevice())
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.finished.connect(self._finish)
        self.process.errorOccurred.connect(self._error)
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(lambda: self.abort("browser_timeout"))
        self.data = bytearray()
        self.reason = ""
        self.done = False

    def start(self, executable: str, target: str) -> None:
        url = public_profile_url(target)
        if not self.profile.isValid() or url is None:
            self.reason = "browser_setup_failed"
            self._finish()
            return
        self.deadline.start(15_000)
        self.process.start(
            executable,
            [
                "--headless",
                "--disable-gpu",
                "--disable-extensions",
                "--disable-background-networking",
                "--disable-sync",
                "--disable-component-update",
                "--no-first-run",
                "--blink-settings=imagesEnabled=false",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE steamcommunity.com",
                "--user-data-dir=" + self.profile.path(),
                "--dump-dom",
                url,
            ],
        )

    def abort(self, reason: str = "cancelled") -> None:
        self.reason = reason
        self.process.kill()

    def _read(self) -> None:
        if self.reason:
            return
        chunk = self.process.read(MAX_PAGE_BYTES + 1 - len(self.data))
        if chunk:
            self.data.extend(chunk)
        if len(self.data) > MAX_PAGE_BYTES:
            self.abort("page_too_large")

    def _error(self, error) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self.reason = "browser_start_failed"
            self._finish()

    def _finish(self) -> None:
        if self.done:
            return
        self.done = True
        self.deadline.stop()
        self._read()
        if not self.reason and (self.process.exitCode() or not self.data):
            self.reason = "browser_load_failed"
        if self.profile.isValid() and not self.profile.remove():
            logger.warning("Steam playtime browser temporary profile cleanup failed")
        self.finished.emit(bytes(self.data) if not self.reason else b"", self.reason)
        self.deleteLater()
