"""Short regressions for the production DAY bell detector."""

from __future__ import annotations

import numpy as np
import pytest

from nightreign_overlay.plugins.audio_capture.api import AUDIO_SAMPLE_RATE, AudioCaptured
from nightreign_overlay.plugins.day_timer.audio_detector import DayAudioDetector
from tests.support.paths import PROJECT_ROOT

_ASSETS = PROJECT_ROOT / "src/nightreign_overlay/plugins/day_timer/audio_templates"
_SAMPLES = PROJECT_ROOT / "tests/data/day_timer/bell_samples.npz"


def _detector(*, enhanced: bool = True) -> DayAudioDetector:
    model = _ASSETS / "bell_verifier.onnx" if enhanced else None
    return DayAudioDetector(_ASSETS / "reference.npz", 250, verifier_model=model)


@pytest.fixture(scope="module")
def samples():
    with np.load(_SAMPLES, allow_pickle=False) as data:
        return {name: data[name].astype(np.float32) / 32768 for name in data.files}


def _feed(engine, pcm, *, stream=1, threshold=0.5):
    return [
        hit
        for offset in range(0, len(pcm), 3719)
        for hit in engine.feed(
            AudioCaptured(pcm[offset : offset + 3719], offset / AUDIO_SAMPLE_RATE, stream), threshold
        )
    ]


@pytest.mark.parametrize(("name", "position"), [("device", 7), ("inverted", 7), ("background", 1.5)])
def test_cnn_recovers_bells_missed_by_the_waveform(samples, name, position):
    pcm = samples[name]
    assert not _feed(_detector(enhanced=False), pcm)
    [hit] = _feed(_detector(), pcm)
    assert hit.captured_at == pytest.approx(position, abs=0.02)
    assert hit.score < 0.5


def test_original_day_i_still_classified_and_background_rejected(samples):
    engine = _detector()
    [hit] = _feed(engine, samples["original"])
    assert hit.day == 1
    assert hit.score > 0.5
    assert hit.captured_at == pytest.approx(7, abs=0.002)
    assert not _feed(engine, samples["negative"], stream=2)


def test_stream_change_discards_unconfirmed_candidate(samples):
    engine = _detector()
    pcm = samples["device"]
    assert not _feed(engine, pcm[: round(7.49 * AUDIO_SAMPLE_RATE)])
    assert not _feed(engine, np.zeros((AUDIO_SAMPLE_RATE, 2), np.float32), stream=2)
    [hit] = _feed(engine, pcm, stream=3)
    assert hit.captured_at == pytest.approx(7, abs=0.02)


def test_custom_threshold_uses_waveform_and_can_restore_default_path(samples):
    engine = _detector()
    assert not _feed(engine, samples["device"], threshold=0.65)
    [hit] = _feed(engine, samples["device"])
    assert hit.captured_at == pytest.approx(7, abs=0.02)
