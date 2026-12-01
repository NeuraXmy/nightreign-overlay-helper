"""Production full-map acceptance and robustness budgets on checked-in captures."""

import numpy as np
import pytest
from benchmark.benchmark_full_map import EXCLUDED_CAPTURES, benchmark
from PIL import Image, ImageEnhance, ImageFilter

from nightreign_overlay.plugins.capture.api import normalize_image
from nightreign_overlay.plugins.map_detect.detector import MapDetector, MapDetectParam, _shadow_percentile
from tests.support.paths import MAP_CAPTURE_DIR, PROJECT_ROOT


@pytest.mark.parametrize("size", [1, 2, 8, 12, 101, 160])
def test_shadow_percentile_matches_numpy_for_quantized_channels(size):
    rng = np.random.default_rng(42)
    rgb = rng.choice(np.array([0, 39, 40, 95, 96, 97, 151, 152, 153, 255], np.uint8), (size, size, 3))
    expected = np.percentile(rgb.reshape(-1, 3), 1, axis=0)
    np.testing.assert_array_equal(_shadow_percentile(rgb), expected)


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_shadow_percentile_interpolates_at_the_darkness_and_tint_cutoffs(delta):
    rgb = np.full((160, 160, 3), [98, 152, 153], dtype=np.uint8)
    rgb[1:].reshape(-1, 3)[: 256 + delta] = [96, 152, 153]
    rgb[:1].reshape(-1, 3)[:1] = [255, 96, 97]
    expected = np.percentile(rgb.reshape(-1, 3), 1, axis=0)
    np.testing.assert_array_equal(_shadow_percentile(rgb), expected)


@pytest.fixture(scope="module")
def full_map_report():
    return benchmark(MAP_CAPTURE_DIR)


@pytest.mark.parametrize(
    ("group", "count", "minimum_correct"),
    # Allow one enhancement boundary sample to vary across image library versions.
    [("original", 12, 12), ("enhanced", 216, 215), ("transparent", 288, 198), ("cropped", 180, 171)],
)
def test_full_map_robustness_keeps_acceptance_and_rejection_budgets(
    full_map_report, group, count, minimum_correct
):
    """Originals pass; enhancements and negatives must retain their acceptance/rejection budgets."""
    result = full_map_report["by_group"][group]
    assert result["count"] == count
    assert result["correct"] >= minimum_correct, result
    assert set(full_map_report["excluded_captures"]) == EXCLUDED_CAPTURES
    assert not EXCLUDED_CAPTURES.intersection(row["capture"] for row in full_map_report["rows"])


def test_full_map_public_detection_agrees_with_matcher(full_map_report):
    detector = MapDetector()
    for row in full_map_report["rows"]:
        if row["group"] != "original":
            continue
        with Image.open(MAP_CAPTURE_DIR / row["capture"]) as source:
            image = np.array(source.convert("RGB"))
        result = detector.detect(
            MapDetectParam(
                img=image,
                map_region=(0, 0, image.shape[1], image.shape[0]),
                do_match_full_map=True,
            )
        )
        assert result.is_full_map == row["predicted"], row["capture"]


@pytest.mark.parametrize(
    "path",
    sorted(path for path in MAP_CAPTURE_DIR.glob("*.jpg") if path.name not in EXCLUDED_CAPTURES),
    ids=lambda path: path.name,
)
def test_full_map_accepts_additional_enhancement_factors(path):
    """Exercise factors absent from the benchmark to avoid checking only its exact grid."""
    detector = MapDetector()
    with Image.open(path) as source:
        image = source.convert("RGB")
    images = [
        (f"{enhancer.__name__}_{factor}", enhancer(image).enhance(factor))
        for enhancer, factors in (
            (ImageEnhance.Color, (0.0, 2.5)),
            (ImageEnhance.Brightness, (0.45, 1.25)),
            (ImageEnhance.Contrast, (0.45, 1.25)),
            (ImageEnhance.Sharpness, (2.5,)),
        )
        for factor in factors
    ]
    images.append(("blur_0.75", image.filter(ImageFilter.GaussianBlur(0.75))))
    combined = ImageEnhance.Color(image).enhance(0.5)
    combined = ImageEnhance.Contrast(combined).enhance(0.8)
    images.append(("combined", ImageEnhance.Brightness(combined).enhance(0.8)))
    for name, enhanced in images:
        error = detector._match_full_map(np.array(enhanced))
        assert error <= detector.config.full_map_error_threshold, (name, error)


@pytest.mark.parametrize("name", ["game.png", "game2.png"])
@pytest.mark.parametrize("hdr", [False, True], ids=["raw", "hdr-normalized"])
def test_full_map_rejects_real_gameplay_crops_without_a_map(name, hdr):
    # Reuse real non-map scenes from the self-down detector's background captures.
    # Three crops from one image are not three independent recordings.
    with Image.open(PROJECT_ROOT / "tests/data/entertainment/self_down" / name) as source:
        image = np.asarray(source.convert("RGB"))
    detector = MapDetector()
    side = min(image.shape[:2])
    for left in (0, (image.shape[1] - side) // 2, image.shape[1] - side):
        crop = image[:, left : left + side]
        if hdr:
            crop = normalize_image(crop)
        assert detector._match_full_map(crop) > detector.config.full_map_error_threshold, (name, left)


@pytest.mark.parametrize("value", [0, 64, 128, 255])
def test_full_map_rejects_featureless_images(value):
    detector = MapDetector()
    image = np.full((200, 200, 3), value, dtype=np.uint8)
    assert detector._match_full_map(image) == float("inf")


@pytest.mark.parametrize("shape", [(0, 0, 3), (4, 4, 3), (100, 100), (100, 100, 4)])
def test_full_map_rejects_invalid_or_too_small_images(shape):
    assert MapDetector()._match_full_map(np.zeros(shape, dtype=np.uint8)) == float("inf")
