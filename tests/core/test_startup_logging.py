"""The launch marker must reach app.log before the UI imports."""

import subprocess
import sys

import pytest

from tests.support.paths import PROJECT_ROOT


@pytest.mark.parametrize("entry", ["module", "script"])
def test_launch_marker_is_logged_before_ui_import(tmp_path, entry):
    data_dir = tmp_path / "custom-data"
    probe = """
import builtins
import os
import runpy
import sys
from pathlib import Path

from nightreign_overlay.meta import APP_NAME, APP_VERSION
from nightreign_overlay.platforms import elevation

entry, data_dir, root = sys.argv[1:]
elevation.ensure_administrator = lambda: None
original_import = builtins.__import__

def verify_launch_marker(name, *args, **kwargs):
    if name == 'qfluentwidgets':
        lines = (Path(data_dir) / 'logs' / 'app.log').read_text(encoding='utf-8').splitlines()
        assert len(lines) == 1, lines
        assert lines[0].endswith(
            '[INFO] nightreign_overlay.startup: '
            f'=== Launching {APP_NAME} {APP_VERSION} (PID {os.getpid()}) ==='
        ), lines[0]
        assert 'nightreign_overlay.app' not in sys.modules
        raise SystemExit(0)
    return original_import(name, *args, **kwargs)

builtins.__import__ = verify_launch_marker
sys.argv = ['helper.exe', '--data-dir', data_dir]
if entry == 'module':
    runpy.run_module('nightreign_overlay', run_name='__main__')
else:
    runpy.run_path(str(Path(root) / 'main.py'), run_name='__main__')
raise AssertionError('UI import was not reached')
"""
    process = subprocess.run(
        [sys.executable, "-c", probe, entry, str(data_dir), str(PROJECT_ROOT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    assert process.returncode == 0, (process.stdout, process.stderr)
