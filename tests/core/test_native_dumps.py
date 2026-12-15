"""WER policy ownership and native dump export boundaries."""

import struct
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from zipfile import ZipFile

from nightreign_overlay.core import diagnostics, native_dumps


def test_registers_only_the_packaged_app_and_preserves_existing_policy(tmp_path, monkeypatch):
    values = {}
    key_exists = False
    writes = []

    def open_key(root, path, reserved, access):
        assert root == 1
        assert path.endswith(r"LocalDumps\nightreign-overlay-helper.exe")
        if not key_exists:
            raise FileNotFoundError
        return nullcontext(None)

    def create_key(*_args):
        nonlocal key_exists
        key_exists = True
        return nullcontext(None)

    def set_value(key, name, reserved, kind, value):
        writes.append(name)
        values[name] = value, kind

    monkeypatch.setitem(
        sys.modules,
        "winreg",
        SimpleNamespace(
            HKEY_LOCAL_MACHINE=1,
            KEY_WOW64_64KEY=2,
            KEY_READ=4,
            KEY_SET_VALUE=8,
            REG_EXPAND_SZ=2,
            REG_DWORD=4,
            OpenKey=open_key,
            CreateKeyEx=create_key,
            SetValueEx=set_value,
            QueryValueEx=lambda key, name: values[name],
        ),
    )
    directory = tmp_path / "native"
    assert native_dumps.configure_windows_minidumps(directory) == "configured"
    assert directory.is_dir()
    assert values["DumpType"] == (1, 4)
    assert values["DumpCount"] == (5, 4)
    assert values["DumpFolder"][0].startswith("%APPDATA%")
    assert native_dumps.configure_windows_minidumps(directory) == "configured"
    values["DumpType"] = (2, 4)
    assert native_dumps.configure_windows_minidumps(directory) == "existing_policy"
    assert writes == ["DumpFolder", "DumpCount", "DumpType"]
    assert values["DumpType"] == (2, 4)


def test_native_dumps_require_opt_in_and_valid_exception_stream(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, "read_windows_application_errors", lambda: None)
    crashes = tmp_path / "crashes"
    native = crashes / "native"
    native.mkdir(parents=True)
    fname = "nightreign-overlay-helper.exe.123.dmp"
    header = struct.pack("<4sIIIIQ", b"MDMP", 0xA793, 1, 32, 0, 0) + bytes(4)
    dump = header + struct.pack("<III", 6, 168, 44) + bytes(168)
    (native / fname).write_bytes(dump)
    (native / "nightreign-overlay-helper.exe.999.dmp").write_bytes(dump[:-1])
    (native / "other.exe.123.dmp").write_bytes(dump)
    fatal = crashes / "python-fatal-20261215T030000_000000Z-123.log"
    fatal.write_bytes(b"fatal traceback")
    fatal.with_suffix(".json").write_text('{"pid": 123}', encoding="utf-8")
    (crashes / "python-fatal-active.json").write_text("{}", encoding="utf-8")

    for include in (False, True):
        destination = tmp_path / "output.zip"
        diagnostics.create_diagnostic_archive(tmp_path, destination, "", include_native_dumps=include)
        with ZipFile(destination) as archive:
            assert archive.testzip() is None
            assert archive.read(f"crashes/{fatal.with_suffix('.json').name}") == b'{"pid": 123}'
            assert "crashes/python-fatal-active.json" not in archive.namelist()
            dumps = [name for name in archive.namelist() if name.endswith(".dmp")]
            assert dumps == ([f"crashes/native/{fname}"] if include else [])
            if include:
                assert archive.read(dumps[0]) == dump
