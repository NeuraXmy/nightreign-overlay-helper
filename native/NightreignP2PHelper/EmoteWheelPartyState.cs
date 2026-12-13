using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;

namespace NightreignP2PHelper;

internal sealed class EmoteWheelPartyState(string logPath, int gamePid, DateTime gameStarted)
{
    private const int TailBytes = 32 * 1024;
    private static readonly TimeSpan MaxAge = TimeSpan.FromSeconds(12);

    public static EmoteWheelPartyState? Find(Process game)
    {
        try
        {
            foreach (ProcessModule module in game.Modules)
            {
                if (module.ModuleName.Equals("NightreignEmoteWheel.dll", StringComparison.OrdinalIgnoreCase)
                    && Path.GetDirectoryName(module.FileName) is { } directory)
                    return new EmoteWheelPartyState(Path.Combine(directory, "EmoteSync.log"), game.Id, game.StartTime);
            }
        }
        catch (Exception ex) when (ex is Win32Exception or InvalidOperationException)
        {
            // The game may exit or deny module enumeration.
        }
        return null;
    }

    public bool IsConfirmedEmpty(DateTime now)
    {
        try
        {
            using var file = new FileStream(logPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            using (var header = new StreamReader(file, leaveOpen: true))
            {
                if (header.ReadLine()?.Split('|') is not [var started, "START", .. var start]
                    || !start.Contains($"pid={gamePid}")
                    || !TryReadTimestamp(started, out var timestamp) || timestamp < gameStarted)
                    return false;
            }

            var offset = Math.Max(0, file.Length - TailBytes);
            file.Seek(offset, SeekOrigin.Begin);
            using var tail = new StreamReader(file);
            if (offset > 0)
                tail.ReadLine();

            var empty = false;
            while (tail.ReadLine() is { } line)
            {
                var fields = line.Split('|');
                if (fields.Length < 2)
                    continue;
                if (fields[1] is "ROSTER_BOUND" or "ROSTER_RESUMED" or "ROSTER_ROOM_MATCH" or "MEMBER_BOUND" or "START")
                    empty = false;
                if (fields[1] != "NETWORK_STATE")
                    continue;

                // This heartbeat uses local wall time and is written about every five seconds.
                empty = TryReadTimestamp(fields[0], out var timestamp)
                        && now >= timestamp && now - timestamp <= MaxAge
                        && fields.Contains("transport=1") && fields.Contains("roster=0")
                        && fields.Contains("members=0") && fields.Contains("unresolved=0");
            }
            return empty;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return false;
        }
    }

    private static bool TryReadTimestamp(string value, out DateTime timestamp) =>
        DateTime.TryParseExact(value, "yyyy-MM-dd HH:mm:ss.fff", CultureInfo.InvariantCulture, DateTimeStyles.None, out timestamp);
}
