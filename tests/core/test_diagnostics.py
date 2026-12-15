"""Diagnostic archive contents, attachment fidelity, and failures during export."""

from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

import pytest
import yaml
from PIL import Image, UnidentifiedImageError

from nightreign_overlay.core import diagnostics
from nightreign_overlay.core.diagnostics import create_diagnostic_archive
from nightreign_overlay.meta import APP_VERSION


@pytest.fixture(autouse=True)
def _no_real_windows_events(monkeypatch):
    monkeypatch.setattr(diagnostics, "read_windows_application_errors", lambda: None)


def test_archive_includes_logs_debug_metadata_and_distinct_original_attachments(tmp_path: Path) -> None:
    root = tmp_path / "data"
    (root / "logs").mkdir(parents=True)
    (root / "debug" / "hp_marker").mkdir(parents=True)
    (root / "reports").mkdir()
    (root / "logs" / "app.log").write_text("日志\n", encoding="utf-8")
    (root / "logs" / "app.log.2026-10-15").write_text("earlier", encoding="utf-8")
    picture = root / "debug" / "hp_marker" / "capture.jpg"
    Image.new("RGB", (12, 10), "red").save(picture)
    metadata = root / "debug" / "hp_marker" / "capture.json"
    metadata.write_text('{"score": 0.99}', encoding="utf-8")
    (root / "settings.yaml").write_text("not included", encoding="utf-8")
    (root / "reports" / "previous.zip").write_bytes(b"not included")
    attachments = []
    for directory, color in (("one", "blue"), ("two", "green")):
        folder = tmp_path / directory
        folder.mkdir()
        attachment = folder / "截图.png"
        Image.new("RGBA", (7, 5), color).save(attachment)
        attachments.append(attachment)
    destination = root / "reports" / "report.zip"
    result = create_diagnostic_archive(root, destination, "问题描述\n复现步骤", tuple(attachments))

    assert result.path == destination.resolve()
    assert result.file_count == 6
    assert result.skipped == ()
    with ZipFile(destination) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {
            "problem.txt",
            "manifest.json",
            "logs/app.log",
            "logs/app.log.2026-10-15",
            "debug/hp_marker/capture.jpg",
            "debug/hp_marker/capture.json",
            "attachments/001_截图.png",
            "attachments/002_截图.png",
        }
        assert archive.read("problem.txt").decode("utf-8") == "问题描述\n复现步骤"
        assert archive.read("logs/app.log") == (root / "logs" / "app.log").read_bytes()
        assert archive.read("debug/hp_marker/capture.jpg") == picture.read_bytes()
        assert archive.read("debug/hp_marker/capture.json") == metadata.read_bytes()
        for index, attachment in enumerate(attachments, start=1):
            name = f"attachments/{index:03d}_截图.png"
            assert archive.read(name) == attachment.read_bytes()
            assert archive.getinfo(name).compress_type == ZIP_STORED
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["app_version"] == APP_VERSION
        assert len(manifest["files"]) == result.file_count
        assert manifest["skipped_files"] == []
        assert str(tmp_path) not in archive.read("manifest.json").decode("utf-8")
    assert not list(destination.parent.glob(".diagnostics-*"))


def test_archive_includes_settings_snapshot_and_only_selected_crash_evidence(tmp_path, monkeypatch):
    (tmp_path / "crashes").mkdir()
    fatal = "crashes/python-fatal-20261126T112535_000000Z-123.log"
    (tmp_path / fatal).write_bytes(b"Fatal Python error: Aborted\n")
    (tmp_path / "crashes/python-fatal-active.log").touch()
    (tmp_path / "crashes/.last-shown-fatal-log").write_text(fatal, encoding="ascii")
    (tmp_path / "crashes/unrelated.dmp").write_bytes(b"process memory")
    stored = tmp_path / "settings.yaml"
    stored.write_text("private_data: not for export", encoding="utf-8")
    events = {"status": "ok", "lookback_days": 14, "events": [{"application": "nightreign.exe"}]}
    monkeypatch.setattr(diagnostics, "read_windows_application_errors", lambda: events)
    snapshot = {"app": {"theme": "dark"}, "plugins": {"capture": {"method": "FramePool"}}}

    report = create_diagnostic_archive(tmp_path, tmp_path / "report.zip", "", settings=snapshot)
    assert report.file_count == 3
    with ZipFile(report.path) as archive:
        assert set(archive.namelist()) == {
            "problem.txt",
            "manifest.json",
            "settings.yaml",
            "crashes/windows-application-errors.json",
            fatal,
        }
        assert archive.read(fatal) == (tmp_path / fatal).read_bytes()
        assert yaml.safe_load(archive.read("settings.yaml")) == snapshot
        assert json.loads(archive.read("crashes/windows-application-errors.json")) == events
        assert set(json.loads(archive.read("manifest.json"))["files"]) == {
            "settings.yaml",
            "crashes/windows-application-errors.json",
            fatal,
        }
    assert stored.read_text(encoding="utf-8") == "private_data: not for export"
    with pytest.raises(ValueError, match="overwrite"):
        create_diagnostic_archive(tmp_path, stored, "", settings=snapshot)


def test_empty_diagnostics_can_still_export_a_description(tmp_path: Path) -> None:
    destination = tmp_path / "reports" / "empty.zip"
    result = create_diagnostic_archive(tmp_path / "missing", destination, "")
    assert result.file_count == 0
    with ZipFile(destination) as archive:
        assert set(archive.namelist()) == {"problem.txt", "manifest.json"}


def test_archive_includes_capture_runs_and_isolated_commendation_records(tmp_path: Path) -> None:
    files = {
        "capture-tests/20261210-134915-118ed90c/report.json": b'{"complete":true,"results":[]}',
        "capture-tests/20261210-134915-118ed90c/native.log": b"[WARN] blank image, continue\n",
        "capture-tests/20261210-134915-118ed90c/validation/attempts.jsonl": b'{"accepted":false}\n',
        "capture-tests/20261210-134915-118ed90c/rejected-gdi-phase-1-attempt-2.jpg": b"JPEG payload",
        "capture-tests/20261210-135000-118ed90c/native.log": b"Probe exited before writing a report\n",
        "commendations/account-target.json": b'{"state":"unknown"}',
    }
    temporary = {
        "capture-tests/20261210-134915-118ed90c/report.json.tmp": b"partial",
        "commendations/account-target.lock": b"locked",
    }
    for name, content in (files | temporary).items():
        source = tmp_path / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(content)

    result = create_diagnostic_archive(tmp_path, tmp_path / "reports" / "archive.zip", "")

    assert result.file_count == len(files)
    assert result.skipped == ()
    with ZipFile(result.path) as archive:
        assert set(archive.namelist()) == {"problem.txt", "manifest.json", *files}
        assert set(json.loads(archive.read("manifest.json"))["files"]) == set(files)
        for name, content in files.items():
            assert archive.read(name) == content
            if name.endswith(".jpg"):
                assert archive.getinfo(name).compress_type == ZIP_STORED


def test_debug_retention_race_is_recorded_without_losing_the_rest(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "debug").mkdir()
    expired = tmp_path / "debug" / "expired.jpg"
    expired.write_bytes(b"old")
    original_write = ZipFile.write

    def write(archive, filename, *args, **kwargs):
        if filename == expired:
            expired.unlink()
        return original_write(archive, filename, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "write", write)
    result = create_diagnostic_archive(tmp_path, tmp_path / "report.zip", "description")
    assert result.skipped == ("debug/expired.jpg",)
    with ZipFile(result.path) as archive:
        assert archive.testzip() is None
        assert "debug/expired.jpg" not in archive.namelist()
        assert json.loads(archive.read("manifest.json"))["skipped_files"] == ["debug/expired.jpg"]


def test_write_failure_preserves_existing_destination_and_removes_partial_zip(tmp_path: Path, monkeypatch):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "app.log").write_text("log", encoding="utf-8")
    destination = tmp_path / "report.zip"
    destination.write_bytes(b"previous archive")

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ZipFile, "write", fail)
    with pytest.raises(OSError, match="disk full"):
        create_diagnostic_archive(tmp_path, destination, "description")
    assert destination.read_bytes() == b"previous archive"
    assert not list(tmp_path.glob(".diagnostics-*"))


@pytest.mark.parametrize("missing", [True, False])
def test_invalid_explicit_attachment_fails_instead_of_silently_disappearing(tmp_path: Path, missing):
    attachment = tmp_path / "image.png"
    if not missing:
        attachment.write_bytes(b"not an image")
    destination = tmp_path / "report.zip"
    with pytest.raises((FileNotFoundError, UnidentifiedImageError)):
        create_diagnostic_archive(tmp_path, destination, "description", (attachment,))
    assert not destination.exists()
    assert not list(tmp_path.glob(".diagnostics-*"))


def test_destination_cannot_overwrite_a_collected_source(tmp_path: Path) -> None:
    (tmp_path / "logs").mkdir()
    source = tmp_path / "logs" / "app.log"
    source.write_bytes(b"keep")
    with pytest.raises(ValueError, match="overwrite"):
        create_diagnostic_archive(tmp_path, source, "description")
    assert source.read_bytes() == b"keep"


def test_helper_export_reads_separate_local_directory_and_preserves_evidence(tmp_path):
    helper = tmp_path / "local" / "identity"
    files = {
        "journal-account.json": '{"recovery_attempts": 3, "recovery_stopped": true}',
        "match-0/status.json": '{"worker_pid": 123, "task_pid": 456}',
        "match-1/recovery-stopped-transaction.json": '{"transaction": "stopped"}',
        "match-1/results/transaction.json": '{"state": "error"}',
        "match-1/requests/transaction.json": '{"transaction": "queued"}',
    }
    for name, content in files.items():
        path = helper / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (helper / "supervisor.lock").write_bytes(b"locked")
    (helper / "journal.json.tmp").write_bytes(b"partial")
    destination = tmp_path / "report.zip"
    result = create_diagnostic_archive(tmp_path / "roaming", destination, "", helper_directory=helper)
    assert result.file_count == len(files)
    with ZipFile(destination) as archive:
        assert set(archive.namelist()) == {"problem.txt", "manifest.json"} | {
            "p2p_helper/identity/" + name for name in files
        }
        for name, content in files.items():
            assert archive.read("p2p_helper/identity/" + name).decode() == content
            assert (helper / name).read_text(encoding="utf-8") == content


def test_helper_file_disappearing_during_export_is_listed_as_skipped(tmp_path, monkeypatch):
    helper = tmp_path / "identity"
    helper.mkdir()
    status = helper / "status.json"
    status.write_text("{}", encoding="utf-8")
    original_write = ZipFile.write

    def write(archive, filename, *args, **kwargs):
        if filename == status:
            status.unlink()
        return original_write(archive, filename, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "write", write)
    result = create_diagnostic_archive(tmp_path, tmp_path / "report.zip", "")
    assert result.skipped == ("p2p_helper/identity/status.json",)
