"""Lightweight tests for manual stronghold matching rules."""

from __future__ import annotations

from nightreign_overlay.plugins.map_detect import boss_names
from nightreign_overlay.plugins.map_detect.manual_catalog import (
    UNSET,
    ManualFilterCatalog,
    NamedPoint,
    PoiChoice,
)
from nightreign_overlay.plugins.map_detect.resources import MMV_2_19


def _catalog() -> ManualFilterCatalog:
    return ManualFilterCatalog.load("zh_CN")


def test_identical_base_icons_are_merged() -> None:
    catalog = _catalog()
    assert catalog.group_of(511) == catalog.group_of(40) == 40
    assert catalog.group_of(525) == catalog.group_of(34) == 34
    assert catalog.group_of(524) == catalog.group_of(38) == 38
    assert catalog.group_of(510) == catalog.group_of(41) == 41


def test_base_only_constraint_accepts_every_badge_and_impossible_base_matches_nothing() -> None:
    catalog = _catalog()
    found = None
    for earth_shifting in catalog.info.all_earth_shiftings:
        for nightlord in catalog.info.all_nightlords:
            pool = catalog.candidates(earth_shifting, nightlord, {})
            for pos in catalog.positions(earth_shifting, nightlord):
                by_base: dict[int, set[object]] = {}
                for pattern in pool:
                    base, subicon = catalog.value(pattern, pos)
                    by_base.setdefault(base, set()).add(subicon)
                for base, subicons in by_base.items():
                    if base and len(subicons) > 1:
                        found = earth_shifting, nightlord, pos, base, subicons
                        break
                if found:
                    break
            if found:
                break
        if found:
            break

    assert found is not None
    earth_shifting, nightlord, pos, base, possible_subicons = found
    base_only = catalog.candidates(earth_shifting, nightlord, {pos: PoiChoice(base, UNSET)})
    assert {catalog.value(pattern, pos)[1] for pattern in base_only} == possible_subicons
    assert catalog.candidates(earth_shifting, nightlord, {pos: PoiChoice(999999)}) == []


def test_inference_is_display_only_and_options_ignore_the_positions_own_constraint() -> None:
    catalog = _catalog()
    pattern = catalog.info.patterns[0]
    positions = catalog.positions(pattern.earth_shifting, pattern.nightlord)
    inferred = catalog.inferred([pattern], positions, {})
    assert inferred
    for pos, choice in inferred.items():
        assert choice.accepts(catalog.value(pattern, pos))

    pos = positions[0]
    possible = catalog.base_options(pattern.earth_shifting, pattern.nightlord, {}, pos)
    # An impossible current choice does not suppress valid replacement options at the same position.
    assert (
        catalog.base_options(
            pattern.earth_shifting,
            pattern.nightlord,
            {pos: PoiChoice(999999)},
            pos,
        )
        == possible
    )


def test_named_points_follow_drawn_boss_and_castle_rules_and_filter_exact_types():
    catalog = _catalog()
    for earth in sorted(catalog.info.all_earth_shiftings):
        pool = catalog.candidates(earth, None, {})
        expected = set()
        for pattern in pool:
            for pos, construct in pattern.pos_constructions.items():
                ctype = construct.type
                text = str(ctype)
                if (
                    text.startswith(("45", "46"))
                    and not text.startswith("460")
                    and (ctype == 45510 or ctype // 1000 != 45)
                    and ctype != 46780
                ):
                    expected.add(NamedPoint("boss", pos))
                elif text.startswith("494") and ctype != 49400:
                    expected.add(NamedPoint("castle", pos))
        points = catalog.named_positions(earth)
        assert set(points) == expected
        assert sum(point.kind == "castle" for point in points) <= 1
        for point in points:
            values = catalog.named_options(earth, None, {}, point)
            assert 0 not in values or values[0] == 0
            for value in values:
                matches = catalog.candidates(earth, None, {point: PoiChoice(value, None)})
                assert {p.id for p in matches} == {p.id for p in pool if catalog.value(p, point)[0] == value}
                assert catalog.named_options(earth, None, {point: PoiChoice(999999)}, point) == values
    assert not any(p.kind == "castle" for p in catalog.named_positions(4))
    assert not any(p.kind == "castle" for p in catalog.named_positions(5))


def test_named_and_poi_constraints_combine_without_inference_becoming_explicit():
    catalog = _catalog()
    pattern = catalog.info.patterns[0]
    earth, nightlord = pattern.earth_shifting, pattern.nightlord
    points = catalog.named_positions(earth, nightlord)
    point = next(p for p in points if catalog.value(pattern, p)[0])
    poi = catalog.positions(earth, nightlord)[0]
    constraints = {
        point: PoiChoice(*catalog.value(pattern, point)),
        poi: PoiChoice(*catalog.value(pattern, poi)),
    }
    candidates = catalog.candidates(earth, nightlord, constraints)
    assert pattern in candidates
    assert all(
        all(choice.accepts(catalog.value(p, pos)) for pos, choice in constraints.items()) for p in candidates
    )
    inferred = catalog.inferred([pattern], catalog.filter_positions(earth, nightlord), {})
    assert point in inferred
    assert catalog.value(pattern, point)[0] == inferred[point].base


def test_mmv_boss_wildcard_matches_the_union_of_exact_choices_at_the_same_point():
    catalog = ManualFilterCatalog.load("zh_CN", MMV_2_19)
    variants = {46512, 46513, 46514, 46515}
    earth = 0
    point = next(
        point
        for point in catalog.named_positions(earth)
        if len(variants.intersection(catalog.base_options(earth, None, {}, point))) > 1
    )
    options = catalog.named_options(earth, None, {}, point)
    (wildcard,) = (
        option
        for option in options
        if catalog.named_option_label(point, option, wildcard_tag="[任意]") == "M - [任意] 米兰达花"
    )
    reachable = variants.intersection(options)
    assert len(reachable) > 1
    matches = catalog.candidates(earth, None, {point: PoiChoice(wildcard, None)})
    assert {p.id for p in matches} == {
        p.id
        for variant in reachable
        for p in catalog.candidates(earth, None, {point: PoiChoice(variant, None)})
    }
    assert {base for p in matches for base, _ in catalog.values(p, point) if base in variants} == reachable
    assert catalog.named_options(earth, None, {point: PoiChoice(wildcard, None)}, point) == options
    for other in catalog.named_positions(earth):
        if other.kind == "castle" or not variants.intersection(catalog.base_options(earth, None, {}, other)):
            assert wildcard not in catalog.named_options(earth, None, {}, other)


def test_boss_options_use_localized_cached_keys_and_labels(monkeypatch):
    calls = []
    original = boss_names._boss_reading

    def read(language, name):
        calls.append((language, name))
        return original(language, name)

    monkeypatch.setattr(boss_names, "_boss_reading", read)
    option = boss_names.boss_name_option
    option.cache_clear()
    try:
        assert option("zh_CN", "腐败树灵")[1] == "F - 腐败树灵"
        assert option("zh_CN", "腐败树灵")[1] == "F - 腐败树灵"
        assert option("zh_TW", "腐敗樹靈")[1] == "F - 腐敗樹靈"
        assert option("zh_CN", "调香师群")[1] == "T - 调香师群"
        assert option("zh_CN", "飞龙")[0] < option("zh_CN", "腐败树灵")[0]
        assert option("ja_JP", "赤狼")[0] < option("ja_JP", "黒騎士")[0]
        assert option("ja_JP", "黒騎士")[0] < option("ja_JP", "坩堝の騎士･槍")[0]
        assert option("en_US", "Black Knight")[0] < option("en_US", "blacksmith")[0]
        assert calls.count(("zh_CN", "腐败树灵")) == 1
    finally:
        option.cache_clear()
