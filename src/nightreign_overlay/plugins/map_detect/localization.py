"""Map rendering translations and per-ID Chinese fallback for localized names."""

from __future__ import annotations

import csv
from pathlib import Path

from nightreign_overlay.core.i18n import FALLBACK_LANGUAGE, Translator, translator
from nightreign_overlay.plugins.map_detect.resources import VANILLA, get_data_path

I18N_DIR = Path(__file__).parent / "i18n"
NAMES_DIR = Path(get_data_path("i18n"))


def rendering_translator(language: str | None = None) -> Translator:
    localized = Translator(language or translator().language)
    localized.load_dir("map_detect", I18N_DIR)
    return localized


def load_names(
    language: str,
    directory: Path | None = None,
    *,
    game_version: str = VANILLA,
) -> dict[int, str]:
    names: dict[int, str] = {}
    version_directory = directory or (NAMES_DIR / game_version)
    directories = [version_directory] if directory else [NAMES_DIR / VANILLA]
    for code in dict.fromkeys((FALLBACK_LANGUAGE, language)):
        for names_directory in directories:
            path = names_directory / f"{code}-names.csv"
            if not path.exists():
                continue
            with path.open(encoding="utf-8-sig", newline="") as stream:
                for row in csv.DictReader(stream):
                    name = row["name"]
                    if name and name.strip():
                        names[int(row["id"])] = name
            if code == FALLBACK_LANGUAGE or path.exists():
                break
    if directory is None and game_version != VANILLA:
        for code in dict.fromkeys((FALLBACK_LANGUAGE, language)):
            path = version_directory / f"{code}-names.csv"
            if not path.exists():
                continue
            with path.open(encoding="utf-8-sig", newline="") as stream:
                for row in csv.DictReader(stream):
                    name = row["name"]
                    if name and name.strip():
                        names[int(row["id"])] = name
    return names
