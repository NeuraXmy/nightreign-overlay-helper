"""Equivalence and regression tests for capture hot-path optimizations."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
import pytest
from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtGui import QColor, QImage

from nightreign_overlay.plugins.capture.api import _HDR_GAMMA, crop_rgb, hdr_to_sdr, normalize_image


def _legacy_crop_rgb(frame: QImage, region: QRect | None = None) -> np.ndarray | None:
    target = frame.rect() if region is None else region.translated(-frame.offset()).intersected(frame.rect())
    if target.isEmpty():
        return None
    crop = frame.copy(target).convertToFormat(QImage.Format.Format_RGB888)
    ptr = crop.constBits()
    ptr.setsize(crop.sizeInBytes())
    rows = np.frombuffer(ptr, np.uint8).reshape(crop.height(), crop.bytesPerLine())
    return rows[:, : crop.width() * 3].reshape(crop.height(), crop.width(), 3).copy()


def _legacy_hdr_to_sdr(image: np.ndarray) -> np.ndarray:
    return (np.power(image.astype(np.float32) / 255.0, 1.0 / _HDR_GAMMA) * 255).astype(np.uint8)


def _legacy_normalize_image(image: np.ndarray) -> np.ndarray:
    lab = cv2.cvtColor(image, cv2.COLOR_RGB2LAB)
    luminance, a, b = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    normalized = cv2.merge([clahe.apply(luminance), a, b])
    return cv2.cvtColor(normalized, cv2.COLOR_LAB2RGB)


def _make_patterned_qimage(width: int, height: int, fmt: QImage.Format, *, alpha: int = 255) -> QImage:
    image = QImage(width, height, fmt)
    for y in range(height):
        for x in range(width):
            color = QColor(
                (x * 37 + y * 13) % 256, (x * 19 + y * 53) % 256, (255 - x * 11 - y * 7) % 256, alpha
            )
            image.setPixelColor(x, y, color)
    return image


def test_hdr_to_sdr_lut_is_bit_exact_for_all_uint8_values_and_shapes() -> None:
    ramp = np.arange(256, dtype=np.uint8)
    for shape in [(16, 16), (16, 16, 1), (8, 8, 4), (4, 8, 8), (1, 256)]:
        arr = ramp.reshape(shape)
        expected = _legacy_hdr_to_sdr(arr)
        actual = hdr_to_sdr(arr)
        assert actual.shape == expected.shape
        assert actual.dtype == np.uint8
        assert np.array_equal(actual, expected)

    rgb = np.stack(
        [ramp.reshape(16, 16), ramp[::-1].reshape(16, 16), np.roll(ramp, 77).reshape(16, 16)], axis=-1
    )
    assert np.array_equal(hdr_to_sdr(rgb), _legacy_hdr_to_sdr(rgb))

    # Empty and non-uint8 inputs stay safe and exact.
    empty = np.empty((0, 0, 3), dtype=np.uint8)
    assert hdr_to_sdr(empty).shape == (0, 0, 3)
    int16_arr = np.array([[[0, 64, 255]]], dtype=np.int16)
    assert np.array_equal(hdr_to_sdr(int16_arr), _legacy_hdr_to_sdr(int16_arr))


@pytest.mark.parametrize(
    "fmt,alpha",
    [
        (QImage.Format.Format_RGB32, 255),
        (QImage.Format.Format_ARGB32, 255),
        (QImage.Format.Format_ARGB32, 128),
        (QImage.Format.Format_ARGB32_Premultiplied, 255),
        (QImage.Format.Format_ARGB32_Premultiplied, 128),
        (QImage.Format.Format_BGR888, 255),
        (QImage.Format.Format_RGB888, 255),
        (QImage.Format.Format_RGBA8888, 255),
        (QImage.Format.Format_RGBX8888, 255),
        (QImage.Format.Format_Grayscale8, 255),
    ],
)
@pytest.mark.parametrize("offset", [QPoint(0, 0), QPoint(-1920, -1080), QPoint(2560, -400)])
def test_crop_rgb_matches_qt_across_formats_padding_offsets_and_clamping(
    fmt: QImage.Format, alpha: int, offset: QPoint
) -> None:
    # Odd width (13) exercises 4-byte scanline padding for 3-channel formats (BGR888/RGB888).
    image = _make_patterned_qimage(13, 9, fmt, alpha=alpha)
    image.setOffset(offset)
    ox, oy = offset.x(), offset.y()

    regions = [
        None,
        QRect(ox + 2, oy + 1, 7, 5),  # interior ROI
        QRect(ox - 4, oy - 2, 10, 6),  # partially outside top-left
        QRect(ox + 9, oy + 5, 10, 10),  # partially outside bottom-right
        QRect(ox - 50, oy - 50, 10, 10),  # completely outside -> None
    ]
    for region in regions:
        expected = _legacy_crop_rgb(image, region)
        actual = crop_rgb(image, region)
        if expected is None:
            assert actual is None
        else:
            assert actual is not None
            assert actual.shape == expected.shape
            assert actual.dtype == np.uint8
            assert actual.flags["C_CONTIGUOUS"]
            assert np.array_equal(actual, expected)


@pytest.mark.parametrize(
    "fmt", [QImage.Format.Format_RGB32, QImage.Format.Format_BGR888, QImage.Format.Format_RGB888]
)
def test_crop_rgb_returns_owned_copy_detached_from_qimage(fmt: QImage.Format) -> None:
    image = _make_patterned_qimage(7, 5, fmt)
    cropped = crop_rgb(image)
    assert cropped is not None
    snapshot = cropped.copy()
    image.fill(0)
    assert np.array_equal(cropped, snapshot)


def test_normalize_image_is_bit_exact_and_thread_safe() -> None:
    rng = np.random.default_rng(42)
    sample = rng.integers(0, 256, size=(128, 128, 3), dtype=np.uint8)
    original = sample.copy()
    expected = _legacy_normalize_image(sample)
    actual = normalize_image(sample)
    assert np.array_equal(actual, expected)
    assert np.array_equal(sample, original)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(normalize_image, [sample] * 8))
    assert all(np.array_equal(result, expected) for result in results)

    empty = np.empty((0, 0, 3), dtype=np.uint8)
    assert normalize_image(empty).shape == (0, 0, 3)
