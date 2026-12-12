"""Resolve self-contained map assets and legacy diagnostic output paths."""

from __future__ import annotations

from pathlib import Path

from nightreign_overlay.core.paths import user_data_dir

VANILLA = "vanilla"
MMV_2_19 = "mmv_2_19"
GAME_VERSIONS = (VANILLA, MMV_2_19)


def version_data_dir(game_version: str) -> str:
    """Return the versioned map-data directory relative to data."""
    if game_version not in GAME_VERSIONS:
        raise ValueError(f"Unsupported game version: {game_version}")
    return f"csv/{game_version}"


def terrain_ids(game_version: str) -> range:
    return range(7 if game_version == MMV_2_19 else 6)


def terrain_image(terrain: int) -> str:
    return f"maps/{terrain}.jpg"


def get_data_path(path: str) -> str:
    return str(Path(__file__).parent / "data" / path)


def get_appdata_path(filename: str) -> str:
    return str(user_data_dir() / filename)
