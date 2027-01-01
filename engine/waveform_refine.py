"""Local, full-overlap waveform correlation for a nominated offset."""

import numpy as np
from scipy import signal


def bandpass(samples, rate):
    sos = signal.butter(3, [125, min(3300, rate * .45)], fs=rate,
                        btype="bandpass", output="sos")
    return signal.sosfilt(sos, samples).astype(np.float32)


def rolling_variance(samples, width):
    sums = np.r_[0., np.cumsum(samples, dtype=np.float64)]
    squares = np.r_[0., np.cumsum(np.square(samples), dtype=np.float64)]
    return squares[width:] - squares[:-width] - (sums[width:] - sums[:-width]) ** 2 / width


def valid_ncc(haystack, needle):
    """Index i places needle[0] at haystack[i]; both windows fully overlap."""
    width = len(needle)
    if width == 0 or len(haystack) < width:
        return np.empty(0)
    centered = needle - needle.mean()
    energy = float(np.dot(centered, centered))
    if energy < width * 1e-10:
        return np.zeros(len(haystack) - width + 1)
    variance = rolling_variance(haystack, width)
    corr = np.abs(signal.correlate(haystack, centered, mode="valid", method="fft"))
    return np.divide(corr, np.sqrt(np.maximum(variance * energy, 1e-20)),
                     out=np.zeros_like(corr), where=variance >= width * 1e-10)


def match_window(reference, item, reference_start, item_start, rate):
    """Return signed start offset in seconds, peak and nearby competitor."""
    scores = valid_ncc(bandpass(reference, rate), bandpass(item, rate))
    if not len(scores):
        return None
    lag = int(scores.argmax())
    guard = round(.0125 * rate)
    competitor = max(scores[:max(0, lag - guard)].max(initial=0),
                     scores[lag + guard + 1:].max(initial=0))
    return reference_start + lag / rate - item_start, float(scores[lag]), float(competitor)
