using NightreignP2PHelper;
using Steamworks;

var cases = new (string Name, Action Run)[]
{
    ("Invited friend without server or coplay entries", () =>
    {
        FakeSteam.Friends.AddRange([1, 2, 3]);
        FakeSteam.Connect(2);
        ExpectPeers(new SteamPeerReader(), 2);
    }),
    ("Active non-friend with stale coplay metadata", () =>
    {
        FakeSteam.CoplayPlayers.AddRange([2, 3]);
        FakeSteam.Connect(2);
        ExpectPeers(new SteamPeerReader(), 2);
    }),
    ("Candidates require an actual connection and are deduplicated", () =>
    {
        FakeSteam.Friends.AddRange([0, 1, 2, 3, 4, 5]);
        FakeSteam.ServerPlayers.Add(2);
        FakeSteam.CoplayPlayers.Add(2);
        FakeSteam.Connect(2);
        FakeSteam.Sessions[4] = new() { m_bConnectionActive = 1, m_eP2PSessionError = 1 };
        FakeSteam.Sessions[5] = new();
        ExpectPeers(new SteamPeerReader(), 2);
    }),
    ("Session survives discovery disappearance and is removed on disconnect", () =>
    {
        var reader = new SteamPeerReader();
        FakeSteam.ServerPlayers.Add(2);
        FakeSteam.Connect(2);
        ExpectPeers(reader, 2);
        FakeSteam.ServerPlayers.Clear();
        ExpectPeers(reader, 2);
        FakeSteam.Sessions.Clear();
        ExpectPeers(reader);
    }),
    ("ETW without metrics still shows a connected friend", () =>
    {
        FakeSteam.Friends.Add(2);
        FakeSteam.Connect(2);
        ExpectPeers(new SteamPeerReader(new EtwPingMonitor()), 2);
    }),
    ("A current empty mod roster suppresses P2P sessions until the roster changes", () =>
    {
        var path = Path.GetTempFileName();
        try
        {
            const string header = "2026-12-13 15:26:27.738|START|build=emote-gamepad-v12b|pid=17824";
            const string heartbeat = "2026-12-13 15:46:13.748|NETWORK_STATE|transport=1|roster=0|members=0|unresolved=0";
            var now = new DateTime(2026, 12, 13, 15, 46, 14);
            var gameStarted = new DateTime(2026, 12, 13, 15, 26, 26);
            var party = new EmoteWheelPartyState(path, 17824, gameStarted);
            var reader = new SteamPeerReader();
            FakeSteam.Friends.Add(2);
            FakeSteam.Sessions[2] = new() { m_bConnectionActive = 1, m_nRemoteIP = 1, m_nRemotePort = 27015 };
            ExpectPeers(reader, 2);
            File.WriteAllLines(path, [header, heartbeat]);
            if (!party.IsConfirmedEmpty(now) || reader.ReadPeers(party.IsConfirmedEmpty(now)).Count != 0)
                throw new Exception("A non-member Steam connection was published.");
            if (party.IsConfirmedEmpty(now.AddSeconds(15))
                || new EmoteWheelPartyState(path, 999, gameStarted).IsConfirmedEmpty(now)
                || new EmoteWheelPartyState(path, 17824, gameStarted.AddMinutes(1)).IsConfirmedEmpty(now))
                throw new Exception("A stale or unrelated log suppressed the Steam snapshot.");
            File.AppendAllLines(path, ["2026-12-13 15:46:14.000|ROSTER_BOUND|members=2"]);
            if (party.IsConfirmedEmpty(now) || reader.ReadPeers(party.IsConfirmedEmpty(now)).Count != 1)
                throw new Exception("A new roster did not restore peer discovery.");
        }
        finally
        {
            File.Delete(path);
        }
    }),
    ("Snapshots expose actual friend relationships for both connected peers", () =>
    {
        FakeSteam.Friends.Add(2);
        FakeSteam.CoplayPlayers.Add(3);
        FakeSteam.Connect(2);
        FakeSteam.Connect(3);
        var peers = new SteamPeerReader().ReadPeers();
        if (peers.Single(p => p.SteamId == "2").Relationship != 3
            || peers.Single(p => p.SteamId == "3").Relationship != 0)
            throw new Exception("Friend relationship was lost.");
    }),
};

var failures = 0;
foreach (var (name, run) in cases.Concat(CommendationTests.Cases))
{
    FakeSteam.Reset();
    try
    {
        run();
        Console.WriteLine($"PASS {name}");
    }
    catch (Exception ex)
    {
        failures++;
        Console.Error.WriteLine($"FAIL {name}: {ex.Message}");
    }
}
return failures == 0 ? 0 : 1;

static void ExpectPeers(SteamPeerReader reader, params ulong[] expected)
{
    var actual = reader.ReadPeers().Select(peer => ulong.Parse(peer.SteamId)).Order().ToArray();
    if (!actual.SequenceEqual(expected.Order()))
        throw new Exception($"Expected [{string.Join(',', expected)}], got [{string.Join(',', actual)}]");
}

namespace NightreignP2PHelper
{
    // Keep the test independent of Windows ETW and exercise the reader's no-metrics path.
    internal sealed class EtwPingMonitor
    {
        public void SyncTargets(IReadOnlyDictionary<ulong, ulong> targets) { }
        public EtwPeerMetrics? GetMetrics(ulong steamId) => null;
    }
}
