"""Win32 window and process queries shared by capture settings."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes


def _configure_process_apis() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    """Declare process-query signatures (handles must be pointer-sized) and return the DLLs."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return user32, kernel32


def process_image_name(pid: int) -> str | None:
    """Executable file name of ``pid`` (``None`` without permission or when it exited)."""
    _user32, kernel32 = _configure_process_apis()
    process = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return None
    try:
        size = wintypes.DWORD(32768)
        path = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)):
            return None
        return path.value.replace("\\", "/").rsplit("/", 1)[-1]
    finally:
        kernel32.CloseHandle(process)


def window_pid(hwnd: int) -> int:
    user32, _kernel32 = _configure_process_apis()
    pid = wintypes.DWORD()
    if not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
        return 0
    return int(pid.value)


def _hosted_process(user32: ctypes.WinDLL, hwnd: int, host_pid: int) -> tuple[int, str] | None:
    target = None
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.EnumChildWindows.argtypes = [wintypes.HWND, callback_type, wintypes.LPARAM]
    user32.EnumChildWindows.restype = wintypes.BOOL
    class_name = ctypes.create_unicode_buffer(256)

    @callback_type
    def child(child_hwnd: int, _lparam: int) -> bool:
        nonlocal target
        user32.GetClassNameW(child_hwnd, class_name, len(class_name))
        if class_name.value == "Windows.UI.Core.CoreWindow":
            pid = window_pid(child_hwnd)
            if pid and pid != host_pid and (image := process_image_name(pid)):
                target = (pid, image)
                return False
        return True

    user32.EnumChildWindows(hwnd, child, 0)
    return target


def list_window_processes(*, resolve_hosted_apps: bool = False) -> list[tuple[str, str]]:
    """Enumerate processes owning a visible top-level window as ``(title, image name)``.

    One window per process (the topmost one), skipping tool windows and this process, sorted by
    image name. For audio capture, use the app process inside an Application Frame Host window.
    """
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    current_pid = os.getpid()
    windows: dict[int, tuple[str, str]] = {}
    images: dict[int, str] = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd: int, _lparam: int) -> bool:
        pid = window_pid(hwnd)
        if not pid or pid == current_pid or pid in windows:
            return True
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowLongW(hwnd, -20) & 0x00000080:
            return True  # WS_EX_TOOLWINDOW
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        if pid not in images:
            images[pid] = process_image_name(pid) or ""
        image = images[pid]
        if resolve_hosted_apps and image.casefold() == "applicationframehost.exe":
            hosted = _hosted_process(user32, hwnd, pid)
            if hosted is None:
                return True
            pid, image = hosted
        windows.setdefault(pid, (buffer.value, image))
        return True

    user32.EnumWindows.argtypes = [type(callback), wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.EnumWindows(callback, 0)
    return sorted(windows.values(), key=lambda entry: (entry[1].casefold(), entry[0].casefold()))
