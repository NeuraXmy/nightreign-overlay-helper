"""Save map recognition issue reports for later diagnostic export."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image

from nightreign_overlay.core.paths import user_data_dir


def report_directory() -> Path:
    return user_data_dir() / "map_issue_reports"


def save_issue_report(
    game_image: np.ndarray | None,
    overlay_image: Image.Image,
    *,
    game_version: str,
    map_id: int,
    recognized_at: datetime,
    error: int | None,
) -> Path:
    stamp = recognized_at.astimezone().strftime("%Y%m%d_%H%M%S_%f")
    directory = report_directory() / stamp
    directory.mkdir(parents=True, exist_ok=True)
    if game_image is not None and game_image.size:
        Image.fromarray(game_image).convert("RGB").save(directory / "game_map.jpg", quality=95)
    overlay_image.convert("RGB").save(directory / "map_overlay.jpg", quality=95)
    (directory / "info.json").write_text(
        json.dumps(
            {
                "recorded_at": recognized_at.astimezone().isoformat(),
                "game_version": game_version,
                "map_id": map_id,
                "error": error,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return directory


def list_issue_reports() -> list[dict[str, object]]:
    root = report_directory()
    records = []
    if not root.is_dir():
        return records
    for info_path in sorted(root.glob("*/info.json"), reverse=True):
        try:
            data = json.loads(info_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                records.append(data)
        except (OSError, ValueError):
            continue
    return records
