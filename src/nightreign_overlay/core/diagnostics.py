"""Build a local diagnostic archive without depending on the UI."""

from __future__ import annotations

import json
import logging
import os
import platform
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import yaml
from PIL import Image

from nightreign_overlay.core.crash_diagnostics import FATAL_LOG_PATTERN, read_windows_application_errors
from nightreign_overlay.core.log import ROOT_LOGGER_NAME
from nightreign_overlay.core.native_dumps import list_native_dumps
from nightreign_overlay.meta import APP_ID, APP_VERSION


@dataclass(frozen=True)
class DiagnosticArchive:
    path: Path
    file_count: int
    skipped: tuple[str, ...]


def create_diagnostic_archive(
    data_directory: Path,
    destination: Path,
    description: str,
    attachments: tuple[Path, ...] = (),
    helper_directory: Path | None = None,
    *,
    settings: dict[str, Any] | None = None,
    include_native_dumps: bool = False,
) -> DiagnosticArchive:
    """Export a settings snapshot, diagnostic evidence and explicitly selected images.

    Diagnostic retention may remove a file during export. Such files are listed in
    manifest.json and the result, while missing or invalid explicit attachments fail
    the export so the user can correct their selection. Original files are untouched.
    """
    for handler in logging.getLogger(ROOT_LOGGER_NAME).handlers:
        handler.flush()
    root = data_directory.resolve()
    destination = destination.resolve()
    if destination == (root / "settings.yaml").resolve():
        raise ValueError("The archive destination would overwrite the application settings")
    sources: list[tuple[Path, str, bool]] = []
    for group in ("logs", "debug", "capture-tests", "commendations", "map_issue_reports"):
        directory = root / group
        if not directory.exists() or directory.is_symlink() or not directory.resolve().is_relative_to(root):
            continue
        for current, directories, files in os.walk(directory, followlinks=False, onerror=_raise_walk_error):
            current_path = Path(current)
            directories[:] = sorted(
                name
                for name in directories
                if not (current_path / name).is_symlink()
                and (current_path / name).resolve().is_relative_to(root)
            )
            for name in sorted(files):
                source = current_path / name
                if group == "capture-tests" and source.suffix.lower() == ".tmp":
                    continue
                if group == "commendations" and source.suffix.lower() != ".json":
                    continue
                if source.is_symlink() or not source.resolve().is_relative_to(root):
                    continue
                if source.resolve() == destination:
                    raise ValueError("The archive destination would overwrite a diagnostic source file")
                sources.append((source, source.relative_to(root).as_posix(), False))
    crashes = root / "crashes"
    if not crashes.is_symlink() and crashes.resolve().is_relative_to(root):
        for source in sorted(crashes.glob(FATAL_LOG_PATTERN)):
            if source.is_symlink() or not source.is_file():
                continue
            try:
                if not source.stat().st_size:
                    continue
            except FileNotFoundError:
                continue
            if source.resolve() == destination:
                raise ValueError("The archive destination would overwrite a diagnostic source file")
            sources.append((source, source.relative_to(root).as_posix(), False))
            metadata = source.with_suffix(".json")
            if metadata.is_file() and not metadata.is_symlink():
                if metadata.resolve() == destination:
                    raise ValueError("The archive destination would overwrite crash metadata")
                sources.append((metadata, metadata.relative_to(root).as_posix(), False))
        if include_native_dumps:
            for source in list_native_dumps(crashes / "native"):
                if source.resolve() == destination:
                    raise ValueError("The archive destination would overwrite a native dump")
                sources.append((source, source.relative_to(root).as_posix(), False))
    # Native IPC lives in LocalAppData, separate from the roaming application logs.
    # Include JSON evidence only; live lock files and temporary writes are excluded.
    helper_source = helper_directory if helper_directory is not None else root / "identity"
    helper_root = helper_source.resolve()
    if helper_root.is_dir() and not helper_source.is_symlink():
        for current, directories, files in os.walk(helper_root, followlinks=False, onerror=_raise_walk_error):
            current_path = Path(current)
            directories[:] = sorted(
                name
                for name in directories
                if not (current_path / name).is_symlink()
                and (current_path / name).resolve().is_relative_to(helper_root)
            )
            for name in sorted(files):
                source = current_path / name
                if (
                    source.suffix.lower() != ".json"
                    or source.is_symlink()
                    or not source.resolve().is_relative_to(helper_root)
                ):
                    continue
                if source.resolve() == destination:
                    raise ValueError("The archive destination would overwrite a diagnostic source file")
                sources.append(
                    (source, "p2p_helper/identity/" + source.relative_to(helper_root).as_posix(), False)
                )
    for index, source in enumerate(attachments, start=1):
        if source.resolve() == destination:
            raise ValueError("The archive destination would overwrite an attachment")
        with Image.open(source) as image:
            image.verify()
        sources.append((source, f"attachments/{index:03d}_{source.name}", True))

    application_errors = read_windows_application_errors()
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".diagnostics-", suffix=".tmp", dir=destination.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    included: list[str] = []
    skipped: list[str] = []
    try:
        with ZipFile(temporary, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
            archive.writestr("problem.txt", description)
            if settings is not None:
                archive.writestr(
                    "settings.yaml", yaml.safe_dump(settings, allow_unicode=True, sort_keys=False)
                )
                included.append("settings.yaml")
            if application_errors is not None:
                name = "crashes/windows-application-errors.json"
                archive.writestr(name, json.dumps(application_errors, ensure_ascii=False, indent=2))
                included.append(name)
            for source, name, required in sources:
                try:
                    # Stream files rather than loading potentially large logs into RAM.
                    # ZipFile.write opens the source before creating its archive member.
                    compression = (
                        ZIP_STORED
                        if source.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif"}
                        else ZIP_DEFLATED
                    )
                    archive.write(source, name, compress_type=compression)
                except FileNotFoundError:
                    if required:
                        raise
                    skipped.append(name)
                    continue
                included.append(name)
            archive.writestr(
                "manifest.json",
                json.dumps(
                    {
                        "schema_version": 1,
                        "app_id": APP_ID,
                        "app_version": APP_VERSION,
                        "created_at": datetime.now().astimezone().isoformat(),
                        "system": platform.system(),
                        "system_release": platform.release(),
                        "system_version": platform.version(),
                        "architecture": platform.machine(),
                        "python": platform.python_version(),
                        "files": included,
                        "skipped_files": skipped,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            )
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return DiagnosticArchive(destination, len(included), tuple(skipped))


def _raise_walk_error(error: OSError) -> None:
    raise error
