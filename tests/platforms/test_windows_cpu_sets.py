"""Exercise Windows CPU Sets selection and failure paths without changing the test process's policy."""

import struct
import sys
from unittest.mock import Mock

import pytest

from nightreign_overlay.platforms import CpuSchedulingState
from nightreign_overlay.platforms import windows_cpu_sets as cpu_sets
from nightreign_overlay.platforms.generic import GenericBackend


def _record(cpu_id, index, efficiency, *, group=0, flags=0, size=32):
    return struct.pack("<IIIH6B", size, 0, cpu_id, group, index, 0, 0, 0, efficiency, flags).ljust(
        size, b"\0"
    )


class _Kernel:
    def __init__(self):
        self.data = _record(212, 0, 5) + _record(319, 1, 0)
        self.process = -1
        self.error = 0
        self.mask = 0xFF
        self.existing_count = 0
        self.initial_length = None
        self.query_sizes = []
        self.GetCurrentProcess = Mock(return_value=self.process)
        self.SetProcessDefaultCpuSets = Mock(return_value=True)

    def GetSystemCpuSetInformation(self, buffer, length, required, process, flags):
        assert (process, flags) == (self.process, 0)
        self.query_sizes.append(length)
        required._obj.value = (self.initial_length or len(self.data)) if buffer is None else len(self.data)
        if length < len(self.data):
            self.error = 122
            return False
        buffer[: len(self.data)] = self.data
        return True

    def GetProcessAffinityMask(self, process, process_mask, system_mask):
        assert process == self.process
        process_mask._obj.value = self.mask
        system_mask._obj.value = 0xFF
        return True

    def GetProcessDefaultCpuSets(self, process, buffer, count, required):
        assert (process, buffer, count) == (self.process, None, 0)
        required._obj.value = self.existing_count
        self.error = 122 if self.existing_count else 0
        return not self.existing_count


@pytest.fixture
def kernel(monkeypatch):
    api = _Kernel()
    monkeypatch.setattr(cpu_sets, "_load_kernel32", lambda: api)
    monkeypatch.setattr(cpu_sets.ctypes, "get_last_error", lambda: api.error, raising=False)
    monkeypatch.setattr(cpu_sets.ctypes, "WinError", OSError, raising=False)
    return api


def test_selects_only_available_lowest_class_ids_within_existing_affinity(kernel):
    kernel.data += (
        struct.pack("<II4x", 12, 99)  # Future, unrelated record type.
        + _record(420, 2, 3, size=40)  # Intermediate class is not selected.
        + _record(302, 3, 0, flags=0x01)  # Parked; Windows can unpark normal cores.
        + _record(605, 4, 0, flags=0x02)  # Reserved for another process.
        + _record(889, 5, 0, flags=0x06)  # Reserved for this process.
        + _record(707, 6, 0, flags=0x08)  # Real time.
        + _record(104, 7, 0)  # Outside the original process affinity.
    )
    kernel.mask = 0b01111111
    kernel.initial_length = 64  # Topology grew after the initial sizing call.
    assert cpu_sets.apply_efficiency_cpu_sets() == 3
    assert kernel.query_sizes == [0, 64, len(kernel.data)]
    kernel.SetProcessDefaultCpuSets.assert_called_once()
    process, ids, count = kernel.SetProcessDefaultCpuSets.call_args.args
    assert (process, list(ids), count) == (kernel.process, [319, 302, 889], 3)


@pytest.mark.parametrize(
    ("data", "mask", "existing", "message"),
    [
        (_record(1, 0, 1) + _record(2, 1, 1), 3, 0, "distinct CPU efficiency classes"),
        (_record(1, 0, 1) + _record(2, 1, 0, group=1), 3, 0, "single process affinity mask"),
        (_record(1, 0, 1) + _record(2, 1, 0), 1, 0, "no efficiency cores"),
        (_record(1, 0, 1) + _record(2, 1, 0, flags=0x02), 3, 0, "no efficiency cores"),
        (_record(1, 0, 1) + _record(2, 1, 0), 3, 1, "already has a CPU Set assignment"),
        (struct.pack("<II", 0, 0), 3, 0, "invalid CPU Set record size"),
        (struct.pack("<II", 32, 0), 3, 0, "invalid CPU Set record size"),
        (struct.pack("<II", 8, 0), 3, 0, "incomplete CPU Set record"),
        (_record(1, 0, 1) + b"left", 3, 0, "incomplete CPU Set record header"),
    ],
)
def test_unusable_or_already_managed_topology_is_not_modified(kernel, data, mask, existing, message):
    kernel.data, kernel.mask, kernel.existing_count = data, mask, existing
    with pytest.raises(ValueError, match=message):
        cpu_sets.apply_efficiency_cpu_sets()
    kernel.SetProcessDefaultCpuSets.assert_not_called()


@pytest.mark.parametrize("initial_length", [-1, 2 * 1024 * 1024])
def test_invalid_native_buffer_size_is_never_allocated(kernel, initial_length):
    kernel.initial_length = initial_length
    with pytest.raises(ValueError, match="invalid CPU Set topology buffer length"):
        cpu_sets.apply_efficiency_cpu_sets()
    assert kernel.query_sizes == [0]
    kernel.SetProcessDefaultCpuSets.assert_not_called()


@pytest.mark.parametrize(
    "name",
    [
        "GetSystemCpuSetInformation",
        "GetProcessAffinityMask",
        "GetProcessDefaultCpuSets",
        "SetProcessDefaultCpuSets",
    ],
)
def test_native_api_error_propagates_without_attempting_a_hard_affinity_override(kernel, name):
    error = Mock(return_value=False)
    setattr(kernel, name, error)
    with pytest.raises(OSError, match=name):
        cpu_sets.apply_efficiency_cpu_sets()
    error.assert_called_once()
    if name != "SetProcessDefaultCpuSets":
        kernel.SetProcessDefaultCpuSets.assert_not_called()


@pytest.mark.skipif(sys.platform != "win32", reason="requires the Windows platform backend")
@pytest.mark.parametrize(
    "error", [AttributeError("missing API"), OSError("access denied"), ValueError("same class")]
)
def test_windows_backend_falls_back_and_never_probes_in_default_mode(monkeypatch, caplog, error):
    from nightreign_overlay.platforms import windows

    apply = Mock(side_effect=error)
    monkeypatch.setattr(windows, "apply_efficiency_cpu_sets", apply)
    backend = windows.WindowsBackend()
    assert backend.supports_cpu_scheduling
    assert backend.configure_cpu_scheduling(False) is CpuSchedulingState.DEFAULT
    apply.assert_not_called()
    assert backend.configure_cpu_scheduling(True) is CpuSchedulingState.FALLBACK
    apply.assert_called_once_with()
    assert "Windows CPU scheduling unchanged" in caplog.text
    assert str(error) in caplog.text


def test_generic_backend_does_not_offer_cpu_scheduling():
    backend = GenericBackend("macos")
    assert not backend.supports_cpu_scheduling
    assert backend.configure_cpu_scheduling(True) is CpuSchedulingState.FALLBACK
