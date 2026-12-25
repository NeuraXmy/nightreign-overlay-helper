"""Confirm waveform candidates against a short stereo power spectrogram."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from nightreign_overlay.plugins.audio_capture.api import AUDIO_SAMPLE_RATE

FRAME_SAMPLES = AUDIO_SAMPLE_RATE // 100
CONTEXT_FRAMES = 115
LOOKAHEAD_SAMPLES = 51 * FRAME_SAMPLES
WINDOW = 384
TAPER = np.hanning(WINDOW).astype(np.float32)


def _mel_weights() -> np.ndarray:
    frequencies = np.arange(257)[:, None] * (12_000 / 512)
    limits = np.array([65, 5700])
    mel = np.linspace(*np.log10(1 + limits / 700), 42)
    edges = 700 * (10**mel - 1)
    rising = (frequencies - edges[:-2]) / np.diff(edges)[:-1]
    falling = (edges[2:] - frequencies) / np.diff(edges)[1:]
    weights = np.maximum(0, np.minimum(rising, falling))
    return (weights / weights.sum(axis=0)).astype(np.float32)


MEL = _mel_weights()
_TAPS = np.sinc(2 * 5400 / AUDIO_SAMPLE_RATE * np.arange(-32, 33)) * np.hamming(65)
_FIR = (_TAPS / _TAPS.sum()).astype(np.float32).reshape(-1, 1)


def _features(pcm: np.ndarray, has_left_padding: bool) -> np.ndarray:
    down = cv2.filter2D(pcm, -1, _FIR, borderType=cv2.BORDER_CONSTANT)[::4]
    if has_left_padding:
        down = down[8:]
    windows = np.lib.stride_tricks.sliding_window_view(down, WINDOW, axis=0)[::120]
    spectrum = np.fft.rfft(windows * TAPER, n=512, axis=-1)
    power = (spectrum.real**2 + spectrum.imag**2).mean(axis=1)
    mel = np.maximum(10 * np.log10(np.maximum(cv2.gemm(power, MEL, 1, None, 0), 1e-9)), -80)
    # Causal EMA initialized at the first frame, as in training.
    decay = np.float32(0.965) ** np.arange(len(mel), dtype=np.float32)[:, None]
    centered = mel - mel[:1]
    mean = decay * np.cumsum(np.float32(0.035) * centered / decay, axis=0)
    residual = centered - mean
    delta = np.diff(residual, axis=0, prepend=residual[:1])
    return np.stack((np.clip(residual / 20, -3, 3), np.clip(delta / 12, -3, 3)))


class BellVerifier:
    def __init__(self, model: Path) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        # Audio bell checks are infrequent; disable ORT spin-waiting so idle threads sleep immediately.
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        options.add_session_config_entry("session.inter_op.allow_spinning", "0")
        self._session = ort.InferenceSession(
            str(model), sess_options=options, providers=["CPUExecutionProvider"]
        )

    def confirm(self, pcm: np.ndarray, center: int, first_frame: int) -> bool:
        features = _features(pcm, has_left_padding=first_frame > 0)
        # Search ±80 ms at 10 ms resolution using the four stride phases.
        start = max(0, center - 16 - first_frame)
        end = min(center - first_frame, features.shape[1] - 48)
        for phase in range(start, min(start + 4, end + 1)):
            last = end - (end - phase) % 4
            batch = np.ascontiguousarray(features[None, :, phase : last + 48])
            scores = self._session.run(None, {"features": batch})[0]
            if np.any(scores >= 1.0):
                return True
        return False
