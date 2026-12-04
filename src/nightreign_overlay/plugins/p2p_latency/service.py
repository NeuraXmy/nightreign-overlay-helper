"""Legacy helper supervision, with a macOS-only JSONL mock executable adapter."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, pyqtSignal

from nightreign_overlay.core.log import get_logger
from nightreign_overlay.plugins.p2p_latency.models import (
    JsonLineBuffer,
    P2PPeer,
    P2PStatus,
    parse_helper_message,
    snapshot_account,
)

log = get_logger(__name__)


HELPER_FILENAME = "NightreignP2PHelper.exe"


def restart_delay_ms(attempt: int) -> int:
    """Return the capped exponential delay for a consecutive helper failure."""
    return min(30_000, 1000 * (2 ** min(max(attempt - 1, 0), 5)))


def resolve_helper_path() -> Path:
    override = os.getenv("NIGHTREIGN_P2P_HELPER_PATH")
    if override:
        return Path(override)

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "bin" / HELPER_FILENAME

    project_root = Path(__file__).resolve().parents[4]
    candidates = [
        project_root / "bin" / HELPER_FILENAME,
        project_root / "build" / "p2p" / "bin" / HELPER_FILENAME,
        project_root
        / "native"
        / "NightreignP2PHelper"
        / "bin"
        / "Debug"
        / "net8.0-windows"
        / "win-x64"
        / HELPER_FILENAME,
        project_root
        / "native"
        / "NightreignP2PHelper"
        / "bin"
        / "Release"
        / "net8.0-windows"
        / "win-x64"
        / "publish"
        / HELPER_FILENAME,
        project_root
        / "native"
        / "NightreignP2PHelper"
        / "bin"
        / "Release"
        / "net8.0-windows"
        / "win-x64"
        / HELPER_FILENAME,
    ]
    return next((candidate for candidate in candidates if candidate.is_file()), candidates[0])


class P2PService(QObject):
    status_changed = pyqtSignal(object)
    peers_changed = pyqtSignal(object)
    snapshotReceived = pyqtSignal(object)
    unavailable = pyqtSignal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.enabled = True
        self.status = P2PStatus("disabled", "联机信息已关闭")
        self.peers: list[P2PPeer] = []
        self.account = ""
        self._line_buffer = JsonLineBuffer()
        self._stopping = False
        self._restart_attempt = 0
        self._unavailable_reported = False
        self._last_protocol_error = None

        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("DOTNET_CLI_TELEMETRY_OPTOUT", "1")
        self.process.setProcessEnvironment(environment)
        self.process.readyReadStandardOutput.connect(self._read_stdout)
        self.process.readyReadStandardError.connect(self._read_stderr)
        self.process.started.connect(self._on_started)
        self.process.finished.connect(self._on_finished)
        self.process.errorOccurred.connect(self._on_process_error)

        self.restart_timer = QTimer(self)
        self.restart_timer.setSingleShot(True)
        self.restart_timer.timeout.connect(self.start)

    def start(self) -> None:
        if self._stopping or not self.enabled:
            return
        if self.process.state() != QProcess.ProcessState.NotRunning:
            return

        simulated = sys.platform == "darwin"
        helper_path = Path(__file__).with_name("mock_helper.py") if simulated else resolve_helper_path()
        if not helper_path.is_file():
            self._set_status(
                "helper_missing",
                f"未找到联机组件：{helper_path}。源码运行请先执行 scripts/build_p2p_helper.ps1。",
            )
            self._report_unavailable()
            return

        args = ["-u", str(helper_path)] if simulated else ["--etw"]
        self._line_buffer = JsonLineBuffer()
        self.process.setProgram(sys.executable if simulated else str(helper_path))
        self.process.setArguments(args)
        self.process.setWorkingDirectory(str(helper_path.parent))
        log.debug("Starting P2P helper: %s %s", helper_path, " ".join(args))
        self.process.start()

    def stop(self) -> None:
        self._stopping = True
        self.restart_timer.stop()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.write(b"shutdown\n")
            self.process.waitForBytesWritten(250)
            if not self.process.waitForFinished(2000):
                self.process.terminate()
                if not self.process.waitForFinished(1000):
                    self.process.kill()
                    self.process.waitForFinished(1000)
        self._clear_peers()

    def set_enabled(self, enabled: bool) -> None:
        if self.enabled == enabled:
            return
        self.enabled = enabled
        if enabled:
            self._stopping = False
            self._restart_attempt = 0
            self._unavailable_reported = False
            self.start()
        else:
            self.restart_timer.stop()
            if self.process.state() != QProcess.ProcessState.NotRunning:
                self.process.write(b"shutdown\n")
                if not self.process.waitForFinished(1500):
                    self.process.terminate()
            self._clear_peers()
            self._set_status("disabled", "联机信息已关闭")

    def _on_started(self) -> None:
        log.debug("P2P helper started: pid=%d args=%s", self.process.processId(), self.process.arguments())
        self._set_status("helper_started", "联机组件已启动")

    def _on_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        self._clear_peers()
        if self._stopping or not self.enabled:
            return
        if self._restart_attempt == 0:
            log.warning("P2P helper exited unexpectedly: code=%d status=%s", exit_code, _exit_status.name)
        self._set_status("helper_restarting", "联机组件正在重新启动")
        self._schedule_restart()

    def _on_process_error(self, process_error: QProcess.ProcessError) -> None:
        if self._stopping or not self.enabled:
            return
        if self._restart_attempt == 0:
            log.warning("P2P helper process error: %s", process_error.name)
        self._set_status("helper_error", f"联机组件错误：{process_error.name}")
        if self.process.state() == QProcess.ProcessState.NotRunning:
            self._schedule_restart()
        if process_error == QProcess.ProcessError.FailedToStart:
            self._report_unavailable()

    def _schedule_restart(self) -> None:
        if self.restart_timer.isActive() or self._stopping or not self.enabled:
            return
        self._restart_attempt += 1
        if self._restart_attempt >= 3:
            self._report_unavailable()
        self.restart_timer.start(restart_delay_ms(self._restart_attempt))

    def _report_unavailable(self) -> None:
        if not self._unavailable_reported:
            self._unavailable_reported = True
            log.warning(
                "P2P helper unavailable: state=%s restart_attempt=%d",
                self.status.state,
                self._restart_attempt,
            )
            self.unavailable.emit()

    def _read_stdout(self) -> None:
        chunk = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
        for line in self._line_buffer.feed(chunk):
            try:
                message_type, value = parse_helper_message(line)
                if message_type == "status":
                    incoming: P2PStatus = value
                    self._set_status(incoming.state, incoming.message, incoming.etw_state)
                else:
                    self.account = snapshot_account(line)
                    # A snapshot proves that SteamAPI initialization and one complete
                    # polling cycle succeeded, so the previous crash streak is over.
                    if self._restart_attempt:
                        log.info("P2P helper recovered after %d restart attempts", self._restart_attempt)
                        self._restart_attempt = 0
                    self._unavailable_reported = False
                    self._last_protocol_error = None
                    self._set_peers(value)
                    self.snapshotReceived.emit(tuple(self.peers))
            except Exception as exc:
                if self._last_protocol_error is None:
                    log.warning("Ignored invalid P2P helper message: %s", type(exc).__name__)
                    self._last_protocol_error = type(exc)

    def _read_stderr(self) -> None:
        message = bytes(self.process.readAllStandardError()).decode("utf-8", errors="replace").strip()
        if message:
            log.debug("P2P helper stderr: %s", message)

    def _set_status(self, state: str, message: str, etw_state: str | None = None) -> None:
        status = P2PStatus(
            state,
            message,
            len(self.peers),
            self.status.etw_state if etw_state is None else etw_state,
        )
        if status == self.status:
            return
        if status.state != self.status.state or status.etw_state != self.status.etw_state:
            log.debug("P2P helper status: state=%s etw=%s", status.state, status.etw_state)
        self.status = status
        self.status_changed.emit(status)

    def _set_peers(self, peers: list[P2PPeer]) -> None:
        old_order = {peer.steam_id: index for index, peer in enumerate(self.peers)}
        peers.sort(key=lambda peer: (old_order.get(peer.steam_id, len(old_order)), peer.steam_id))
        changed = peers != self.peers
        self.peers = peers
        if changed:
            self.peers_changed.emit(list(peers))
        self._set_status(self.status.state, self.status.message)

    def _clear_peers(self) -> None:
        self.account = ""
        if self.peers:
            self.peers = []
            self.peers_changed.emit([])
        self._set_status(self.status.state, self.status.message)
