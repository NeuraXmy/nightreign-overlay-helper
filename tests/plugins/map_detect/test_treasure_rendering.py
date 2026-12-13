"""Render individual treasure markers for both game versions."""

import pytest

from nightreign_overlay.plugins.map_detect import detector as detector_module
from nightreign_overlay.plugins.map_detect.detector import MapDetector, MapPatternMatchResult
from nightreign_overlay.plugins.map_detect.resources import GAME_VERSIONS


@pytest.mark.parametrize("version", GAME_VERSIONS)
def test_great_hollow_treasure_positions_are_scaled_and_drawn_individually(monkeypatch, version):
    detector = MapDetector(game_version=version)
    pattern = next(p for p in detector.info.patterns if p.earth_shifting == 4 and p.treasure == 8000)
    result = MapPatternMatchResult(pattern=pattern, nightlord=pattern.nightlord, score=0, error=0)
    markers = []
    monkeypatch.setattr(detector_module, "open_pil_image", lambda path, size: (path, size))

    def draw_icon(_image, position, icon):
        if icon[0] == "icons/treasure.png":
            markers.append((position, icon[1]))

    monkeypatch.setattr(detector_module, "draw_icon", draw_icon)
    monkeypatch.setattr(detector_module, "draw_text", lambda *_args, **_kwargs: None)

    detector._draw_overlay_image(result, (1500, 1500), 0)

    assert markers == [((774, 1278), (60, 48)), ((600, 898), (60, 48)), ((514, 650), (60, 48))]


@pytest.mark.parametrize("version", GAME_VERSIONS)
def test_all_packaged_patterns_have_treasure_positions(version):
    detector = MapDetector(game_version=version)
    for pattern in detector.info.patterns:
        positions = detector._treasure_positions[pattern.earth_shifting, pattern.treasure]
        assert 1 <= len(positions) <= 3
        assert all(0 <= x < 750 and 0 <= y < 750 for x, y in positions)
