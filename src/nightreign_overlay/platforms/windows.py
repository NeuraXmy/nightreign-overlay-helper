"""Windows backend implemented with ctypes (no pywin32 dependency)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from nightreign_overlay.core.log import get_logger
from nightreign_overlay.platforms.base import CpuSchedulingState, PlatformBackend
from nightreign_overlay.platforms.windows_cpu_sets import apply_efficiency_cpu_sets

log = get_logger(__name__)

_HWND_TOPMOST = wintypes.HWND(-1)
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_WM_MOUSEACTIVATE = 0x0021
_MA_NOACTIVATE = 3

_user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
_shell32 = ctypes.WinDLL("shell32", use_last_error=True)  # type: ignore[attr-defined]

_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.EnumWindows.restype = wintypes.BOOL
_user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL
_shell32.IsUserAnAdmin.restype = wintypes.BOOL


class WindowsBackend(PlatformBackend):
    name = "windows"
    supports_foreground_detection = True
    supports_transparent_overlay = True
    supports_cpu_scheduling = True
    supports_nonactivating_mouse = True

    def nonactivating_mouse_result(self, event_type: bytes, address: int) -> int | None:
        if (
            event_type == b"windows_generic_MSG"
            and address
            and wintypes.MSG.from_address(address).message == _WM_MOUSEACTIVATE
        ):
            return _MA_NOACTIVATE
        return None

    def configure_cpu_scheduling(self, efficiency_only: bool) -> CpuSchedulingState:
        if not efficiency_only:
            # A new process has no assignment from the previous helper session. Do not touch
            # externally configured affinity, or even probe the optional APIs in default mode.
            return CpuSchedulingState.DEFAULT
        try:
            count = apply_efficiency_cpu_sets()
        except (AttributeError, OSError, ValueError, ctypes.ArgumentError) as exc:
            log.warning("Windows CPU scheduling unchanged; could not select efficiency cores: %s", exc)
            return CpuSchedulingState.FALLBACK
        log.info("Windows CPU scheduling: selected %d efficiency logical processors", count)
        return CpuSchedulingState.EFFICIENCY_CORES

    def foreground_window_title(self) -> str | None:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return None
        length = _user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value

    def game_window_exists(self, title: str) -> bool:
        needle = title.casefold()
        found = False

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def callback(hwnd: int, _lparam: int) -> bool:
            nonlocal found
            length = _user32.GetWindowTextLengthW(hwnd)
            if length:
                buffer = ctypes.create_unicode_buffer(length + 1)
                _user32.GetWindowTextW(hwnd, buffer, length + 1)
                if needle in buffer.value.casefold():
                    found = True
                    return False
            return True

        _user32.EnumWindows.argtypes = [type(callback), wintypes.LPARAM]
        _user32.EnumWindows(callback, 0)
        return found

    def ensure_topmost(self, window_id: int) -> None:
        flags = _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE
        if not _user32.SetWindowPos(wintypes.HWND(window_id), _HWND_TOPMOST, 0, 0, 0, 0, flags):
            log.debug("SetWindowPos(TOPMOST) failed: %d", ctypes.get_last_error())

    def is_admin(self) -> bool:
        try:
            return bool(_shell32.IsUserAnAdmin())
        except OSError:
            return False
