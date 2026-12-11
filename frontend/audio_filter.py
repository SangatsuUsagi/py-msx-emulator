from __future__ import annotations

import math
import struct
import sys
from array import array
from functools import lru_cache

from msx.boundary import AUDIO_SAMPLE_RATE


@lru_cache(maxsize=8)
def _unpacker(n: int) -> struct.Struct:
    """Cached little-endian signed-16 unpacker for an n-sample buffer.

    filter() is called with a constant buffer length per session, so caching the
    compiled Struct avoids re-parsing the format string on every frame.
    """
    return struct.Struct("<%dh" % n)

class OnePoleLowPass:
    """Stateful first-order low-pass filter for 16-bit mono PCM.

    It models the RC output stage of a real MSX. The coefficients come from
    the bilinear transform with prewarping at the cutoff, computed once at
    construction: with K = tan(pi * fc / fs), b0 = b1 = K / (1 + K) and
    a1 = (K - 1) / (1 + K). The cutoff is the machine's (the core API's
    audio_lowpass_hz()), fitted to the roll-off measured at 16 kHz on a real
    machine. Buffers are filtered sample by sample with
    y[n] = b0*x[n] + b1*x[n-1] - a1*y[n-1], carrying x[n-1] and y[n-1]
    across calls so successive buffers are continuous.

    The coefficients and recurrence use f64 (host libm); output is not
    bit-reproducible across platforms/ports. This only affects the audio output
    path — it never feeds emulation state or save-states — so it is not a
    determinism concern for the core.
    """

    def __init__(self, cutoff: float, sample_rate: int = AUDIO_SAMPLE_RATE) -> None:
        k = math.tan(math.pi * cutoff / sample_rate)
        self.cutoff = cutoff
        self.b0 = k / (1.0 + k)
        self.b1 = self.b0
        self.a1 = (k - 1.0) / (1.0 + k)
        self._x1 = 0.0
        self._y1 = 0.0

    def reset(self) -> None:
        """Clear the carried input/output history (e.g. when audio restarts)."""
        self._x1 = 0.0
        self._y1 = 0.0

    def filter(self, buf: bytes) -> bytes:
        """Return `buf` low-pass filtered; input/output are signed-16 LE mono PCM.

        The output has the same number of samples as the input. Each sample is
        rounded to the nearest integer and clipped to the signed 16-bit range.
        """
        n = len(buf) // 2
        samples = _unpacker(n).unpack(buf)
        b0, b1, a1 = self.b0, self.b1, self.a1
        x1, y1 = self._x1, self._y1

        out = array("h")
        for i in range(n):
            x0 = samples[i]
            y1 = b0 * x0 + b1 * x1 - a1 * y1
            x1 = x0

            s = int(y1 + 0.5) if y1 >= 0 else int(y1 - 0.5)
            if s > 32767:
                s = 32767
            elif s < -32768:
                s = -32768
            out.append(s)

        self._x1, self._y1 = x1, y1
        if sys.byteorder == "big":
            out.byteswap()  # the output is little-endian PCM
        return out.tobytes()
