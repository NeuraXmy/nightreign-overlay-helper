"""Locate the common bell and classify the preceding game audio."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from nightreign_overlay.plugins.audio_capture.api import AUDIO_SAMPLE_RATE, AudioCaptured

RATE = 3000
BATCH = 1290
HISTORY = 7 * RATE
REFERENCE_START = 300  # Samples before the 250 ms reference in the bundled asset.
FEATURE_STEP = 60
FEATURE_WINDOW = 256
FEATURE_PADDING = 35
FEATURE_SECONDS = 4
FEATURE_END_SECONDS = 2
MIN_CLASS_SCORE = 0.15
MIN_CLASS_MARGIN = 0.08
_WINDOW = np.hanning(FEATURE_WINDOW).astype(np.float32)


def _bands() -> np.ndarray:
    frequencies = np.fft.rfftfreq(FEATURE_WINDOW, 1 / RATE)
    edges = np.geomspace(46, RATE / 2, 35)
    bands = (frequencies[:, None] >= edges[:-1]) & (frequencies[:, None] < edges[1:])
    bands = bands[:, bands.any(axis=0)].astype(np.float32)
    return bands / bands.sum(axis=0)


_BANDS = _bands()


def spectrum_changes(pcm: np.ndarray) -> np.ndarray:
    windows = np.lib.stride_tricks.sliding_window_view(pcm, FEATURE_WINDOW)[::FEATURE_STEP]
    spectrum = np.fft.rfft(windows * _WINDOW, axis=-1)
    power = np.abs(spectrum) ** 2 @ _BANDS
    return np.diff(10 * np.log10(np.maximum(power, 1e-10)), axis=0).astype(np.float32)


@dataclass(frozen=True)
class DayAudioHit:
    day: int | None
    score: float
    captured_at: float


class DayAudioDetector:
    def __init__(self, asset: Path, template_ms: int) -> None:
        with np.load(asset, allow_pickle=False) as data:
            reference = data["bell"]
            self._features = data["features"]
            self._days = data["days"]
        self._size = round(template_ms * RATE / 1000)
        template = reference[REFERENCE_START : REFERENCE_START + self._size].copy()
        feature_shape = ((FEATURE_SECONDS * RATE - FEATURE_WINDOW) // FEATURE_STEP, _BANDS.shape[1])
        if (
            len(template) != self._size
            or self._features.shape != (len(self._days), *feature_shape)
            or set(self._days) != {1, 2, 3}
            or not np.isfinite(self._features).all()
            or not np.isfinite(template).all()
        ):
            raise ValueError("Invalid DAY audio reference data")
        template -= template.mean()
        norm = np.linalg.norm(template)
        if norm == 0:
            raise ValueError("Empty DAY bell template")
        self._fft_size = cv2.getOptimalDFTSize(BATCH + len(template) - 1)
        self._dft_input = np.zeros((1, self._fft_size), np.float32)
        self._dft_input[0, : len(template)] = template[::-1] / norm
        self._kernel = cv2.dft(self._dft_input)
        self._dft_output = np.empty_like(self._dft_input)
        self.reset()

    def reset(self) -> None:
        self._stream: int | None = None
        self._started_at = 0.0
        self._previous = 0.0
        self._remainder = np.empty((0, 2), np.float32)
        self._pending = np.empty(0, np.float32)
        self._filtered = np.zeros(self._size - 1, np.float32)
        # Raw history ends at the end of the pending audio, including any partial batch.
        self._history = np.empty(0, np.float32)
        self._processed = 0
        self._last_hit = -RATE

    def feed(self, event: AudioCaptured, threshold: float) -> list[DayAudioHit]:
        if event.stream_id != self._stream:
            self.reset()
            self._stream = event.stream_id
            self._started_at = event.captured_at
        data = np.concatenate((self._remainder, event.samples)) if len(self._remainder) else event.samples
        factor = AUDIO_SAMPLE_RATE // RATE
        size = len(data) // factor * factor
        self._remainder = data[size:].copy()
        if size == 0:
            return []
        pcm = cv2.resize(data[:size], (1, size // 4), interpolation=cv2.INTER_AREA).ravel()
        filtered = pcm.copy()
        filtered[0] -= 0.85 * self._previous
        filtered[1:] -= 0.85 * pcm[:-1]
        self._previous = float(pcm[-1])
        pcm = pcm.reshape(-1, 4).mean(axis=1)
        filtered = filtered.reshape(-1, 4).mean(axis=1)
        self._history = np.concatenate((self._history, pcm))
        pending = np.concatenate((self._pending, filtered))
        detections: list[DayAudioHit] = []
        for start in range(0, len(pending) - BATCH + 1, BATCH):
            block = np.concatenate((self._filtered, pending[start : start + BATCH]))
            scores = self._match(block)
            first_eligible = max(0, max(0, self._last_hit + RATE) - self._processed + self._size - 1)
            eligible = scores[first_eligible:]
            if eligible.size:
                index = first_eligible + int(eligible.argmax())
                score = float(scores[index])
                if score >= threshold:
                    position = self._processed + index - self._size + 1
                    self._last_hit = position
                    loc = len(self._history) - len(pending) + start + index - self._size + 1
                    detections.append(
                        DayAudioHit(self._classify(loc), score, self._started_at + position / RATE)
                    )
            self._filtered = block[BATCH:]
            self._processed += BATCH
        self._pending = pending[len(pending) // BATCH * BATCH :].copy()
        self._history = self._history[-(HISTORY + len(self._pending)) :].copy()
        return detections

    def _match(self, block: np.ndarray) -> np.ndarray:
        size = self._size
        self._dft_input[0, : len(block)] = block
        self._dft_input[0, len(block) :] = 0
        cv2.dft(self._dft_input, dst=self._dft_output)
        product = cv2.mulSpectrums(self._dft_output, self._kernel, 0)
        cv2.idft(product, dst=self._dft_input, flags=cv2.DFT_SCALE)
        corr = self._dft_input[0, size - 1 : len(block)]
        sums, squares = cv2.integral2(block[None, :], sdepth=cv2.CV_64F)
        totals = sums[1, size:] - sums[1, :-size]
        energy = squares[1, size:] - squares[1, :-size] - totals**2 / size
        return corr / np.sqrt(np.maximum(energy, 1e-12))

    def _classify(self, position: int) -> int | None:
        padding = FEATURE_STEP * FEATURE_PADDING
        end = position - FEATURE_END_SECONDS * RATE
        start = end - FEATURE_SECONDS * RATE - padding
        if start < 0:
            return None
        features = spectrum_changes(self._history[start : end + padding])
        scores = np.full(3, -1.0)
        for day, template in zip(self._days, self._features, strict=True):
            best = cv2.matchTemplate(features, template, cv2.TM_CCOEFF_NORMED).max()
            scores[day - 1] = max(scores[day - 1], best)
        order = scores.argsort()
        best, second = order[-1], order[-2]
        if scores[best] < MIN_CLASS_SCORE or scores[best] - scores[second] < MIN_CLASS_MARGIN:
            return None
        return int(best) + 1
