"""Collect local evidence for playtime and post-match commendations.

The default mode only reads the application log, the commendation journal, the
Steam ActiveUser registry value, and the process list. It does not open game
processes, start NightreignP2PHelper, attach ETW, or contact Steam.

``--probe`` checks direct HTTP access. ``--app-probe`` runs the app's playtime
service including its browser fallback. Both probes require the game to be closed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

STEAM_ID = re.compile(r"7656119\d{10}")
INTERESTING = re.compile(
    r"p2p_latency|steam_recovery|commend|playtime|拒绝访问|Crashed|helper_error|game_exited",
    re.IGNORECASE,
)
APP_ID = "2622380"


def active_account() -> str:
    if sys.platform != "win32":
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess") as key:
            account = winreg.QueryValueEx(key, "ActiveUser")[0]
        if type(account) is int and 0 < account <= 0xFFFFFFFF:
            return str(76561197960265728 + account)
    except OSError:
        return ""
    return ""


def process_names() -> dict[str, list[int]]:
    """Image names and PIDs only. This does not open process handles."""
    wanted = {
        "nightreign.exe": "nightreign",
        "steam.exe": "steam",
        "nightreignp2phelper.exe": "p2p_helper",
        "nightreignoverlayhelper.exe": "overlay",
    }
    found: dict[str, list[int]] = {name: [] for name in wanted.values()}
    if sys.platform != "win32":
        return found
    import csv
    import subprocess

    completed = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    for row in csv.reader(completed.stdout.splitlines()):
        if len(row) < 2:
            continue
        key = wanted.get(row[0].lower())
        if key and row[1].isdigit():
            found[key].append(int(row[1]))
    return found


def log_excerpt(path: Path, limit: int) -> list[str]:
    if not path.is_file():
        return []
    matched = [
        line.rstrip("\n")
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
        if INTERESTING.search(line)
    ]
    return matched[-limit:]


def commendation_journal(root: Path) -> list[dict[str, str]]:
    if not root.is_dir():
        return []
    rows = []
    for path in sorted(root.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rows.append({"file": path.name, "state": "unreadable"})
            continue
        rows.append(
            {
                "file": path.name,
                "state": str(record.get("state", "")),
                "attempted_at": str(record.get("attempted_at", "")),
                "cooldown_until": str(record.get("cooldown_until", "")),
            }
        )
    return rows


def default_paths() -> tuple[Path, Path]:
    appdata = os.environ.get("APPDATA", "")
    local = os.environ.get("LOCALAPPDATA", "")
    log = Path(appdata) / "NightreignOverlayHelper" / "logs" / "app.log"
    journal = Path(local) / "NightreignOverlayHelper" / "identity" / "commendations"
    return log, journal


def collect_local(log_path: Path, journal: Path, limit: int) -> dict:
    return {
        "collected_at": datetime.now(UTC).isoformat(),
        "mode": "local",
        "network": "not_contacted",
        "active_account_present": bool(active_account()),
        "processes": process_names(),
        "log_path": str(log_path),
        "log_exists": log_path.is_file(),
        "log_excerpt": log_excerpt(log_path, limit),
        "commendation_dir": str(journal),
        "commendation_records": commendation_journal(journal),
        "note": "Copy the SteamID from the teammate tooltip and run --app-probe after quitting the game.",
    }


def _signals(html: str) -> dict[str, int | bool]:
    lowered = html.lower()
    return {
        "bytes": len(html.encode("utf-8")),
        "recent_game": lowered.count("recent_game"),
        "game_info_details": lowered.count("game_info_details"),
        "app_id_mentions": html.count(APP_ID),
        "community_app_link": f"steamcommunity.com/app/{APP_ID}" in lowered,
        "relative_app_link": f"/app/{APP_ID}" in lowered,
        "store_app_link": f"store.steampowered.com/app/{APP_ID}" in lowered,
        "hrs_on_record": "hrs on record" in lowered or "hr on record" in lowered,
        "hours_on_record": "hours on record" in lowered,
        "comment_thread_global": "g_rgcommentthreads" in lowered,
        "private_profile_marker": "profile_private_info" in lowered or "this profile is private" in lowered,
    }


def probe(steam_ids: list[str], processes: dict[str, list[int]]) -> dict:
    if processes["nightreign"]:
        raise SystemExit("nightreign.exe 正在运行，已拒绝访问 Steam。请在本局结束后再使用 --probe。")
    src = Path(__file__).resolve().parents[1] / "src"
    sys.path.insert(0, str(src))
    from nightreign_overlay.core.steam import valid_steam_id
    from nightreign_overlay.plugins.p2p_latency.public_playtime import parse_public_playtime

    rows = []
    for steam_id in steam_ids:
        row: dict = {"steam_id": steam_id, "valid": valid_steam_id(steam_id)}
        if not row["valid"]:
            rows.append(row)
            continue
        url = f"https://steamcommunity.com/profiles/{steam_id}/?l=english"
        request = urllib.request.Request(
            url,
            headers={
                "Accept-Language": "en-US,en;q=0.8",
                "User-Agent": "NightreignOverlayHelper/1.0",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                body = response.read(2 * 1024 * 1024 + 1)
                text = body.decode("utf-8", errors="replace")
                minutes = parse_public_playtime(body[: 2 * 1024 * 1024])
                row.update(
                    {
                        "http_status": response.status,
                        "final_url_host": urlparse(response.geturl()).hostname,
                        "parser_minutes": minutes,
                        "signals": _signals(text),
                    }
                )
        except urllib.error.HTTPError as exc:
            row["error"] = f"http_{exc.code}"
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
        rows.append(row)
    return {
        "collected_at": datetime.now(UTC).isoformat(),
        "mode": "probe",
        "profiles": rows,
    }


def main() -> int:
    log_path, journal = default_paths()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, default=log_path)
    parser.add_argument("--journal", type=Path, default=journal)
    parser.add_argument("--limit", type=int, default=80)
    parser.add_argument("--output", type=Path, default=Path(".tmp/steam-social-diagnostic.json"))
    parser.add_argument(
        "--app-probe",
        metavar="STEAMID64",
        help="Test the overlay's actual playtime service, including its browser fallback",
    )
    parser.add_argument(
        "--probe",
        nargs="+",
        metavar="STEAMID64",
        help="After the match only: anonymously fetch these public profiles",
    )
    args = parser.parse_args()
    report = collect_local(args.log, args.journal, args.limit)
    if args.probe or args.app_probe:
        report.update(mode="probe", network="requested")
    if args.app_probe:
        if report["processes"]["nightreign"]:
            parser.error("请在退出游戏后运行 --app-probe。")
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from PyQt6.QtCore import QCoreApplication, QTimer

        from nightreign_overlay.core.steam import valid_steam_id
        from nightreign_overlay.plugins.p2p_latency.models import P2PPeer
        from nightreign_overlay.plugins.p2p_latency.playtime import PlaytimeService

        target = args.app_probe
        if not valid_steam_id(target):
            parser.error("无效的 SteamID64")
        app = QCoreApplication([])
        service = PlaytimeService()

        def on_result(results):
            if target in results and results[target].state != "loading":
                QTimer.singleShot(0, app.quit)

        service.resultsChanged.connect(on_result)
        service.set_peers([P2PPeer(target, "", None, None, "", "connected")])
        service.set_enabled(True)
        QTimer.singleShot(30_000, app.quit)
        app.exec()
        result = service.results[target]
        report["app_probe"] = {"steam_id": target, "state": result.state, "minutes": result.minutes}
        print(json.dumps(report["app_probe"]))
        service.stop()
    if args.probe:
        report["probe"] = probe(args.probe, report["processes"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    processes = report["processes"]
    print(f"已写入 {args.output}")
    print("进程: " + ", ".join(f"{name}={len(pids)}" for name, pids in processes.items()))
    print(f"日志摘录 {len(report['log_excerpt'])} 行，留言记录 {len(report['commendation_records'])} 条")
    if not args.probe and not args.app_probe:
        print("本次没有访问 Steam。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
