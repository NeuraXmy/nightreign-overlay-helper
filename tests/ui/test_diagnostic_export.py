"""About entry and the real background export dialog's success/retry flow."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
import yaml
from PIL import Image
from PyQt6.QtCore import QElapsedTimer, QThread
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QWidget
from qfluentwidgets import PushSettingCard

from nightreign_overlay.core import diagnostics
from nightreign_overlay.core.app_config import AppConfig
from nightreign_overlay.core.config import ConfigStore
from nightreign_overlay.ui.components import diagnostic_export
from nightreign_overlay.ui.pages import about, settings


@pytest.fixture(autouse=True)
def _no_real_windows_events(monkeypatch):
    monkeypatch.setattr(diagnostics, "read_windows_application_errors", lambda: None)


def _wait_for_export(qapp, dialog):
    # An immediate validation failure can emit before a QSignalSpy is connected.
    # Wait for the GUI to process completion instead of relying on worker speed.
    deadline = QElapsedTimer()
    deadline.start()
    while dialog._task is not None and deadline.elapsed() < 5000:
        qapp.processEvents()
        QTest.qWait(5)
    assert dialog._task is None


def test_dialog_exports_off_the_gui_thread_and_prevents_duplicate_submissions(qapp, tmp_path, monkeypatch):
    parent = QWidget()
    parent.resize(900, 800)
    parent.show()
    path = tmp_path / "settings.yaml"
    path.write_text("app:\n  language: zh_CN\n  private_note: omitted\nunknown: omitted\n", encoding="utf-8")
    capture_log = tmp_path / "capture-tests" / "test-run" / "native.log"
    capture_log.parent.mkdir(parents=True)
    capture_log.write_bytes(b"Capture probe diagnostic output\n")
    store = ConfigStore(path, parent)
    config = store.bind(AppConfig, "app")
    dialog = diagnostic_export.DiagnosticExportDialog(parent, data_directory=tmp_path, store=store)
    config.master_volume.set(64)  # Still pending on the debounce timer.
    dialog.descriptionEdit.setPlainText("测试描述")
    original_export = diagnostic_export.create_diagnostic_archive
    started, release = threading.Event(), threading.Event()
    worker_threads = []

    def export(*args, **kwargs):
        worker_threads.append(QThread.currentThread())
        started.set()
        assert release.wait(5), "Test did not release the worker"
        return original_export(*args, **kwargs)

    monkeypatch.setattr(diagnostic_export, "create_diagnostic_archive", export)
    dialog.show()
    qapp.processEvents()
    try:
        dialog.yesButton.click()
        task = dialog._task
        spy = QSignalSpy(task.signals.finished)
        assert started.wait(2)
        assert "master_volume" not in path.read_text(encoding="utf-8")
        config.master_volume.set(32)  # A setting changed after clicking export must not leak in.
        assert worker_threads[0] != qapp.thread()
        assert not dialog.yesButton.isEnabled()
        assert not dialog.cancelButton.isEnabled()
        assert dialog.descriptionEdit.isReadOnly()
        assert dialog.validate() is False
        assert dialog._task is task
        dialog.reject()
        assert dialog.isVisible()
    finally:
        release.set()
    assert spy.wait(5000)
    qapp.processEvents()
    assert dialog._task is None
    assert dialog._result.path.is_file()
    assert dialog.yesButton.isEnabled()
    assert dialog.cancelButton.isEnabled()
    with ZipFile(dialog._result.path) as archive:
        assert archive.read("problem.txt").decode("utf-8") == "测试描述"
        assert archive.read(capture_log.relative_to(tmp_path).as_posix()) == capture_log.read_bytes()
        snapshot = yaml.safe_load(archive.read("settings.yaml"))
        assert set(snapshot) == {"app"}
        assert snapshot["app"]["language"] == "zh_CN"
        assert snapshot["app"]["theme"] == config.theme.default
        assert snapshot["app"]["master_volume"] == 64
        assert "private_note" not in snapshot["app"]
    opened = []
    monkeypatch.setattr(diagnostic_export.QDesktopServices, "openUrl", lambda url: opened.append(url))
    dialog.yesButton.click()
    assert Path(opened[0].toLocalFile()) == dialog._result.path.parent
    assert len(list((tmp_path / "reports").glob("*.zip"))) == 1
    dialog.close()
    parent.close()


def test_attachment_dedup_removal_and_failed_export_can_be_retried(qapp, tmp_path, monkeypatch):
    parent = QWidget()
    parent.resize(900, 800)
    dialog = diagnostic_export.DiagnosticExportDialog(parent, data_directory=tmp_path)
    first, second = tmp_path / "one.png", tmp_path / "two.png"
    for path in (first, second):
        Image.new("RGB", (4, 4)).save(path)
    monkeypatch.setattr(
        diagnostic_export.QFileDialog,
        "getOpenFileNames",
        lambda *args: ([str(first), str(first), str(second)], ""),
    )
    dialog.addButton.click()
    assert dialog.attachmentList.count() == 2
    dialog.attachmentList.item(1).setSelected(True)
    dialog.removeButton.click()
    assert dialog._attachments == [first]
    first.unlink()
    dialog.yesButton.click()
    _wait_for_export(qapp, dialog)
    assert dialog._result is None
    assert dialog._task is None
    assert dialog.yesButton.isEnabled()
    assert dialog.addButton.isEnabled()
    assert not dialog.descriptionEdit.isReadOnly()
    assert dialog.statusLabel.text()
    dialog.attachmentList.item(0).setSelected(True)
    dialog.removeButton.click()
    dialog.yesButton.click()
    _wait_for_export(qapp, dialog)
    assert dialog._result.path.exists()
    dialog.close()
    parent.close()


def test_only_about_button_opens_export_dialog(store, qapp, monkeypatch):
    opened = []

    class Dialog:
        def __init__(self, parent, *, store):
            opened.extend((parent, store))

        def exec(self):
            opened.append("exec")

        def deleteLater(self):
            opened.append("delete")

    monkeypatch.setattr(about, "DiagnosticExportDialog", Dialog)
    settings_page = settings.SettingsPage(
        store.bind(AppConfig, "app"), SimpleNamespace(records=lambda: [], config_store=store)
    )
    assert not hasattr(settings_page, "diagnosticExportCard")
    page = about.AboutPage(store.bind(AppConfig, "app"), store=store)
    page.findChild(PushSettingCard).clicked.emit()
    assert opened == [page.window(), store, "exec", "delete"]


def test_dump_checkbox_is_opt_in_and_passed_to_export(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostic_export, "list_native_dumps", lambda _: (tmp_path / "example.dmp",))
    calls = []

    def export(directory, destination, *_args, include_native_dumps, **_kwargs):
        calls.append(include_native_dumps)
        return diagnostics.DiagnosticArchive(destination, 0, ())

    monkeypatch.setattr(diagnostic_export, "create_diagnostic_archive", export)
    parent = QWidget()
    for include in (False, True):
        dialog = diagnostic_export.DiagnosticExportDialog(parent, data_directory=tmp_path)
        assert not dialog.includeDumps.isHidden()
        assert not dialog.includeDumps.isChecked()
        dialog.includeDumps.setChecked(include)
        dialog.validate()
        _wait_for_export(qapp, dialog)
        dialog.close()
    assert calls == [False, True]
    parent.close()
