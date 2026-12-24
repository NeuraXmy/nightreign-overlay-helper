"""Reading-based labels and sorting for wild bosses in manual filtering."""

from __future__ import annotations

import csv
from functools import cache, lru_cache
from unicodedata import category, normalize

from nightreign_overlay.plugins.map_detect.localization import NAMES_DIR

_SMALL_KANA = str.maketrans("ぁぃぅぇぉっゃゅょゎ", "あいうえおつやゆよわ")


@cache
def _reading_overrides() -> dict[tuple[str, str], str]:
    with (NAMES_DIR / "boss-readings.csv").open(encoding="utf-8", newline="") as stream:
        return {(row["language"], row["name"]): row["reading"] for row in csv.DictReader(stream)}


@cache
def _kana_converter():
    from pykakasi import kakasi

    return kakasi()


def _boss_reading(language: str, name: str) -> str:
    if language in ("zh_CN", "zh_TW"):
        from pypinyin import lazy_pinyin

        return _reading_overrides().get(("zh", name)) or "".join(lazy_pinyin(name))
    if language == "ja_JP":
        return _reading_overrides().get(("ja", name)) or "".join(
            part["hira"] for part in _kana_converter().convert(name)
        )
    return name


def _boss_sort_key(language: str, reading: str) -> tuple[str, str]:
    letters = "".join(char for char in reading.casefold() if char.isalnum())
    if language == "ja_JP":
        # Compare the base kana first, and use voicing and small kana as tie-breakers.
        kana = normalize("NFD", letters)
        base = "".join(char for char in kana if category(char) != "Mn").translate(_SMALL_KANA)
        return base, letters
    return letters, reading.casefold()


@lru_cache(maxsize=1024)
def boss_name_option(language: str, name: str) -> tuple[tuple[str, str], str]:
    """Cache both the comparison key and the menu label by localized name."""
    reading = _boss_reading(language, name)
    initial = reading[:1].upper()
    label = name
    if language in ("zh_CN", "zh_TW") and "A" <= initial <= "Z":
        label = f"{initial} - {name}"
    return _boss_sort_key(language, reading), label
