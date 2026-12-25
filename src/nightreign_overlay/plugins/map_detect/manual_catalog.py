"""Pure POI, boss and castle constraints for manual map filtering (no Qt)."""

from __future__ import annotations

import csv
import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum

from PIL import Image

from nightreign_overlay.plugins.map_detect.boss_names import boss_name_option
from nightreign_overlay.plugins.map_detect.detector import (
    SUBICON_IMAGES,
    Attribute,
    Condition,
    PoiCategoryInfo,
    build_poi_categories,
    load_default_map_info,
    poi_key_for,
    poi_subicon_for,
)
from nightreign_overlay.plugins.map_detect.map_info import MapInfo, MapPattern, Position
from nightreign_overlay.plugins.map_detect.resources import VANILLA, get_data_path, version_data_dir

EMPTY = 0  # Base group meaning "no stronghold"; matches the detector's empty POI category.
NONE: None = None  # Explicitly require the stronghold to have no badge.

Subicon = Attribute | Condition | None


class Unset(Enum):
    UNSET = "unset"


UNSET = Unset.UNSET  # Badge not chosen: any badge (or none) matches the base.


@dataclass(frozen=True)
class NamedPoint:
    kind: str  # "boss" or "castle"; independent of a POI at the same coordinate.
    pos: Position


@dataclass(frozen=True)
class PoiChoice:
    base: int  # Base-icon group, or EMPTY.
    subicon: Subicon | Unset = UNSET

    def accepts(self, value: tuple[int, Subicon]) -> bool:
        base, subicon = value
        return base == self.base and (self.subicon is UNSET or subicon == self.subicon)


class ManualFilterCatalog:
    """Stronghold values per map pattern, with identical base icons merged into one group."""

    def __init__(
        self,
        info: MapInfo,
        all_poi_images: Mapping[int, Image.Image],
        poi_cate_info: Mapping[int, PoiCategoryInfo],
        *,
        language: str = "zh_CN",
        game_version: str = VANILLA,
    ) -> None:
        self.info = info
        self.language = language
        self.poi_cate_info = poi_cate_info
        # Negative option IDs are local to the catalog. Actual Boss IDs and EMPTY are nonnegative.
        self._wildcard_names: dict[int, str] = {}
        self._wildcard_by_boss: dict[int, int] = {}
        path = get_data_path(f"{version_data_dir(game_version)}/boss_wildcards.csv")
        with open(path, encoding="utf-8-sig", newline="") as stream:
            for option, row in enumerate(csv.DictReader(stream), start=1):
                members = [int(value) for value in row["boss_ids"].split()]
                if not members:
                    raise ValueError(f"{path}: wildcard group without Boss IDs")
                for member in members:
                    if not info.is_boss_type(member) or member in self._wildcard_by_boss:
                        raise ValueError(f"{path}: invalid or repeated wildcard Boss ID {member}")
                    self._wildcard_by_boss[member] = -option
                self._wildcard_names[-option] = row.get(language) or row["zh_CN"]
        # Same rule as the detector's pattern scoring: non-POI constructions count as empty.
        self._poi_types = frozenset(all_poi_images)
        self._group_of: dict[int, int] = {0: EMPTY}
        groups: dict[bytes, int] = {}
        for key in sorted(k for k in poi_cate_info if k != 0):
            image = poi_cate_info[key].base_image
            digest = hashlib.md5(repr(image.size).encode() + image.tobytes()).digest()
            self._group_of[key] = groups.setdefault(digest, key)
        self._pools: dict[tuple[int | None, int | None], list[MapPattern]] = {}

    @classmethod
    def load(cls, language: str, game_version: str = VANILLA) -> ManualFilterCatalog:
        info = load_default_map_info(language, game_version)
        all_poi_images, poi_cate_info = build_poi_categories(info)
        return cls(info, all_poi_images, poi_cate_info, language=language, game_version=game_version)

    # Values and choices -------------------------------------------------------------------------

    def group_of(self, poi_key: int) -> int:
        return self._group_of[poi_key]

    def groups(self) -> list[int]:
        """Every non-empty base group, by group id."""
        return sorted({group for group in self._group_of.values() if group != EMPTY})

    def base_image(self, group: int) -> Image.Image:
        return self.poi_cate_info[group].base_image

    @staticmethod
    def subicon_image(subicon: Attribute | Condition) -> Image.Image:
        return SUBICON_IMAGES[subicon]

    def value(self, pattern: MapPattern, pos: Position | NamedPoint) -> tuple[int, Subicon]:
        return next(iter(self.values(pattern, pos)))

    def values(self, pattern: MapPattern, pos: Position | NamedPoint) -> tuple[tuple[int, Subicon], ...]:
        if isinstance(pos, NamedPoint):
            predicate = self.info.is_boss_type if pos.kind == "boss" else self.info.is_castle_type
            return tuple((c.type, None) for c in pattern.constructions_at(pos.pos) if predicate(c.type)) or (
                (EMPTY, None),
            )
        return tuple(
            (self.choice_from_ctype(c.type).base, poi_subicon_for(self.info, c.type))
            for c in pattern.constructions_at(pos)
            if c.type in self._poi_types
            and not (self.info.categories and pattern.earth_shifting == 4 and c.is_underground)
        ) or ((EMPTY, None),)

    def choice_from_ctype(self, ctype: int) -> PoiChoice:
        """Explicit choice equivalent to a recognized construct type."""
        if ctype == 0:
            return PoiChoice(EMPTY, None)
        poi_key = poi_key_for(self.info, ctype)
        if poi_key is None or poi_key not in self._group_of:
            return PoiChoice(EMPTY, None)
        return PoiChoice(self._group_of[poi_key], poi_subicon_for(self.info, ctype))

    # Queries ------------------------------------------------------------------------------------

    def _pool(self, earth_shifting: int | None, nightlord: int | None) -> list[MapPattern]:
        key = (earth_shifting, nightlord)
        if key not in self._pools:
            self._pools[key] = [
                pattern
                for pattern in self.info.patterns
                if (earth_shifting is None or pattern.earth_shifting == earth_shifting)
                and (nightlord is None or pattern.nightlord == nightlord)
            ]
        return self._pools[key]

    def positions(self, earth_shifting: int, nightlord: int | None) -> list[Position]:
        nightlords = self.info.all_nightlords if nightlord is None else (nightlord,)
        positions: set[Position] = set()
        for nl in nightlords:
            positions.update(self.info.all_poi_pos.get((earth_shifting, nl), set()))
        return sorted(positions)

    def all_positions(self) -> list[Position]:
        return sorted({pos for positions in self.info.all_poi_pos.values() for pos in positions})

    def named_positions(
        self, earth_shifting: int | None = None, nightlord: int | None = None
    ) -> list[NamedPoint]:
        patterns = self.info.patterns if earth_shifting is None else self._pool(earth_shifting, nightlord)
        points = set()
        for pattern in patterns:
            for pos, construct in pattern.constructions():
                if self.info.is_boss_type(construct.type):
                    points.add(NamedPoint("boss", pos))
                elif self.info.is_castle_type(construct.type):
                    points.add(NamedPoint("castle", pos))
        return sorted(points, key=lambda point: (point.kind, point.pos))

    def filter_positions(self, earth_shifting: int, nightlord: int | None) -> list[Position | NamedPoint]:
        return [*self.positions(earth_shifting, nightlord), *self.named_positions(earth_shifting, nightlord)]

    def named_options(
        self,
        earth_shifting: int,
        nightlord: int | None,
        explicit: Mapping[Position | NamedPoint, PoiChoice],
        point: NamedPoint,
    ) -> list[int]:
        values = self.base_options(earth_shifting, nightlord, explicit, point)
        if point.kind == "boss":
            wildcards = {self._wildcard_by_boss[value] for value in values if value in self._wildcard_by_boss}
            return sorted(
                [*values, *wildcards],
                key=lambda value: (value != EMPTY, self._boss_name_option(value)[0], value),
            )
        return sorted(values, key=lambda value: (self.info.get_name(value) or "", value))

    def _boss_name_option(self, value: int) -> tuple[tuple[str, str], str]:
        return boss_name_option(self.language, self.boss_name(value))

    def is_boss_wildcard(self, value: int) -> bool:
        return value in self._wildcard_names

    def boss_wildcard_for(self, boss: int) -> int | None:
        return self._wildcard_by_boss.get(boss)

    def boss_wildcard_members(self, wildcard: int) -> list[int]:
        return sorted(
            (boss for boss, group in self._wildcard_by_boss.items() if group == wildcard),
            key=lambda boss: (self._boss_name_option(boss)[0], boss),
        )

    def boss_name(self, value: int) -> str:
        return self._wildcard_names.get(value) or self.info.get_name(value) or str(value)

    def named_option_label(self, point: NamedPoint, value: int, *, wildcard_tag: str = "") -> str:
        if point.kind == "boss":
            label = self._boss_name_option(value)[1]
            if self.is_boss_wildcard(value) and wildcard_tag:
                name = self._wildcard_names[value]
                return f"{label.removesuffix(name)}{wildcard_tag} {name}"
            return label
        return self.info.get_name(value) or str(value)

    def candidates(
        self,
        earth_shifting: int | None,
        nightlord: int | None,
        explicit: Mapping[Position | NamedPoint, PoiChoice],
        exclude: Position | NamedPoint | None = None,
    ) -> list[MapPattern]:
        constraints = [(pos, choice) for pos, choice in explicit.items() if pos != exclude]
        return [
            pattern
            for pattern in self._pool(earth_shifting, nightlord)
            if all(
                any(
                    choice.accepts(value)
                    or (
                        choice.base < 0
                        and isinstance(pos, NamedPoint)
                        and pos.kind == "boss"
                        and self._wildcard_by_boss.get(value[0]) == choice.base
                    )
                    for value in self.values(pattern, pos)
                )
                for pos, choice in constraints
            )
        ]

    def base_options(
        self,
        earth_shifting: int,
        nightlord: int | None,
        explicit: Mapping[Position | NamedPoint, PoiChoice],
        pos: Position | NamedPoint,
    ) -> list[int]:
        """Bases still possible at ``pos`` ignoring its own choice; EMPTY first when possible."""
        bases = {
            base
            for pattern in self.candidates(earth_shifting, nightlord, explicit, exclude=pos)
            for base, _ in self.values(pattern, pos)
        }
        return sorted(bases, key=lambda base: (base != EMPTY, base))

    def subicon_options(
        self,
        earth_shifting: int,
        nightlord: int | None,
        explicit: Mapping[Position | NamedPoint, PoiChoice],
        pos: Position | NamedPoint,
        base: int,
    ) -> list[Subicon]:
        """Badges still possible for ``base`` at ``pos``; ``None`` (no badge) first when possible."""
        subicons = {
            subicon
            for pattern in self.candidates(earth_shifting, nightlord, explicit, exclude=pos)
            for value_base, subicon in self.values(pattern, pos)
            if value_base == base
        }
        return sorted(subicons, key=_subicon_order)

    def inferred(
        self,
        candidates: Iterable[MapPattern],
        positions: Iterable[Position | NamedPoint],
        explicit: Mapping[Position | NamedPoint, PoiChoice],
    ) -> dict[Position | NamedPoint, PoiChoice]:
        """Display-only values every candidate agrees on; never feed these back as constraints.

        Unset positions get a unique base (and its badge when that is unique too); explicit positions
        whose badge is unset get a unique badge.
        """
        candidates = list(candidates)
        if not candidates:
            return {}
        result: dict[Position | NamedPoint, PoiChoice] = {}
        for pos in positions:
            choice = explicit.get(pos)
            if choice is not None and choice.subicon is not UNSET:
                continue
            values = {value for pattern in candidates for value in self.values(pattern, pos)}
            bases = {base for base, _ in values}
            if len(bases) != 1:
                continue
            base = bases.pop()
            subicons = {subicon for _, subicon in values}
            subicon = subicons.pop() if len(subicons) == 1 else UNSET
            if choice is None or subicon is not UNSET:
                result[pos] = PoiChoice(base, subicon)
        return result


def _subicon_order(subicon: Subicon) -> tuple[int, int]:
    if subicon is None:
        return (0, 0)
    return (1 if isinstance(subicon, Attribute) else 2, subicon.value)
