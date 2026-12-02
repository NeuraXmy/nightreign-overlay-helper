"""Optional Windows CPU Sets support, loaded only when the helper opts in."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from struct import Struct

# SYSTEM_CPU_SET_INFORMATION records are variable-sized. Only read the documented prefix
# through AllFlags, leaving the reserved fields and allocation tag to the OS.
_HEADER = Struct("<II")
_CPU_SET = Struct("<IIIH6B")
_CPU_SET_TYPE = 0
_ALLOCATED = 0x02
_ALLOCATED_TO_TARGET = 0x04
_REALTIME = 0x08
_ERROR_INSUFFICIENT_BUFFER = 122
_MAX_TOPOLOGY_BYTES = 1024 * 1024


@dataclass(frozen=True)
class _CpuSet:
    id: int
    group: int
    index: int
    efficiency_class: int
    flags: int


def _read_cpu_sets(data: bytes) -> list[_CpuSet]:
    sets = []
    offset = 0
    while offset < len(data):
        remaining = len(data) - offset
        if remaining < _HEADER.size:
            raise ValueError("incomplete CPU Set record header")
        size, kind = _HEADER.unpack_from(data, offset)
        if not _HEADER.size <= size <= remaining:
            raise ValueError("invalid CPU Set record size")
        if kind == _CPU_SET_TYPE:
            if size < _CPU_SET.size:
                raise ValueError("incomplete CPU Set record")
            _, _, cpu_id, group, index, _, _, _, efficiency, flags = _CPU_SET.unpack_from(data, offset)
            sets.append(_CpuSet(cpu_id, group, index, efficiency, flags))
        offset += size
    return sets


def _load_kernel32() -> ctypes.WinDLL:
    # Resolving these exports at import time would prevent older Windows versions from starting.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetSystemCpuSetInformation.argtypes = [
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
        wintypes.HANDLE,
        wintypes.ULONG,
    ]
    kernel.GetSystemCpuSetInformation.restype = wintypes.BOOL
    mask_ptr = ctypes.POINTER(ctypes.c_size_t)  # PDWORD_PTR, not PDWORD, on Windows x64.
    kernel.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, mask_ptr, mask_ptr]
    kernel.GetProcessAffinityMask.restype = wintypes.BOOL
    uint_ptr = ctypes.POINTER(wintypes.ULONG)
    kernel.GetProcessDefaultCpuSets.argtypes = [wintypes.HANDLE, uint_ptr, wintypes.ULONG, uint_ptr]
    kernel.GetProcessDefaultCpuSets.restype = wintypes.BOOL
    kernel.SetProcessDefaultCpuSets.argtypes = [wintypes.HANDLE, uint_ptr, wintypes.ULONG]
    kernel.SetProcessDefaultCpuSets.restype = wintypes.BOOL
    return kernel


def _query_topology(kernel: ctypes.WinDLL, process: int) -> list[_CpuSet]:
    buffer = None
    capacity = 0
    required = wintypes.ULONG()
    for _ in range(3):
        if kernel.GetSystemCpuSetInformation(buffer, capacity, ctypes.byref(required), process, 0):
            if buffer is None or not 0 < required.value <= capacity:
                raise ValueError("empty or invalid CPU Set topology")
            return _read_cpu_sets(buffer[: required.value])
        error = ctypes.get_last_error()
        if error != _ERROR_INSUFFICIENT_BUFFER:
            raise ctypes.WinError(error, "GetSystemCpuSetInformation failed")
        if not capacity < required.value <= _MAX_TOPOLOGY_BYTES:
            raise ValueError("invalid CPU Set topology buffer length")
        capacity = required.value
        buffer = ctypes.create_string_buffer(capacity)
    raise ValueError("CPU Set topology changed repeatedly while being read")


def apply_efficiency_cpu_sets() -> int:
    """Apply the lowest heterogeneous efficiency class to this process; fail without changing affinity."""
    kernel = _load_kernel32()
    process = kernel.GetCurrentProcess()
    sets = _query_topology(kernel, process)
    classes = {cpu.efficiency_class for cpu in sets}
    if len(classes) < 2:
        raise ValueError("Windows did not report distinct CPU efficiency classes")

    # GetProcessAffinityMask cannot provide an effective mask for every processor group.
    # Leave an ambiguous multi-group configuration alone rather than choosing an unusable set.
    if len({cpu.group for cpu in sets}) != 1 or any(
        cpu.index >= ctypes.sizeof(ctypes.c_size_t) * 8 for cpu in sets
    ):
        raise ValueError("CPU topology cannot be checked against a single process affinity mask")
    process_mask, system_mask = ctypes.c_size_t(), ctypes.c_size_t()
    if not kernel.GetProcessAffinityMask(process, ctypes.byref(process_mask), ctypes.byref(system_mask)):
        raise ctypes.WinError(ctypes.get_last_error(), "GetProcessAffinityMask failed")

    efficiency_class = min(classes)  # Higher classes are faster but less energy efficient.
    ids = [
        cpu.id
        for cpu in sets
        if cpu.efficiency_class == efficiency_class
        and process_mask.value & (1 << cpu.index)
        and not cpu.flags & _REALTIME
        and (not cpu.flags & _ALLOCATED or cpu.flags & _ALLOCATED_TO_TARGET)
    ]
    if not ids:
        raise ValueError("no efficiency cores are available within this process's current CPU affinity")

    # Do not replace any CPU Sets already assigned by an external tool. A zero-length probe
    # returns ERROR_INSUFFICIENT_BUFFER with a nonzero count if the process already has sets.
    assigned = wintypes.ULONG()
    if not kernel.GetProcessDefaultCpuSets(process, None, 0, ctypes.byref(assigned)):
        error = ctypes.get_last_error()
        if error != _ERROR_INSUFFICIENT_BUFFER or not assigned.value:
            raise ctypes.WinError(error, "GetProcessDefaultCpuSets failed")
    if assigned.value:
        raise ValueError("the process already has a CPU Set assignment")

    cpu_ids = (wintypes.ULONG * len(ids))(*ids)
    if not kernel.SetProcessDefaultCpuSets(process, cpu_ids, len(ids)):
        raise ctypes.WinError(ctypes.get_last_error(), "SetProcessDefaultCpuSets failed")
    return len(ids)
