"""Locate the common bell and classify the preceding game audio."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from nightreign_overlay.plugins.audio_capture.api import AUDIO_SAMPLE_RATE, AudioCaptured
from nightreign_overlay.plugins.day_timer.bell_verifier import (
    CONTEXT_FRAMES,
    FRAME_SAMPLES,
    LOOKAHEAD_SAMPLES,
    BellVerifier,
)

RATE = 3000
BATCH = 1290
DIRECT_THRESHOLD = 0.50
_WAVE_GATE = 0.22
_SIDE_GATE = 0.26
_CANCELLATION_RATIO = 0.85
_CANDIDATE_SPACING = 90
_STEREO_HISTORY = 2 * AUDIO_SAMPLE_RATE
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
    def __init__(self, asset: Path, template_ms: int, verifier_model: Path | None = None) -> None:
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
        self._verifier = (
            BellVerifier(verifier_model) if verifier_model is not None and template_ms == 250 else None
        )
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
        self._enhanced = None
        self._previous_side = 0.0
        self._side_pending = np.empty(0, np.float32)
        self._side_overlap = np.zeros(self._size - 1, np.float32)
        self._stereo = np.empty((0, 2), np.float32)
        self._candidates: list[tuple[int, float]] = []

    def feed(self, event: AudioCaptured, threshold: float) -> list[DayAudioHit]:
        enhanced = self._verifier is not None and threshold == DIRECT_THRESHOLD
        if event.stream_id != self._stream or enhanced != self._enhanced:
            self.reset()
            self._enhanced = enhanced
            self._stream = event.stream_id
            self._started_at = event.captured_at
        data = np.concatenate((self._remainder, event.samples)) if len(self._remainder) else event.samples
        factor = AUDIO_SAMPLE_RATE // RATE
        size = len(data) // factor * factor
        self._remainder = data[size:].copy()
        if size == 0:
            return []
        if enhanced:
            down = cv2.resize(data[:size], (2, size // 4), interpolation=cv2.INTER_AREA)
            pcm = (down[:, 0] + down[:, 1]) * np.float32(0.5)
            side = down[:, 0] - down[:, 1]
            filtered_side, self._previous_side = self._emphasize(side, self._previous_side)
            self._side_pending = np.concatenate((self._side_pending, filtered_side))
            self._stereo = np.concatenate((self._stereo, data[:size]))
        else:
            pcm = cv2.resize(data[:size], (1, size // 4), interpolation=cv2.INTER_AREA).ravel()
            self._candidates.clear()
        filtered, self._previous = self._emphasize(pcm, self._previous)
        self._history = np.concatenate((self._history, pcm.reshape(-1, 4).mean(axis=1)))
        pending = np.concatenate((self._pending, filtered))
        history_at = self._processed + len(pending) - len(self._history)
        detections: list[DayAudioHit] = []
        for start in range(0, len(pending) - BATCH + 1, BATCH):
            block = np.concatenate((self._filtered, pending[start : start + BATCH]))
            scores = self._match(block)
            first = max(0, self._last_hit + RATE, self._processed - self._size + 1)
            first += self._size - 1 - self._processed
            eligible = scores[first:]
            if eligible.size:
                index = first + int(eligible.argmax())
                score = float(scores[index])
                if score >= threshold:
                    position = self._processed + index - self._size + 1
                    detections.append(self._hit(position, score, history_at))
            if enhanced:
                side_block = np.concatenate((self._side_overlap, self._side_pending[start : start + BATCH]))
                self._side_overlap = side_block[BATCH:]
                if scores.max() < threshold:
                    self._screen(scores, block, side_block)
            self._filtered = block[BATCH:]
            self._processed += BATCH
        consumed = len(pending) // BATCH * BATCH
        self._pending = pending[consumed:].copy()
        if enhanced:
            self._side_pending = self._side_pending[consumed:].copy()
            detections.extend(self._verify_candidates(history_at))
        self._history = self._history[-(HISTORY + len(self._pending)) :].copy()
        return detections

    @staticmethod
    def _emphasize(pcm: np.ndarray, previous: float) -> tuple[np.ndarray, float]:
        filtered = pcm.copy()
        filtered[0] -= 0.85 * previous
        filtered[1:] -= 0.85 * pcm[:-1]
        return filtered.reshape(-1, 4).mean(axis=1), float(pcm[-1])

    def _hit(self, position: int, score: float, history_at: int) -> DayAudioHit:
        self._last_hit = position
        return DayAudioHit(self._classify(position - history_at), score, self._started_at + position / RATE)

    def _screen(self, scores: np.ndarray, mid: np.ndarray, side: np.ndarray) -> None:
        offset = self._processed - self._size + 1
        start = max(0, -offset)
        candidates = self._peaks(scores[start:], offset + start, _WAVE_GATE)
        if np.dot(side, side) >= 4 * _CANCELLATION_RATIO * np.dot(mid, mid):
            side_scores = self._match(side)[start:]
            for position, score in self._peaks(side_scores, offset + start, _SIDE_GATE):
                if all(abs(position - prior) > _CANDIDATE_SPACING for prior, _ in candidates):
                    candidates.append((position, score))
        self._candidates.extend(sorted(candidates))

    @staticmethod
    def _peaks(scores: np.ndarray, offset: int, gate: float) -> list[tuple[int, float]]:
        peaks = []
        for index in (int(scores.argmax()), int(scores.argmin())):
            score = abs(float(scores[index]))
            position = offset + index
            if score >= gate and all(abs(position - prior) > _CANDIDATE_SPACING for prior, _ in peaks):
                peaks.append((position, score))
        return peaks

    def _verify_candidates(self, history_at: int) -> list[DayAudioHit]:
        assert self._verifier is not None
        end = (self._processed + len(self._pending)) * (AUDIO_SAMPLE_RATE // RATE)
        stereo_at = end - len(self._stereo)
        waiting = []
        hits = []
        for position, score in self._candidates:
            if position < self._last_hit + RATE:
                continue
            if end < position * (AUDIO_SAMPLE_RATE // RATE) + LOOKAHEAD_SAMPLES:
                waiting.append((position, score))
                continue
            center = round(position * 100 / RATE)
            first_frame = max(0, center - CONTEXT_FRAMES)
            first_sample = max(0, first_frame * FRAME_SAMPLES - 32)
            if first_sample >= stereo_at and self._verifier.confirm(
                self._stereo[first_sample - stereo_at : min(end, (center + 52) * FRAME_SAMPLES) - stereo_at],
                center,
                first_frame,
            ):
                hits.append(self._hit(position, score, history_at))
        self._candidates = waiting
        self._stereo = self._stereo[-_STEREO_HISTORY:].copy()
        return hits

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
