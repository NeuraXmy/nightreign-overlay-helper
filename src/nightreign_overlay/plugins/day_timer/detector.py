"""Port of the legacy DAY I/II/III white-mask template matcher."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QImage

from nightreign_overlay.core.images import read_cv2_image
from nightreign_overlay.plugins.capture.api import crop_rgb, hdr_to_sdr, resize_to_height

LANGUAGES = ("chs", "cht", "eng", "jp")
TEMPLATE_HEIGHT = 30
_MASK_LOWER_WHITE = np.array([0, 0, 200])
_MASK_UPPER_WHITE = np.array([179, 90, 255])
_SCALES = np.linspace(0.8, 1.2, 20)


@dataclass(frozen=True)
class DayDetectResult:
    day: int | None
    scores: tuple[float, float, float]
    seconds: float


@dataclass(frozen=True)
class _DayTemplates:
    scaled_masks: tuple[tuple[np.ndarray, ...], ...]
    # DAY II/III labels are wider than DAY I; their regions grow around the calibrated DAY I centre.
    width_ratios: tuple[float, ...]


class DayDetector:
    def __init__(self, template_dir: Path) -> None:
        self._template_dir = template_dir
        self._language: str | None = None
        self._templates: _DayTemplates | None = None

    def _templates_for(self, language: str) -> _DayTemplates | None:
        if language not in LANGUAGES:
            return None
        if language == self._language:
            return self._templates

        # Cache failed loads too: a missing resource should not trigger disk reads on every frame.
        self._language, self._templates = language, None
        masks = []
        for day in range(1, 4):
            try:
                image = read_cv2_image(self._template_dir / f"{language}_{day}.png")
            except OSError:
                return None
            masks.append(
                _white_mask(cv2.cvtColor(resize_to_height(image, TEMPLATE_HEIGHT), cv2.COLOR_BGR2RGB))
            )

        width = masks[0].shape[1]
        self._templates = _DayTemplates(
            tuple(_scale_mask(mask) for mask in masks), tuple(mask.shape[1] / width for mask in masks)
        )
        return self._templates

    def available(self, language: str) -> bool:
        return self._templates_for(language) is not None

    def detect(
        self, frame: QImage, region: QRect, language: str, threshold: float, *, hdr: bool = False
    ) -> DayDetectResult | None:
        if not region.isValid():
            return None
        templates = self._templates_for(language)
        if templates is None:
            return None
        started = time.perf_counter()
        center_x = region.x() + region.width() // 2
        scores = []
        for scaled_masks, ratio in zip(templates.scaled_masks, templates.width_ratios, strict=True):
            width = int(region.width() * ratio)
            day_region = QRect(center_x - width // 2, region.y(), width, region.height())
            image = crop_rgb(frame, day_region)
            if image is None:
                scores.append(float("inf"))
                continue
            if hdr:
                image = hdr_to_sdr(image)
            # Normalizing to the template height also keeps an accidental full-screen selection from
            # stalling the GUI thread with a native-resolution match.
            scores.append(_match_mask(_white_mask(resize_to_height(image, TEMPLATE_HEIGHT)), scaled_masks))
        # Legacy order: the first day under the threshold wins.
        day = next((index for index, score in enumerate(scores, 1) if score < threshold), None)
        return DayDetectResult(day, (scores[0], scores[1], scores[2]), time.perf_counter() - started)


def _white_mask(image: np.ndarray) -> np.ndarray:
    return cv2.inRange(cv2.cvtColor(image, cv2.COLOR_RGB2HSV), _MASK_LOWER_WHITE, _MASK_UPPER_WHITE)


def _scale_mask(mask: np.ndarray) -> tuple[np.ndarray, ...]:
    height, width = mask.shape
    return tuple(cv2.resize(mask, (int(width * scale), int(height * scale))) for scale in _SCALES)


def _match_mask(image: np.ndarray, scaled_masks: tuple[np.ndarray, ...]) -> float:
    empty_mask = cv2.countNonZero(image) == 0
    score = float("inf")
    for resized in scaled_masks:
        if resized.shape[0] > image.shape[0] or resized.shape[1] > image.shape[1]:
            continue
        if empty_mask:
            # OpenCV returns 1.0 for a zero-energy image window with TM_SQDIFF_NORMED.
            return 1.0
        score = min(score, cv2.minMaxLoc(cv2.matchTemplate(image, resized, cv2.TM_SQDIFF_NORMED))[0])
    return score
