"""Equivalence tests for vectorized POI CNN patch extraction."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from nightreign_overlay.plugins.map_detect.poi_cnn import _extract_padded_crops


@pytest.mark.parametrize("shape", [(120, 140, 3), (120, 140, 4), (120, 140), (120, 140, 1)])
def test_poi_cnn_numpy_padded_crops_match_pil_bit_for_bit(shape: tuple[int, ...]) -> None:
    rng = np.random.default_rng(7)
    image = rng.integers(0, 256, size=shape, dtype=np.uint8)
    # Cover interior points plus all four edges/corners where 64x64 crops require black padding.
    positions = [(0, 0), (15, 20), (70, 60), (139, 119), (130, 5)]

    pil_source = image[:, :, 0] if image.ndim == 3 and image.shape[2] == 1 else image
    pil_rgb = Image.fromarray(pil_source).convert("RGB")
    expected = np.stack([np.asarray(pil_rgb.crop((x - 32, y - 32, x + 32, y + 32))) for x, y in positions])
    actual = _extract_padded_crops(image, positions)

    assert actual.shape == expected.shape
    assert actual.dtype == np.uint8
    assert np.array_equal(actual, expected)
