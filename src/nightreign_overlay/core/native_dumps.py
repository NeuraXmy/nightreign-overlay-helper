"""Configure and discover per-executable Windows Error Reporting minidumps."""

from __future__ import annotations

import re
import struct
from pathlib import Path

from nightreign_overlay.core.log import get_logger
from nightreign_overlay.meta import APP_DATA_DIR_NAME, APP_ID

log = get_logger(__name__)
_EXE = f"{APP_ID}.exe"
_REGISTRY_KEY = rf"SOFTWARE\Microsoft\Windows\Windows Error Reporting\LocalDumps\{_EXE}"
_DUMP_FOLDER = rf"%APPDATA%\{APP_DATA_DIR_NAME}\crashes\native"
_DUMP_COUNT = 5
_MAX_EXPORT_BYTES = 128 * 1024 * 1024
_DUMP_NAME = re.compile(rf"{re.escape(_EXE)}\.[1-9][0-9]*\.dmp", re.IGNORECASE)


def configure_windows_minidumps(directory: Path) -> str:
    """Create the app-specific policy once and respect an existing policy."""
    import winreg

    view = winreg.KEY_WOW64_64KEY
    expected = (
        ("DumpFolder", _DUMP_FOLDER, winreg.REG_EXPAND_SZ),
        ("DumpCount", _DUMP_COUNT, winreg.REG_DWORD),
        ("DumpType", 1, winreg.REG_DWORD),
    )
    try:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _REGISTRY_KEY, 0, winreg.KEY_READ | view) as key:
                try:
                    managed = all(
                        winreg.QueryValueEx(key, name) == (value, kind) for name, value, kind in expected
                    )
                except FileNotFoundError:
                    managed = False
                if not managed:
                    return "existing_policy"
        except FileNotFoundError:
            directory.mkdir(parents=True, exist_ok=True)
            with winreg.CreateKeyEx(
                winreg.HKEY_LOCAL_MACHINE, _REGISTRY_KEY, 0, winreg.KEY_SET_VALUE | view
            ) as key:
                for name, value, kind in expected:
                    winreg.SetValueEx(key, name, 0, kind, value)
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        log.warning("Could not configure Windows native crash dumps", exc_info=True)
        return "unavailable"
    return "configured"


def list_native_dumps(directory: Path) -> tuple[Path, ...]:
    """Select bounded, structurally valid dumps from the app's own directory."""
    try:
        if directory.resolve() != directory.absolute():
            return ()
        candidates = []
        for path in directory.iterdir():
            if not _DUMP_NAME.fullmatch(path.name) or path.is_symlink() or not path.is_file():
                continue
            try:
                stat = path.stat()
                if stat.st_size > _MAX_EXPORT_BYTES or not _valid_dump(path, stat.st_size):
                    continue
            except OSError:
                continue
            candidates.append((stat.st_mtime_ns, path, stat.st_size))
    except OSError:
        return ()
    selected = []
    remaining = _MAX_EXPORT_BYTES
    for _, path, size in sorted(candidates, reverse=True):
        if size <= remaining:
            selected.append(path)
            remaining -= size
        if len(selected) == _DUMP_COUNT:
            break
    return tuple(selected)


def _valid_dump(path: Path, size: int) -> bool:
    # Require a bounded stream directory and a complete exception stream. WER may still be writing.
    with path.open("rb") as stream:
        header = stream.read(32)
        if len(header) != 32 or header[:4] != b"MDMP":
            return False
        count, directory_rva = struct.unpack_from("<II", header, 8)
        if not 0 < count <= 128 or not 32 <= directory_rva <= size - count * 12:
            return False
        stream.seek(directory_rva)
        entries = stream.read(count * 12)
        if len(entries) != count * 12:
            return False
        exception = False
        for kind, length, rva in struct.iter_unpack("<III", entries):
            if length and (rva < 32 or rva + length > size):
                return False
            if kind == 6 and length >= 168:  # ExceptionStream / MINIDUMP_EXCEPTION_STREAM
                exception = True
        return exception
