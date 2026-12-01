using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

// Only queries Windows memory accounting. Does not request VM_READ/VM_WRITE,
// copy target memory, suspend a process, or enumerate the game's address space.
public static class OverlayMemorySnapshot
{
    private const uint QueryInformation = 0x0400;
    private const uint MemCommit = 0x1000;
    private const uint MemPrivate = 0x20000;
    private const uint MemMapped = 0x40000;
    private const uint MemImage = 0x1000000;
    private const uint HotkeyMessage = 0x0312;
    private const int HotkeyId = 0x4E52;
    private const int MaxPages = 2 * 1024 * 1024;

    public sealed class Bucket
    {
        public ulong CommittedRegionBytes { get; internal set; }
        public ulong ResidentBytes { get; internal set; }
        public ulong NonShareableResidentBytes { get; internal set; }
    }

    public sealed class Snapshot
    {
        public DateTime CapturedUtc { get; internal set; }
        public DateTime ProcessStartUtc { get; internal set; }
        public int ProcessId { get; internal set; }
        public long DurationMs { get; internal set; }
        public ulong WorkingSetBeforeBytes { get; internal set; }
        public ulong WorkingSetAfterBytes { get; internal set; }
        public ulong PrivateCommitBeforeBytes { get; internal set; }
        public ulong PrivateCommitAfterBytes { get; internal set; }
        public ulong ClassifiedResidentBytes { get; internal set; }
        public Dictionary<string, Bucket> ByRegion { get; internal set; }
        public Dictionary<string, Bucket> ByImage { get; internal set; }
        public Dictionary<string, Bucket> ByMappedFile { get; internal set; }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MemoryBasicInformation
    {
        public IntPtr BaseAddress;
        public IntPtr AllocationBase;
        public uint AllocationProtect;
        public uint PartitionIdAndPadding;
        public UIntPtr RegionSize;
        public uint State;
        public uint Protect;
        public uint Type;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct SystemInfo
    {
        public uint ProcessorInfo;
        public uint PageSize;
        public IntPtr MinimumAddress;
        public IntPtr MaximumAddress;
        public UIntPtr ActiveProcessorMask;
        public uint NumberOfProcessors;
        public uint ProcessorType;
        public uint AllocationGranularity;
        public ushort ProcessorLevel;
        public ushort ProcessorRevision;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct WorkingSetExInformation
    {
        public IntPtr Address;
        public UIntPtr Attributes;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MemoryCounters
    {
        public uint Size;
        public uint PageFaultCount;
        public UIntPtr PeakWorkingSetSize;
        public UIntPtr WorkingSetSize;
        public UIntPtr QuotaPeakPagedPoolUsage;
        public UIntPtr QuotaPagedPoolUsage;
        public UIntPtr QuotaPeakNonPagedPoolUsage;
        public UIntPtr QuotaNonPagedPoolUsage;
        public UIntPtr PagefileUsage;
        public UIntPtr PeakPagefileUsage;
        public UIntPtr PrivateUsage;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Message
    {
        public IntPtr Window;
        public uint Id;
        public UIntPtr WParam;
        public IntPtr LParam;
        public uint Time;
        public int X;
        public int Y;
        public uint Private;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr OpenProcess(uint access, bool inheritHandle, int processId);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr process);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetProcessTimes(IntPtr process, out long creation, out long exit,
        out long kernel, out long user);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool QueryFullProcessImageName(IntPtr process, uint flags, StringBuilder name, ref uint size);

    [DllImport("kernel32.dll")]
    private static extern void GetNativeSystemInfo(out SystemInfo info);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern UIntPtr VirtualQueryEx(IntPtr process, IntPtr address,
        out MemoryBasicInformation info, UIntPtr size);

    [DllImport("psapi.dll", SetLastError = true)]
    private static extern bool GetProcessMemoryInfo(IntPtr process, ref MemoryCounters counters, uint size);

    [DllImport("psapi.dll", SetLastError = true)]
    private static extern bool QueryWorkingSetEx(IntPtr process, [In, Out] WorkingSetExInformation[] pages, uint size);

    [DllImport("psapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern uint GetMappedFileName(IntPtr process, IntPtr address, StringBuilder name, uint size);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool RegisterHotKey(IntPtr window, int id, uint modifiers, uint key);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool UnregisterHotKey(IntPtr window, int id);

    [DllImport("user32.dll")]
    private static extern bool PeekMessage(out Message message, IntPtr window, uint min, uint max, uint remove);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern uint MsgWaitForMultipleObjectsEx(uint count, IntPtr handles, uint milliseconds,
        uint wakeMask, uint flags);

    private static Win32Exception Error(string api)
    {
        int code = Marshal.GetLastWin32Error();
        return new Win32Exception(code, api + " failed (Win32 " + code + "): " + new Win32Exception(code).Message);
    }

    private static MemoryCounters ReadCounters(IntPtr process)
    {
        MemoryCounters counters = new MemoryCounters();
        counters.Size = (uint)Marshal.SizeOf(typeof(MemoryCounters));
        if (!GetProcessMemoryInfo(process, ref counters, counters.Size)) throw Error("GetProcessMemoryInfo");
        return counters;
    }

    private static Bucket GetBucket(Dictionary<string, Bucket> buckets, string name)
    {
        Bucket value;
        if (!buckets.TryGetValue(name, out value)) buckets.Add(name, value = new Bucket());
        return value;
    }

    private static void Add(Bucket bucket, ulong committed, ulong resident, ulong nonShareable)
    {
        bucket.CommittedRegionBytes += committed;
        bucket.ResidentBytes += resident;
        bucket.NonShareableResidentBytes += nonShareable;
    }

    public static Snapshot Capture(int processId)
    {
        if (!Environment.Is64BitProcess) throw new PlatformNotSupportedException("Use 64-bit PowerShell.");
        IntPtr process = OpenProcess(QueryInformation, false, processId);
        if (process == IntPtr.Zero) throw Error("OpenProcess");
        try
        {
            StringBuilder path = new StringBuilder(32768);
            uint length = (uint)path.Capacity;
            if (!QueryFullProcessImageName(process, 0, path, ref length)) throw Error("QueryFullProcessImageName");
            if (!String.Equals(Path.GetFileName(path.ToString()), "nightreign-overlay-helper.exe", StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Target is not nightreign-overlay-helper.exe.");
            long creation, exit, kernel, user;
            if (!GetProcessTimes(process, out creation, out exit, out kernel, out user)) throw Error("GetProcessTimes");

            DateTime capturedUtc = DateTime.UtcNow;
            Stopwatch time = Stopwatch.StartNew();
            MemoryCounters before = ReadCounters(process);
            Dictionary<string, Bucket> byRegion = new Dictionary<string, Bucket>(StringComparer.OrdinalIgnoreCase);
            foreach (string category in new[] { "image", "mapped", "private", "other" }) GetBucket(byRegion, category);
            Dictionary<string, Bucket> byImage = new Dictionary<string, Bucket>(StringComparer.OrdinalIgnoreCase);
            Dictionary<string, Bucket> byMappedFile = new Dictionary<string, Bucket>(StringComparer.OrdinalIgnoreCase);
            Dictionary<IntPtr, string> fileNames = new Dictionary<IntPtr, string>();
            StringBuilder fileName = new StringBuilder(2048);
            SystemInfo system;
            GetNativeSystemInfo(out system);
            ulong pageSize = system.PageSize;
            ulong address = (ulong)system.MinimumAddress.ToInt64();
            ulong maximum = (ulong)system.MaximumAddress.ToInt64();
            UIntPtr infoSize = (UIntPtr)(uint)Marshal.SizeOf(typeof(MemoryBasicInformation));
            uint entrySize = (uint)Marshal.SizeOf(typeof(WorkingSetExInformation));
            WorkingSetExInformation[] pages = new WorkingSetExInformation[8192];
            ulong scannedPages = 0;
            ulong totalResident = 0;
            while (address <= maximum)
            {
                if (time.Elapsed.TotalSeconds >= 10)
                    throw new InvalidOperationException("Snapshot exceeded the scan time budget; no partial result saved.");
                MemoryBasicInformation region;
                if (VirtualQueryEx(process, new IntPtr((long)address), out region, infoSize) == UIntPtr.Zero)
                    throw Error("VirtualQueryEx");
                ulong start = (ulong)region.BaseAddress.ToInt64();
                ulong size = region.RegionSize.ToUInt64();
                ulong next = checked(start + size);
                if (next <= address) throw new InvalidOperationException("Non-advancing memory region.");
                address = next;
                if (region.State != MemCommit) continue;

                string category = region.Type == MemImage ? "image" : region.Type == MemMapped ? "mapped"
                    : region.Type == MemPrivate ? "private" : "other";
                ulong resident = 0;
                ulong nonShareable = 0;
                for (ulong offset = 0; offset < size;)
                {
                    int count = (int)Math.Min((ulong)pages.Length, (size - offset + pageSize - 1) / pageSize);
                    scannedPages += (uint)count;
                    if (scannedPages > MaxPages || time.Elapsed.TotalSeconds >= 10)
                        throw new InvalidOperationException("Snapshot exceeded the scan budget; no partial result saved.");
                    for (int i = 0; i < count; i++, offset += pageSize)
                    {
                        pages[i].Address = new IntPtr((long)(start + offset));
                        pages[i].Attributes = UIntPtr.Zero;
                    }
                    if (!QueryWorkingSetEx(process, pages, (uint)count * entrySize)) throw Error("QueryWorkingSetEx");
                    for (int i = 0; i < count; i++)
                    {
                        ulong flags = pages[i].Attributes.ToUInt64();
                        if ((flags & 1) == 0) continue;  // Valid/resident
                        resident += pageSize;
                        if ((flags & (1UL << 15)) == 0) nonShareable += pageSize;
                    }
                }
                Add(GetBucket(byRegion, category), size, resident, nonShareable);
                totalResident += resident;
                if (region.Type == MemImage || region.Type == MemMapped)
                {
                    string name;
                    if (!fileNames.TryGetValue(region.AllocationBase, out name))
                    {
                        fileName.Clear();
                        uint chars = GetMappedFileName(process, region.BaseAddress, fileName, (uint)fileName.Capacity);
                        name = chars == 0 || chars >= fileName.Capacity ? null : Path.GetFileName(fileName.ToString());
                        fileNames.Add(region.AllocationBase, name);
                    }
                    Dictionary<string, Bucket> files = region.Type == MemImage ? byImage : byMappedFile;
                    string unnamed = region.Type == MemImage ? "(unresolved image)" : "(anonymous or unresolved mapping)";
                    Add(GetBucket(files, String.IsNullOrEmpty(name) ? unnamed : name), size, resident, nonShareable);
                }
            }

            MemoryCounters after = ReadCounters(process);
            if (!GetProcessTimes(process, out creation, out exit, out kernel, out user)) throw Error("GetProcessTimes");
            if (exit != 0) throw new InvalidOperationException("Assistant exited during snapshot.");
            return new Snapshot {
                CapturedUtc = capturedUtc, ProcessStartUtc = DateTime.FromFileTimeUtc(creation), ProcessId = processId,
                DurationMs = time.ElapsedMilliseconds, WorkingSetBeforeBytes = before.WorkingSetSize.ToUInt64(),
                WorkingSetAfterBytes = after.WorkingSetSize.ToUInt64(), PrivateCommitBeforeBytes = before.PrivateUsage.ToUInt64(),
                PrivateCommitAfterBytes = after.PrivateUsage.ToUInt64(), ClassifiedResidentBytes = totalResident,
                ByRegion = byRegion, ByImage = byImage, ByMappedFile = byMappedFile
            };
        }
        finally { CloseHandle(process); }
    }

    public static void EnableHotkey(uint virtualKey)
    {
        // MOD_CONTROL | MOD_ALT | MOD_NOREPEAT. Windows posts a message on key press.
        if (!RegisterHotKey(IntPtr.Zero, HotkeyId, 0x4003, virtualKey)) throw Error("RegisterHotKey");
    }

    public static bool WaitForHotkey()
    {
        uint status = MsgWaitForMultipleObjectsEx(0, IntPtr.Zero, 1000, 0x0080, 0x0004);
        if (status == 0xFFFFFFFF) throw Error("MsgWaitForMultipleObjectsEx");
        return ConsumeHotkeys();
    }

    public static bool ConsumeHotkeys()
    {
        bool seen = false;
        Message message;
        while (PeekMessage(out message, IntPtr.Zero, HotkeyMessage, HotkeyMessage, 1))
            seen |= message.WParam.ToUInt64() == HotkeyId;
        return seen;
    }

    public static void DisableHotkey() { UnregisterHotKey(IntPtr.Zero, HotkeyId); }
}
