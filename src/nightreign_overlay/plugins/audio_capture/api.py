"""Shared PCM from the audio capture service."""

from dataclasses import dataclass

import numpy as np

AUDIO_SAMPLE_RATE = 48000


@dataclass(frozen=True)
class AudioCaptured:
    """Read-only float32 stereo at 48 kHz; timestamp refers to the first frame."""

    samples: np.ndarray
    captured_at: float
    stream_id: int


class AudioCaptureApi:
    def acquire_stream(self, owner: str) -> None:
        raise NotImplementedError

    def release_stream(self, owner: str) -> None:
        raise NotImplementedError
