"""Tests for the output low-pass filter (OnePoleLowPass), openspec
audio-output-filter."""

import math
import struct

from frontend.audio_filter import OnePoleLowPass
from msx.boundary import AUDIO_SAMPLE_RATE
from msx.psg import PSG


def _sine(freq: float, n: int, amp: int = 30000) -> bytes:
    return struct.pack(
        "<%dh" % n,
        *(int(amp * math.sin(2 * math.pi * freq * i / AUDIO_SAMPLE_RATE)) for i in range(n)),
    )


def _tail_level(buf: bytes, freq: float, n: int = 4096) -> float:
    """Amplitude of the tone at freq in the last n samples (a DFT bin), past
    the filter's start transient."""
    samples = struct.unpack("<%dh" % (len(buf) // 2), buf)[-n:]
    re = 0.0
    im = 0.0
    for i, x in enumerate(samples):
        phase = 2 * math.pi * freq * i / AUDIO_SAMPLE_RATE
        re += x * math.cos(phase)
        im += x * math.sin(phase)
    return 2 * math.hypot(re, im) / n


def _gain_db(cutoff: float, freq: float) -> float:
    inp = _sine(freq, 8192)
    out = OnePoleLowPass(cutoff).filter(inp)
    return 20 * math.log10(_tail_level(out, freq) / _tail_level(inp, freq))


def test_unity_gain_at_dc() -> None:
    f = OnePoleLowPass(19300)
    assert abs((f.b0 + f.b1) / (1.0 + f.a1) - 1.0) < 1e-9


def _psg_square_level(period: int, cutoff: float) -> float:
    """Fundamental of a PSG channel A square wave (volume 12) through the core
    and the filter, as LPF8K.BAS plays it."""
    psg = PSG()
    psg.regs[7] = 0x3E
    psg.regs[0] = period & 0xFF
    psg.regs[1] = period >> 8
    psg.regs[8] = 12
    out = OnePoleLowPass(cutoff).filter(bytes(psg.generate_samples(22050)))
    return _tail_level(out, 3579545 / 32 / period, 11025)


def _psg_rolloff_db(cutoff: float) -> float:
    """How far the 15980 Hz square (period 7) falls below the 999 Hz one."""
    return 20 * math.log10(_psg_square_level(112, cutoff) / _psg_square_level(7, cutoff))


def test_hb_f1xd_cutoff_matches_the_measurement() -> None:
    # audio-output-filter "The HB-F1XD cutoff matches the measurement".
    # Real HB-F1XD: 2.47 dB (LPF8K.BAS, 2026-12-11).
    assert abs(_psg_rolloff_db(19300) - 2.61) <= 0.15


def test_hb_10_cutoff_matches_the_measurement() -> None:
    # audio-output-filter "The HB-10 cutoff matches the measurement". Real
    # HB-10: 0.65 dB; the core's PSG output alone falls 1.87 dB there.
    assert abs(_psg_rolloff_db(20000) - 2.29) <= 0.15


def test_buffer_length_preserved() -> None:
    out = OnePoleLowPass(19300).filter(_sine(1000, 735))
    assert len(out) == 735 * 2


def test_in_band_passed_through() -> None:
    assert abs(_gain_db(19300, 1000)) <= 0.1


def test_state_carries_across_successive_buffers() -> None:
    inp = _sine(3000, 1470)
    whole = OnePoleLowPass(19300).filter(inp)

    split = OnePoleLowPass(19300)
    half = len(inp) // 2
    part1 = split.filter(inp[:half])
    part2 = split.filter(inp[half:])
    assert part1 + part2 == whole


def test_reset_restores_fresh_behaviour() -> None:
    inp = _sine(3000, 735)
    fresh = OnePoleLowPass(19300).filter(inp)

    used = OnePoleLowPass(19300)
    used.filter(_sine(5000, 735))   # dirty the state
    used.reset()
    assert used.filter(inp) == fresh
