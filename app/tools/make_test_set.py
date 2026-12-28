"""Resampling and room simulation for synthetic practice speech."""

from __future__ import annotations

import numpy as np
import soxr

RATE, WIDTH, CHANNELS = 16000, 2, 1
COLOURATION_HZ = list(range(0, 8001, 250))
COLOURATION_DB = [
    -0.5, 2.4, 7.1, 6.5, 2.0, 2.0, 1.5, 0.2, 1.2, -0.9, -6.3,
    -8.5, -8.3, -5.7, -5.7, -9.1, -15.2, -15.7, -16.0, -13.9, -12.2,
    -11.6, -11.3, -8.7, -8.2, -10.3, -13.4, -16.1, -17.7, -13.6, -14.8,
    -14.4, -11.0,
]
NOISE_SPECTRUM_DB = [
    10.3, 11.9, 6.5, 5.5, 3.4, 0.6, -0.9, -1.4, -2.0, -2.4, -3.5,
    -5.2, -6.0, -6.3, -6.7, -7.0, -7.0, -7.4, -8.5, -9.8, -10.1,
    -11.3, -11.7, -11.7, -11.5, -11.9, -11.9, -12.2, -13.1, -14.6, -15.1,
    -15.7, -17.0,
]


def resample(pcm_bytes, rate):
    """Piper speaks at 22.05 kHz and the Echo wants 16 kHz.

    The bridge resamples Piper's output the same way for every reply it plays,
    so the set goes through the path the product uses rather than around it.
    """
    if rate == RATE:
        return pcm_bytes
    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
    converted = soxr.resample(samples, rate, RATE)
    return np.clip(converted, -32768, 32767).astype(np.int16).tobytes()


def frame_levels(samples, frame=320):
    """Frame-by-frame root-mean-square, the unit both measurements above use.

    Twenty milliseconds is short enough that a frame is inside or outside a
    syllable rather than averaging over both, which is what makes the ninetieth
    percentile a speech level rather than a speech-and-pauses level.
    """
    usable = samples[:len(samples) // frame * frame]
    if len(usable) == 0:
        return np.array([0.0])
    return np.sqrt((usable.reshape(-1, frame) ** 2).mean(axis=1))


def apply_magnitude(samples, gains_db):
    """Filter by a magnitude response given on the COLOURATION_HZ grid.

    Zero-phase, done in one transform over the whole utterance. Phase is not
    what is being reproduced here and an utterance is a few seconds long, so
    there is nothing to be gained from a causal filter.
    """
    spectrum = np.fft.rfft(samples)
    freqs = np.fft.rfftfreq(len(samples), 1.0 / RATE)
    gain = 10 ** (np.interp(freqs, COLOURATION_HZ, gains_db) / 20.0)
    return np.fft.irfft(spectrum * gain, len(samples))
