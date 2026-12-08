# DAY audio reference data

`reference.npz` contains a 3 kHz pre-emphasized bell feature and 15 arrays of short-time frequency-band changes, labeled DAY I, II or III. The arrays were derived from the four recordings described in the [experiment notes](../../../../../docs/development/experiments/day-timer-audio-2026-12-06.md). The bell feature comes from DAY II in the first recording, with extra samples for the template length control. The input recordings are kept locally.

`bell_verifier.onnx` is the 3,493-parameter CPU model from the follow-up recording comparison. The training set used nine events from the first three recordings in the experiment notes, plus gameplay background, and the fourth recording was used to calibrate the cascade. It consumes two channels of log-Mel features (band-normalized power and its first difference) computed from the mean power of the two stereo channels. It is enabled for the calibrated default waveform settings (250 ms at 0.50).
