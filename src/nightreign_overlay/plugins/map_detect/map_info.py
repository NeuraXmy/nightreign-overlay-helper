"""Legacy map CSV model, coordinate transforms and possible-POI indexes."""

from __future__ import annotations

import csv
from collections.abc import Iterator
from dataclasses import dataclass, field

Position = tuple[int, int]

STD_MAP_SIZE = (750, 750)
DEMON_MERCHANT_TYPE = 49400

# 可用于识别的POI建筑类型列表前缀
POI_CONSTRUCTS = [
    30,
    32,
    34,
    37,
    38,
    40,
    41,
    50,
    5110,
    510,
    52,
    5358,
    5359,
    5367,
    5368,
]
# 大空洞地下区域坐标
TGH_UNDERGROUND_COORDS = [1160, 1159, 1107, 1110, 1153, 1175, 1174, 1103, 1164]


@dataclass(frozen=True)
class ConstructCategories:
    pois: dict[int, int]
    bosses: set[int]
    castles: set[int]
    boss_icons: dict[int, str]
    optional_icon_types: frozenset[int] = frozenset()

    @classmethod
    def load(cls, path: str, missing_icons_path: str | None = None) -> ConstructCategories:
        with open(path, encoding="utf-8", newline="") as stream:
            rows = {int(row["type"]): row for row in csv.DictReader(stream)}
        optional_icon_keys: set[int] = set()
        if missing_icons_path is not None:
            with open(missing_icons_path, encoding="utf-8", newline="") as stream:
                optional_icon_keys = {int(row["poi"]) for row in csv.DictReader(stream)}
        pois = {ctype: int(row["poi"]) for ctype, row in rows.items() if row["poi"]}
        return cls(
            pois=pois,
            bosses={ctype for ctype, row in rows.items() if row["boss"] == "1"},
            castles={ctype for ctype, row in rows.items() if row["castle"] == "1"},
            boss_icons={ctype: row["icon"] for ctype, row in rows.items() if row["icon"]},
            optional_icon_types=frozenset(ctype for ctype, key in pois.items() if key in optional_icon_keys),
        )


@dataclass
class Construct:
    type: int
    is_display: bool = True
    is_underground: bool = False
    pos_index: int | None = None
    pos: Position | None = None


@dataclass
class MapPattern:
    id: int
    nightlord: int
    earth_shifting: int
    day1_boss: int
    day1_extra_boss: int
    day1_pos: Position
    day2_boss: int
    day2_extra_boss: int
    day2_pos: Position
    day2_pos_idx: int
    treasure: int
    rot_rew: int
    event_value: int
    event_flag: int
    evpat_value: int
    evpat_flag: int
    pos_constructions: dict[Position, Construct]
    overlapping_constructions: dict[Position, list[Construct]] = field(default_factory=dict)

    def constructions(self) -> Iterator[tuple[Position, Construct]]:
        for pos, construct in self.pos_constructions.items():
            for other in self.overlapping_constructions.get(pos, ()):
                yield pos, other
            yield pos, construct

    def constructions_at(self, pos: Position) -> Iterator[Construct]:
        if construct := self.pos_constructions.get(pos):
            yield construct
        yield from reversed(self.overlapping_constructions.get(pos, ()))


@dataclass
class MapInfo:
    name_dict: dict[int, str]
    pos_dict: dict[int, Position]
    tgh_pos_dict: dict[int, Position]
    patterns: list[MapPattern]

    all_earth_shiftings: set[int]
    all_nightlords: set[int]

    all_poi_pos: dict[tuple[int, int], set[Position]]
    all_poi_construct_type: dict[tuple[int, int], set[int]]
    possible_poi_types: dict[tuple[int, int, Position], set[int]]
    categories: ConstructCategories | None = None

    def is_boss_type(self, ctype: int) -> bool:
        return ctype in self.categories.bosses if self.categories else is_boss_type(ctype)

    def is_castle_type(self, ctype: int) -> bool:
        return ctype in self.categories.castles if self.categories else is_castle_type(ctype)

    def get_name(self, map_id: int) -> str | None:
        return self.name_dict.get(map_id)


def is_boss_type(ctype: int) -> bool:
    text = str(ctype)
    return (
        text.startswith(("45", "46"))
        and not text.startswith("460")
        and (ctype == 45510 or ctype // 1000 != 45)
        and ctype != 46780
    )


def is_castle_type(ctype: int) -> bool:
    return str(ctype).startswith("494") and ctype != 49400


def original_to_std_coord(p: tuple[float, float]) -> Position:
    """
    游戏原始坐标转换为程序标准坐标
    """
    return (
        int((p[0] - 907.5537109) / 6.045 + 127.26920918617023),
        int((p[1] - 1571.031006) / 6.045 + 242.71771372340424),
    )


def tgh_original_to_std_coord(p: tuple[float, float]) -> Position:
    """
    大空洞游戏原始坐标转换为程序标准坐标
    """
    return (
        int(((p[0] * 1.0186 - 306 - 907.5537109) / 6.045 + 127.26920918617023) * 1.23 - 6),
        int(((p[1] * 1.0186 - 260 - 1571.031006) / 6.045 + 242.71771372340424) * 1.23 - 55),
    )


def load_treasure_positions(path: str) -> dict[tuple[int, int], list[Position]]:
    positions: dict[tuple[int, int], list[Position]] = {}
    with open(path, encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            terrain = int(row["terrain"])
            distribution = int(row["distribution_id"])
            point = (float(row["pixel_x"]), float(row["pixel_y"]))
            transform = tgh_original_to_std_coord if terrain == 4 else original_to_std_coord
            positions.setdefault((terrain, distribution), []).append(transform(point))
    return positions


def load_map_info(
    map_patterns_csv_path: str,
    constructs_csv_path: str,
    names_csv_path: str,
    positions_csv_path: str,
    *,
    categories: ConstructCategories | None = None,
) -> MapInfo:
    with open(names_csv_path, encoding="utf-8") as f:
        f.readline()
        reader = csv.reader(f)
        name_dict = {int(row[0]): row[1] for row in reader}

    with open(positions_csv_path, encoding="utf-8") as f:
        f.readline()
        reader = csv.reader(f)
        pos_dict, tgh_pos_dict = {}, {}
        for row in reader:
            x, y = float(row[7]), float(row[8])
            pos_dict[int(row[0])] = original_to_std_coord((x, y))
            tgh_pos_dict[int(row[0])] = tgh_original_to_std_coord((x, y))

    all_poi_construct_ctypes: set[int] = set()
    not_poi_construct_ctypes: set[int] = set()
    if categories:
        all_poi_construct_ctypes.update(categories.pois)

    with open(constructs_csv_path, encoding="utf-8") as f:
        f.readline()
        reader = csv.reader(f)
        map_construct_dict: dict[int, list[Construct]] = {}
        for row in reader:
            map_id = int(row[1])
            ctype = int(row[2])
            construct = Construct(
                type=ctype,
                pos_index=int(row[4]),
                is_display=(row[3] == "1"),
                is_underground=(int(row[4]) in TGH_UNDERGROUND_COORDS),
            )
            map_construct_dict.setdefault(map_id, []).append(construct)
            # 顺便统计POI实际出现的建筑类型
            if (
                categories is None
                and ctype not in all_poi_construct_ctypes
                and ctype not in not_poi_construct_ctypes
            ):
                if any(str(ctype).startswith(str(prefix)) for prefix in POI_CONSTRUCTS):
                    all_poi_construct_ctypes.add(ctype)
                else:
                    not_poi_construct_ctypes.add(ctype)

    with open(map_patterns_csv_path, encoding="utf-8") as f:
        f.readline()
        reader = csv.reader(f)
        patterns: list[MapPattern] = []
        for row in reader:
            pattern_pos_dict = pos_dict if int(row[2]) != 4 else tgh_pos_dict
            patterns.append(
                MapPattern(
                    id=int(row[0]),
                    nightlord=int(row[1]),
                    earth_shifting=int(row[2]),
                    treasure=int(row[4]),
                    event_value=int(row[5]),
                    event_flag=int(row[6]),
                    evpat_value=int(row[7]),
                    evpat_flag=int(row[8]),
                    rot_rew=int(row[9]),
                    day1_boss=int(row[10]),
                    day1_pos=pattern_pos_dict[int(row[11])],
                    day2_boss=int(row[12]),
                    day2_pos=pattern_pos_dict[int(row[13])],
                    day2_pos_idx=int(row[13]),
                    day1_extra_boss=int(row[14]),
                    day2_extra_boss=int(row[15]),
                    pos_constructions={},
                )
            )
            for c in map_construct_dict.get(int(row[0]), []):
                c.pos = pattern_pos_dict[c.pos_index]
                pattern = patterns[-1]
                previous = pattern.pos_constructions.get(c.pos)
                if categories and previous is not None:
                    pattern.overlapping_constructions.setdefault(c.pos, []).append(previous)
                pattern.pos_constructions[c.pos] = c

    # 收集所有可能的POI建筑位置和类型
    all_earth_shiftings: set[int] = set()
    all_nightlords: set[int] = set()
    all_poi_pos: dict[tuple[int, int], set[Position]] = {}  # [earth_shifting, nightlord] -> set[pos]
    all_poi_construct_type: dict[tuple[int, int], set[int]] = {}  # [earth_shifting, nightlord] -> set[type]
    possible_poi_types: dict[
        tuple[int, int, Position], set[int]
    ] = {}  # [earth_shifting, nightlord, pos] -> set[type]
    pools: dict[tuple[int, int], list[MapPattern]] = {}
    for pattern in patterns:
        es, nightlord = pattern.earth_shifting, pattern.nightlord
        pools.setdefault((es, nightlord), []).append(pattern)
        all_earth_shiftings.add(es)
        all_nightlords.add(nightlord)
        for _, construct in pattern.constructions():
            if construct.type in all_poi_construct_ctypes:
                if pattern.earth_shifting == 4 and construct.is_underground:
                    continue  # 大空洞地下建筑不纳入POI
                all_poi_pos.setdefault((es, nightlord), set()).add(construct.pos)
                all_poi_construct_type.setdefault((es, nightlord), set()).add(construct.type)
                possible_poi_types.setdefault((es, nightlord, construct.pos), set()).add(construct.type)

    # Include the blank class if any pattern can show this position without an icon.
    optional_icon_types = categories.optional_icon_types if categories else frozenset()
    for es, nightlord, pos in possible_poi_types:
        all_poi_construct_type[(es, nightlord)].add(0)
        if any(
            not any(
                c.type in all_poi_construct_ctypes
                and c.type not in optional_icon_types
                and not (categories and es == 4 and c.is_underground)
                for c in pattern.constructions_at(pos)
            )
            for pattern in pools[(es, nightlord)]
        ):
            possible_poi_types[(es, nightlord, pos)].add(0)

    return MapInfo(
        name_dict=name_dict,
        pos_dict=pos_dict,
        tgh_pos_dict=tgh_pos_dict,
        patterns=patterns,
        all_earth_shiftings=all_earth_shiftings,
        all_nightlords=all_nightlords,
        all_poi_pos=all_poi_pos,
        all_poi_construct_type=all_poi_construct_type,
        possible_poi_types=possible_poi_types,
        categories=categories,
    )
