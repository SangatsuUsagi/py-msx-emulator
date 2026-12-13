"""YM2413 (OPLL) FM sound chip — a faithful Python port of emu2413 v1.5.9.

Source / acknowledgement
------------------------
This module is a Python port of emu2413, the reference OPLL emulator by
Mitsutaka Okazaki:

    emu2413 v1.5.9 — Copyright (c) Mitsutaka Okazaki, MIT-licensed.
    https://github.com/digital-sound-antiques/emu2413

The log-domain synthesis, the envelope-rate and instrument-ROM tables, the
AM/PM LFO, and the rhythm-mode noise taps all follow that implementation.
Grateful thanks to the author and contributors for documenting the chip so
thoroughly. This port reproduces the chip's log-domain
synthesis: a log-sin phase-generator table, an exp output table, the
hardware envelope-rate tables (with key-scale), the AM/PM LFO, the
instrument ROM, and rhythm mode with the real short-noise / LFSR taps. The
exp and log-sin tables are computed here from the same formulas the C
reference tabulates (verified to reproduce its literals exactly).

Differences from emu2413, all intentional:
- Output rate conversion uses a plain accumulate-and-average decimator from
  the chip's native clk/72 rate to 44100 Hz, not emu2413's windowed-sinc
  converter. The analog-style low-pass in the SDL frontend cleans up the
  residual imaging.
- Only the YM2413 instrument set (chip type 0) is included; the VRC7 / YMF281
  patch banks are not.
- Channel masking / stereo panning are omitted (mono mix only).

Public interface (register latch/data + generate_samples) is unchanged, so
msx/fmpac.py drives it exactly as before.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, TypedDict

from msx.boundary import AUDIO_SAMPLE_RATE
from msx.clock import CPU_CLOCK_HZ
from msx.snapshot_schema import (
    check_bytes,
    check_int,
    check_int_list,
    check_list,
    check_object,
)

__all__ = ["Opll", "OpllState"]

# --- fixed-point / range constants (emu2413 names) ---
_DP_BITS = 19
_DP_WIDTH = 1 << _DP_BITS
_PG_BITS = 10
_PG_WIDTH = 1 << _PG_BITS
_DP_BASE_BITS = _DP_BITS - _PG_BITS  # 9

_EG_BITS = 7
_EG_MUTE = (1 << _EG_BITS) - 1  # 127
_EG_MAX = _EG_MUTE - 4          # 123
_DAMPER_RATE = 12
# Fixed release rates (emu2413 get_parameter_rate, RELEASE branch): a note with
# the sustain flag set releases at rate 5; a percussive tone (patch EG=0) at 7.
_SUS_RELEASE_RATE = 5
_PERC_RELEASE_RATE = 7


def _tl2eg(d: int) -> int:
    return d << 1


# --- envelope states (emu2413 enum order) ---
_ATTACK = 0
_DECAY = 1
_SUSTAIN = 2
_RELEASE = 3
_DAMP = 4

# --- rhythm slot indices: MOD(ch)=2*ch, CAR(ch)=2*ch+1 ---
_SLOT_BD1 = 12  # MOD(6)
_SLOT_HH = 14   # MOD(7)
_SLOT_SD = 15   # CAR(7)
_SLOT_TOM = 16  # MOD(8)
_SLOT_CYM = 17  # CAR(8)


# ---------------------------------------------------------------------------
# Static tables: integer data and integer builds only, so every implementation
# of the core uses the same values (audio-ym2413 "OPLL synthesis tables are
# integer data"). The values are those of emu2413's formulas; tests/test_opll.py
# recomputes them with floating point and checks every entry.
# ---------------------------------------------------------------------------

# exp_table[x] = int((2^(x/256) - 1) * 1024 + 0.5), x = 0-255 (round half up).
_EXP_TABLE_DATA: tuple[int, ...] = (
    0, 3, 6, 8, 11, 14, 17, 20, 22, 25, 28, 31, 34, 37, 40, 42,
    45, 48, 51, 54, 57, 60, 63, 66, 69, 72, 75, 78, 81, 84, 87, 90,
    93, 96, 99, 102, 105, 108, 111, 114, 117, 120, 123, 126, 130, 133, 136, 139,
    142, 145, 148, 152, 155, 158, 161, 164, 168, 171, 174, 177, 181, 184, 187, 190,
    194, 197, 200, 204, 207, 210, 214, 217, 220, 224, 227, 231, 234, 237, 241, 244,
    248, 251, 255, 258, 262, 265, 268, 272, 276, 279, 283, 286, 290, 293, 297, 300,
    304, 308, 311, 315, 318, 322, 326, 329, 333, 337, 340, 344, 348, 352, 355, 359,
    363, 367, 370, 374, 378, 382, 385, 389, 393, 397, 401, 405, 409, 412, 416, 420,
    424, 428, 432, 436, 440, 444, 448, 452, 456, 460, 464, 468, 472, 476, 480, 484,
    488, 492, 496, 501, 505, 509, 513, 517, 521, 526, 530, 534, 538, 542, 547, 551,
    555, 560, 564, 568, 572, 577, 581, 585, 590, 594, 599, 603, 607, 612, 616, 621,
    625, 630, 634, 639, 643, 648, 652, 657, 661, 666, 670, 675, 680, 684, 689, 693,
    698, 703, 708, 712, 717, 722, 726, 731, 736, 741, 745, 750, 755, 760, 765, 770,
    774, 779, 784, 789, 794, 799, 804, 809, 814, 819, 824, 829, 834, 839, 844, 849,
    854, 859, 864, 869, 874, 880, 885, 890, 895, 900, 906, 911, 916, 921, 927, 932,
    937, 942, 948, 953, 959, 964, 969, 975, 980, 986, 991, 996, 1002, 1007, 1013, 1018,
)


# The first quarter of fullsin_table:
# int(-log2(sin((x + 0.5) * pi / 512)) * 256 + 0.5), x = 0-255 (round half up).
_LOGSIN_QUARTER: tuple[int, ...] = (
    2137, 1731, 1543, 1419, 1326, 1252, 1190, 1137, 1091, 1050, 1013, 979, 949, 920, 894, 869,
    846, 825, 804, 785, 767, 749, 732, 717, 701, 687, 672, 659, 646, 633, 621, 609,
    598, 587, 576, 566, 556, 546, 536, 527, 518, 509, 501, 492, 484, 476, 468, 461,
    453, 446, 439, 432, 425, 418, 411, 405, 399, 392, 386, 380, 375, 369, 363, 358,
    352, 347, 341, 336, 331, 326, 321, 316, 311, 307, 302, 297, 293, 289, 284, 280,
    276, 271, 267, 263, 259, 255, 251, 248, 244, 240, 236, 233, 229, 226, 222, 219,
    215, 212, 209, 205, 202, 199, 196, 193, 190, 187, 184, 181, 178, 175, 172, 169,
    167, 164, 161, 159, 156, 153, 151, 148, 146, 143, 141, 138, 136, 134, 131, 129,
    127, 125, 122, 120, 118, 116, 114, 112, 110, 108, 106, 104, 102, 100, 98, 96,
    94, 92, 91, 89, 87, 85, 83, 82, 80, 78, 77, 75, 74, 72, 70, 69,
    67, 66, 64, 63, 62, 60, 59, 57, 56, 55, 53, 52, 51, 49, 48, 47,
    46, 45, 43, 42, 41, 40, 39, 38, 37, 36, 35, 34, 33, 32, 31, 30,
    29, 28, 27, 26, 25, 24, 23, 23, 22, 21, 20, 20, 19, 18, 17, 17,
    16, 15, 15, 14, 13, 13, 12, 12, 11, 10, 10, 9, 9, 8, 8, 7,
    7, 7, 6, 6, 5, 5, 5, 4, 4, 4, 3, 3, 3, 2, 2, 2,
    2, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0,
)


def _build_sin_tables() -> tuple[list[int], list[int]]:
    # The first quarter from _LOGSIN_QUARTER, then mirrored/sign-extended
    # (emu2413 makeSinTable).
    full = [0] * _PG_WIDTH
    quarter = _PG_WIDTH // 4  # 256
    for x in range(quarter):
        full[x] = _LOGSIN_QUARTER[x]
    for x in range(quarter):
        full[quarter + x] = full[quarter - x - 1]
    for x in range(_PG_WIDTH // 2):
        full[_PG_WIDTH // 2 + x] = 0x8000 | full[x]
    half = [0] * _PG_WIDTH
    for x in range(_PG_WIDTH // 2):
        half[x] = full[x]
    for x in range(_PG_WIDTH // 2, _PG_WIDTH):
        half[x] = 0xFFF
    return full, half


_EXP_TABLE = _EXP_TABLE_DATA
_FULLSIN_TABLE, _HALFSIN_TABLE = _build_sin_tables()
_WAVE_TABLE_MAP = (_FULLSIN_TABLE, _HALFSIN_TABLE)

# Pitch-modulation table (offset to fnum), indexed [ (fnum>>6)&7 ][ (pm_phase>>10)&7 ].
_PM_TABLE: tuple[tuple[int, ...], ...] = (
    (0, 0, 0, 0, 0, 0, 0, 0),
    (0, 0, 1, 0, 0, 0, -1, 0),
    (0, 1, 2, 1, 0, -1, -2, -1),
    (0, 1, 3, 1, 0, -1, -3, -1),
    (0, 2, 4, 2, 0, -2, -4, -2),
    (0, 2, 5, 2, 0, -2, -5, -2),
    (0, 3, 6, 3, 0, -3, -6, -3),
    (0, 3, 7, 3, 0, -3, -7, -3),
)

# Amplitude-modulation LFO table (each element repeats 64 cycles). Length 210.
_AM_TABLE: tuple[int, ...] = (
    0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1,
    2, 2, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3, 3, 3, 3, 3,
    4, 4, 4, 4, 4, 4, 4, 4, 5, 5, 5, 5, 5, 5, 5, 5,
    6, 6, 6, 6, 6, 6, 6, 6, 7, 7, 7, 7, 7, 7, 7, 7,
    8, 8, 8, 8, 8, 8, 8, 8, 9, 9, 9, 9, 9, 9, 9, 9,
    10, 10, 10, 10, 10, 10, 10, 10, 11, 11, 11, 11, 11, 11, 11, 11,
    12, 12, 12, 12, 12, 12, 12, 12,
    13, 13, 13,
    12, 12, 12, 12, 12, 12, 12, 12,
    11, 11, 11, 11, 11, 11, 11, 11, 10, 10, 10, 10, 10, 10, 10, 10,
    9, 9, 9, 9, 9, 9, 9, 9, 8, 8, 8, 8, 8, 8, 8, 8,
    7, 7, 7, 7, 7, 7, 7, 7, 6, 6, 6, 6, 6, 6, 6, 6,
    5, 5, 5, 5, 5, 5, 5, 5, 4, 4, 4, 4, 4, 4, 4, 4,
    3, 3, 3, 3, 3, 3, 3, 3, 2, 2, 2, 2, 2, 2, 2, 2,
    1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0,
)
_AM_TABLE_LEN = len(_AM_TABLE)  # hoisted out of the per-tick hot path

# Envelope decay increment step table (andete's research).
_EG_STEP_TABLES: tuple[tuple[int, ...], ...] = (
    (0, 1, 0, 1, 0, 1, 0, 1),
    (0, 1, 0, 1, 1, 1, 0, 1),
    (0, 1, 1, 1, 0, 1, 1, 1),
    (0, 1, 1, 1, 1, 1, 1, 1),
)

_ML_TABLE: tuple[int, ...] = (
    1, 1 * 2, 2 * 2, 3 * 2, 4 * 2, 5 * 2, 6 * 2, 7 * 2,
    8 * 2, 9 * 2, 10 * 2, 10 * 2, 12 * 2, 12 * 2, 15 * 2, 15 * 2,
)


# emu2413's kl_table: dB2(x) = 2 * x for these x (dB), 0.000-21.000 in 0.125 dB
# steps. Stored as 4 * dB2(x) = 8 * x so every entry is an integer; the TLL
# build divides by 4.
#   x: 0, 9, 12, 13.875, 15, 16.125, 16.875, 17.625,
#      18, 18.75, 19.125, 19.5, 19.875, 20.25, 20.625, 21
_KL_TABLE: tuple[int, ...] = (
    0, 72, 96, 111, 120, 129, 135, 141, 144, 150, 153, 156, 159, 162, 165, 168,
)
# 4 * dB2(3.000): 3 dB per block below 7.
_KL_BLOCK_STEP = 24


def _build_tll_table() -> list[list[list[int]]]:
    # tll_table[(block<<4)|fnum][TL][KL]
    result = [[[0] * 4 for _ in range(64)] for _ in range(8 * 16)]
    for fnum in range(16):
        for block in range(8):
            for tl in range(64):
                for kl in range(4):
                    if kl == 0:
                        result[(block << 4) | fnum][tl][kl] = _tl2eg(tl)
                    else:
                        # Floor division: equal to emu2413's truncation for
                        # tmp > 0, and either is <= 0 otherwise.
                        tmp = (_KL_TABLE[fnum] - _KL_BLOCK_STEP * (7 - block)) // 4
                        if tmp <= 0:
                            result[(block << 4) | fnum][tl][kl] = _tl2eg(tl)
                        else:
                            # Divide by the 0.375 dB envelope step: * 8 // 3.
                            result[(block << 4) | fnum][tl][kl] = (
                                (tmp >> (3 - kl)) * 8 // 3 + _tl2eg(tl)
                            )
    return result


def _build_rks_table() -> list[list[int]]:
    result = [[0, 0] for _ in range(8 * 2)]
    for fnum8 in range(2):
        for block in range(8):
            result[(block << 1) | fnum8][1] = (block << 1) + fnum8
            result[(block << 1) | fnum8][0] = block >> 1
    return result


# PORT-NOTE: _TLL_TABLE is a triple-nested list ([[[int]*4]*64]*128), built
#   once at import time via a triple loop and indexed
#   _TLL_TABLE[(block<<4)|fnum][tl][kl] in the hot envelope-update path
#   (_update_slots below). _RKS_TABLE is a double-nested list, same shape.
# Rust equivalent: a flat [i32; 128*64*4] (or [[[i32;4];64];128]) built via
#   once_cell/lazy_static or const-eval, indexed by the same
#   (block<<4|fnum)*64*4 + tl*4 + kl computation.
# C++ equivalent: static const std::array<...> computed once via a
#   constructor function, or constexpr if the formula is made
#   constexpr-friendly.
# Kept as-is here because: benchmarked (timeit, nested `[i][j][k]` indexing
#   vs. a flat list with a computed `i*M*K+j*K+k` index, both over 2000
#   randomized lookups) -- the nested form is ~1.7x faster in CPython, since
#   list indexing is cheaper than the extra multiply/add the flat form needs
#   per lookup. Flatten only if the port target's array indexing pattern
#   changes this trade-off.
_TLL_TABLE = _build_tll_table()
_RKS_TABLE = _build_rks_table()

# YM2413 instrument ROM (emu2413 default_inst[0]): 16 melody tones (index 0 =
# user) + 3 rhythm patches (BD, HH/SD, TOM/CYM).
_DEFAULT_INST: tuple[tuple[int, ...], ...] = (
    (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),  # 0: user
    (0x71, 0x61, 0x1E, 0x17, 0xD0, 0x78, 0x00, 0x17),  # 1: violin
    (0x13, 0x41, 0x1A, 0x0D, 0xD8, 0xF7, 0x23, 0x13),  # 2: guitar
    (0x13, 0x01, 0x99, 0x00, 0xF2, 0xC4, 0x21, 0x23),  # 3: piano
    (0x11, 0x61, 0x0E, 0x07, 0x8D, 0x64, 0x70, 0x27),  # 4: flute
    (0x32, 0x21, 0x1E, 0x06, 0xE1, 0x76, 0x01, 0x28),  # 5: clarinet
    (0x31, 0x22, 0x16, 0x05, 0xE0, 0x71, 0x00, 0x18),  # 6: oboe
    (0x21, 0x61, 0x1D, 0x07, 0x82, 0x81, 0x11, 0x07),  # 7: trumpet
    (0x33, 0x21, 0x2D, 0x13, 0xB0, 0x70, 0x00, 0x07),  # 8: organ
    (0x61, 0x61, 0x1B, 0x06, 0x64, 0x65, 0x10, 0x17),  # 9: horn
    (0x41, 0x61, 0x0B, 0x18, 0x85, 0xF0, 0x81, 0x07),  # A: synthesizer
    (0x33, 0x01, 0x83, 0x11, 0xEA, 0xEF, 0x10, 0x04),  # B: harpsichord
    (0x17, 0xC1, 0x24, 0x07, 0xF8, 0xF8, 0x22, 0x12),  # C: vibraphone
    (0x61, 0x50, 0x0C, 0x05, 0xD2, 0xF5, 0x40, 0x42),  # D: synth bass
    (0x01, 0x01, 0x55, 0x03, 0xE9, 0x90, 0x03, 0x02),  # E: acoustic bass
    (0x41, 0x41, 0x89, 0x03, 0xF1, 0xE4, 0xC0, 0x13),  # F: electric guitar
    (0x01, 0x01, 0x18, 0x0F, 0xDF, 0xF8, 0x6A, 0x6D),  # R: bass drum
    (0x01, 0x01, 0x00, 0x00, 0xC8, 0xD8, 0xA7, 0x68),  # R: high-hat(M)/snare(C)
    (0x05, 0x01, 0x00, 0x00, 0xF8, 0xAA, 0x59, 0x55),  # R: tom(M)/top-cymbal(C)
)


@dataclass
class _Patch:
    __slots__ = ("AM", "PM", "EG", "KR", "ML", "KL", "TL", "FB", "WS",
                 "AR", "DR", "SL", "RR")
    AM: int
    PM: int
    EG: int
    KR: int
    ML: int
    KL: int
    TL: int
    FB: int
    WS: int
    AR: int
    DR: int
    SL: int
    RR: int


def _null_patch() -> _Patch:
    return _Patch(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)


def _dump_to_patch(dump: tuple[int, ...] | bytes, off: int = 0) -> tuple[_Patch, _Patch]:
    """Decode 8 instrument bytes into (modulator, carrier) patches (OPLL_dumpToPatch)."""
    d0, d1, d2, d3, d4, d5, d6, d7 = (dump[off + i] for i in range(8))
    mod = _Patch(
        AM=(d0 >> 7) & 1, PM=(d0 >> 6) & 1, EG=(d0 >> 5) & 1, KR=(d0 >> 4) & 1,
        ML=d0 & 15, KL=(d2 >> 6) & 3, TL=d2 & 63, FB=d3 & 7, WS=(d3 >> 3) & 1,
        AR=(d4 >> 4) & 15, DR=d4 & 15, SL=(d6 >> 4) & 15, RR=d6 & 15,
    )
    car = _Patch(
        AM=(d1 >> 7) & 1, PM=(d1 >> 6) & 1, EG=(d1 >> 5) & 1, KR=(d1 >> 4) & 1,
        ML=d1 & 15, KL=(d3 >> 6) & 3, TL=0, FB=0, WS=(d3 >> 4) & 1,
        AR=(d5 >> 4) & 15, DR=d5 & 15, SL=(d7 >> 4) & 15, RR=d7 & 15,
    )
    return mod, car


# The noise LFSR's feedback taps (emu2413: update_noise).
_NOISE_TAPS = 0x800200

# The noise LFSR shifts in one native tick: the 14 + 2 + 2 of _update_output.
_NOISE_SHIFTS_PER_TICK = 18


def _noise_steps(noise: int, steps: int) -> int:
    """The noise LFSR after `steps` shifts (emu2413: update_noise, repeated)."""
    for _ in range(steps):
        if noise & 1:
            noise ^= _NOISE_TAPS
        noise >>= 1
    return noise


def _build_noise_jump(shift: int, size: int, steps: int) -> list[int]:
    """`steps` LFSR shifts of each value `v << shift`, v in [0, size)."""
    table = [0] * size
    for v in range(size):
        table[v] = _noise_steps(v << shift, steps)
    return table


# The 18 LFSR shifts of one native tick, as one lookup per byte of the
# 23-bit register: each shift is linear over GF(2) (a right shift XOR bit 0
# times the taps), so 18 shifts of a value are the XOR of 18 shifts of its
# bytes. _idle_tick and _idle_ticks use these.
_NOISE_JUMP_LO = _build_noise_jump(0, 256, _NOISE_SHIFTS_PER_TICK)
_NOISE_JUMP_MID = _build_noise_jump(8, 256, _NOISE_SHIFTS_PER_TICK)
_NOISE_JUMP_HI = _build_noise_jump(16, 128, _NOISE_SHIFTS_PER_TICK)
# The same for the first 14 shifts of _update_output's 14/2/2 split. Its two
# 2-shift steps stay inline: unrolled, they are faster than 3 lookups.
_NOISE_JUMP14_LO = _build_noise_jump(0, 256, 14)
_NOISE_JUMP14_MID = _build_noise_jump(8, 256, 14)
_NOISE_JUMP14_HI = _build_noise_jump(16, 128, 14)

# _Slot.type: an operator's role. Bit 0 is set for the carrier and for a rhythm
# voice (emu2413's slot type).
_TYPE_MOD = 0
_TYPE_CAR = 1
_TYPE_RHYTHM = 3


def _buddy_index(number: int, slot_type: int) -> int | None:
    """The paired mod/car slot index for a normal (non-rhythm) slot, or None
    for a rhythm single-slot-mode slot (type 3) which has no FM buddy.
    """
    if slot_type == 0:
        return number + 1
    if slot_type == 1:
        return number - 1
    return None


class _Slot:
    __slots__ = (
        "number", "type", "pg_keep", "wave_table", "ws", "pg_phase", "output",
        "eg_state", "eg_shift", "eg_rate_h", "eg_rate_l", "rks", "tll",
        "key_flag", "sus_flag", "blk_fnum", "blk", "fnum", "volume",
        "pg_out", "eg_out", "patch", "update_requests", "buddy_index",
        "eg_mask", "pg_inc",
    )

    def __init__(self, number: int) -> None:
        self.number = number
        self.type = number % 2
        self.buddy_index = _buddy_index(number, self.type)
        self.pg_keep = 0
        self.ws = 0  # which of _WAVE_TABLE_MAP wave_table currently points at
        self.wave_table = _WAVE_TABLE_MAP[0]
        self.pg_phase = 0
        self.output = [0, 0]
        self.eg_state = _RELEASE
        self.eg_shift = 0
        self.eg_rate_h = 0
        self.eg_rate_l = 0
        self.rks = 0
        self.tll = 0
        self.key_flag = 0
        self.sus_flag = 0
        self.blk_fnum = 0
        self.blk = 0
        self.fnum = 0
        self.volume = 0
        self.pg_out = 0
        self.eg_out = _EG_MUTE
        self.patch: _Patch = _null_patch()
        self.update_requests = 0
        # Derived, not saved: (1 << eg_shift) - 1. _set_eg_shift sets both.
        self.eg_mask = 0
        # Derived, not saved: the phase increment per PM table column (see
        # _pg_increments). Opll._refresh_pg sets it wherever fnum, blk or
        # patch change: _set_patch, _set_fnumber, _set_block, user patch
        # registers 0x00/0x01 (ML, PM) and apply_state.
        self.pg_inc = _pg_increments(self.fnum, self.blk, self.patch)


def _set_eg_shift(slot: _Slot, shift: int) -> None:
    """Set the envelope rate shift and its derived mask together."""
    slot.eg_shift = shift
    slot.eg_mask = (1 << shift) - 1


def _pg_increments(fnum: int, blk: int, patch: _Patch) -> list[int]:
    """The phase generator's increment for each of the 8 PM table columns
    (emu2413: calc_phase, (((fnum & 0x1FF) * 2 + pm) * ml << blk) >> 2).
    Without vibrato (PM 0) all 8 are the same."""
    base = (fnum & 0x1FF) * 2
    ml = _ML_TABLE[patch.ML]
    # Row 0 of _PM_TABLE is all 0, the same as no vibrato.
    # base + pm >= 0: PM row r has |pm| <= r and needs fnum >= 64 * r, so
    # base >= 128 * r. A port can keep the sum unsigned.
    pm_row = _PM_TABLE[(fnum >> 6) & 7] if patch.PM else _PM_TABLE[0]
    incs = [0] * 8
    for col in range(8):
        incs[col] = (((base + pm_row[col]) * ml) << blk) >> 2
    return incs


_UPDATE_WS = 1
_UPDATE_TLL = 2
_UPDATE_RKS = 4
_UPDATE_EG = 8
_UPDATE_ALL = 255


def _pair(mod: _Slot, car: _Slot, lfo_am: int) -> int:
    """One 2-operator FM voice for one tick: the modulator, then the
    carrier it modulates; returns the carrier output. `lfo_am` is the tick's
    tremolo level. emu2413: calc_slot_mod + calc_slot_car + to_linear (x2),
    fused."""
    if mod.patch.FB > 0:
        fm = (mod.output[1] + mod.output[0]) >> (9 - mod.patch.FB)
    else:
        fm = 0
    mod_am = lfo_am if mod.patch.AM else 0
    mod.output[1] = mod.output[0]
    idx = (mod.pg_out + fm) & (_PG_WIDTH - 1)
    h = mod.wave_table[idx]
    if mod.eg_out > _EG_MAX:
        mod.output[0] = 0
    else:
        s = mod.eg_out + mod.tll + mod_am
        i = h + ((_EG_MUTE if s > _EG_MUTE else s) << 4)
        t = _EXP_TABLE[(i & 0xFF) ^ 0xFF] + 1024
        res = t >> ((i & 0x7F00) >> 8)
        if i & 0x8000:
            res = ~res  # matches emu2413's int16_t arithmetic
        mod.output[0] = res << 1

    car_am = lfo_am if car.patch.AM else 0
    car.output[1] = car.output[0]
    idx = (car.pg_out + 2 * (mod.output[0] >> 1)) & (_PG_WIDTH - 1)
    h = car.wave_table[idx]
    if car.eg_out > _EG_MAX:
        car.output[0] = 0
    else:
        s = car.eg_out + car.tll + car_am
        i = h + ((_EG_MUTE if s > _EG_MUTE else s) << 4)
        t = _EXP_TABLE[(i & 0xFF) ^ 0xFF] + 1024
        res = t >> ((i & 0x7F00) >> 8)
        if i & 0x8000:
            res = ~res
        car.output[0] = res << 1
    return car.output[0]


def _voice(slot: _Slot, h: int) -> int:
    """One rhythm voice's single operator for one tick, from wave-table
    value `h`: no feedback, no tremolo. emu2413: calc_slot_{tom,snare,cym,hat}
    + to_linear, fused."""
    if slot.eg_out > _EG_MAX:
        return 0
    s = slot.eg_out + slot.tll
    i = h + ((_EG_MUTE if s > _EG_MUTE else s) << 4)
    t = _EXP_TABLE[(i & 0xFF) ^ 0xFF] + 1024
    res = t >> ((i & 0x7F00) >> 8)
    if i & 0x8000:
        res = ~res
    return res << 1


class _PatchState(TypedDict):
    """Save-state schema for one _patch_fields()/_set_patch_fields() pair."""

    AM: int
    PM: int
    EG: int
    KR: int
    ML: int
    KL: int
    TL: int
    FB: int
    WS: int
    AR: int
    DR: int
    SL: int
    RR: int


class _SlotState(TypedDict):
    """Save-state schema for one _slot_fields()/_restore_slot_fields() pair."""

    type: int
    pg_keep: int
    pg_phase: int
    eg_state: int
    eg_shift: int
    eg_rate_h: int
    eg_rate_l: int
    rks: int
    tll: int
    key_flag: int
    sus_flag: int
    blk_fnum: int
    blk: int
    fnum: int
    volume: int
    pg_out: int
    eg_out: int
    update_requests: int
    output: list[int]
    ws: int


class OpllState(TypedDict):
    """Save-state schema for Opll.snapshot()/Opll.apply_state()."""

    reg: bytes
    patch_number: list[int]
    user_patch: list[_PatchState]  # length 2: [mod, car]
    slots: list[_SlotState]  # length 18
    adr: int
    pm_phase: int
    am_phase: int
    lfo_am: int
    noise: int
    short_noise: int
    test_flag: int
    rhythm_mode: int
    slot_key_status: int
    eg_counter: int
    ch_out: list[int]
    resample_phase: int


@dataclass
class Opll:
    """YM2413 (OPLL) chip instance (emu2413 v1.5.9 port; see module docstring).

    Public surface: write_addr / write_data / write_reg / read_reg / read for
    register access, generate_samples(n) for PCM, reset(), and snapshot()/
    restore() for save-state. All other members mirror the emu2413 internals.
    """

    # PORT-NOTE: _reg/_slot/_patch/_patch_number/_ch_out (below) are all
    #   fixed-count for the instance's whole lifetime -- allocated once here
    #   and only ever indexed, driven every tick by _update_output/
    #   _update_slots (the hot per-sample synthesis path).
    # Rust equivalent: [u8; 0x40], [Slot; 18], [Patch; 38], [i32; 9], [i32; 14].
    # C++ equivalent: std::array<uint8_t,0x40>, std::array<Slot,18>,
    #   std::array<Patch,38>, std::array<int32_t,9>, std::array<int32_t,14>.
    # Kept as-is here because: fixed-length lists here cost nothing extra
    #   over a hypothetical fixed-array wrapper in Python, and this is the
    #   same convention msx/scc.py's fixed-length-field note documents.
    _reg: bytearray = field(default_factory=lambda: bytearray(0x40), init=False, repr=False)
    _slot: list[_Slot] = field(
        default_factory=lambda: [_Slot(i) for i in range(18)], init=False, repr=False
    )
    # 19 instruments × (mod, car). Presets rebuilt at reset; user tone (index 0)
    # tracks registers 0x00-0x07.
    _patch: list[_Patch] = field(
        default_factory=lambda: [_null_patch() for _ in range(19 * 2)],
        init=False, repr=False,
    )
    _patch_number: list[int] = field(
        default_factory=lambda: [0] * 9, init=False, repr=False
    )
    _adr: int = field(default=0, init=False, repr=False)
    _pm_phase: int = field(default=0, init=False, repr=False)
    _am_phase: int = field(default=0, init=False, repr=False)
    _lfo_am: int = field(default=0, init=False, repr=False)
    _noise: int = field(default=1, init=False, repr=False)
    _short_noise: int = field(default=0, init=False, repr=False)
    _test_flag: int = field(default=0, init=False, repr=False)
    _rhythm_mode: int = field(default=0, init=False, repr=False)
    _slot_key_status: int = field(default=0, init=False, repr=False)
    _eg_counter: int = field(default=0, init=False, repr=False)
    _ch_out: list[int] = field(default_factory=lambda: [0] * 14, init=False, repr=False)
    _resample_phase: int = field(default=0, init=False, repr=False)

    def __post_init__(self) -> None:
        self.reset()

    # ------------------------------------------------------------------ public I/O

    def write_addr(self, value: int) -> None:
        """Latch a register address (register-select write)."""
        self._adr = value & 0xFF

    def write_data(self, value: int) -> None:
        """Write a data byte to the currently latched register address."""
        self._write_reg(self._adr, value & 0xFF)

    def write_reg(self, index: int, value: int) -> None:
        """Write value directly to register index (bypasses the latch)."""
        self._write_reg(index & 0xFF, value & 0xFF)

    def read_reg(self, index: int) -> int:
        """Return the stored value of register index (0 if out of range)."""
        index &= 0xFF
        if index < 0x40:
            return self._reg[index]
        return 0

    def read(self) -> int:
        """OPLL is write-only; any read returns 0xFF."""
        return 0xFF

    # ------------------------------------------------------------------- reset

    def reset(self) -> None:
        """Power-on reset (OPLL_reset): clear registers, slots, and LFO/noise."""
        self._adr = 0
        self._pm_phase = 0
        self._am_phase = 0
        self._lfo_am = 0
        self._noise = 1
        self._rhythm_mode = 0
        self._slot_key_status = 0
        self._eg_counter = 0
        self._short_noise = 0
        self._test_flag = 0
        self._resample_phase = 0
        for i in range(18):
            self._slot[i] = _Slot(i)
        # Build the default YM2413 patch bank (mod/car per instrument).
        for i in range(19):
            mod, car = _dump_to_patch(_DEFAULT_INST[i])
            self._patch[i * 2 + 0] = mod
            self._patch[i * 2 + 1] = car
        self._patch_number = [0] * 9
        for i in range(9):
            self._set_patch(i, 0)
        for i in range(14):
            self._ch_out[i] = 0
        for i in range(0x40):
            self._write_reg(i, 0)

    # ------------------------------------------------------- register updates

    def _mod(self, ch: int) -> _Slot:
        return self._slot[ch << 1]

    def _car(self, ch: int) -> _Slot:
        return self._slot[(ch << 1) | 1]

    def _request_update(self, slot: _Slot, flag: int) -> None:
        slot.update_requests |= flag

    def _refresh_pg(self, slot: _Slot) -> None:
        """Recompute the slot's phase increments after a change of its fnum,
        blk, or patch (ML or PM)."""
        slot.pg_inc = _pg_increments(slot.fnum, slot.blk, slot.patch)

    def _notify_user_patch_slots(self, select_slot: Callable[[int], _Slot], flag: int) -> None:
        """Request an update for every channel currently voiced by the user
        patch (instrument 0) -- a user-patch register write (0x00-0x07) must
        propagate live to every slot pointing at that shared _Patch object.
        """
        for i in range(9):
            if self._patch_number[i] == 0:
                self._request_update(select_slot(i), flag)

    def _get_parameter_rate(self, slot: _Slot) -> int:  # emu2413: get_parameter_rate
        if (slot.type & 1) == 0 and slot.key_flag == 0:
            return 0
        st = slot.eg_state
        if st == _ATTACK:
            return slot.patch.AR
        if st == _DECAY:
            return slot.patch.DR
        if st == _SUSTAIN:
            return 0 if slot.patch.EG else slot.patch.RR
        if st == _RELEASE:
            if slot.sus_flag:
                return _SUS_RELEASE_RATE
            if slot.patch.EG:
                return slot.patch.RR
            return _PERC_RELEASE_RATE
        if st == _DAMP:
            return _DAMPER_RATE
        return 0

    def _commit_slot_update(self, slot: _Slot) -> None:
        req = slot.update_requests
        if req & _UPDATE_WS:
            slot.ws = slot.patch.WS
            slot.wave_table = _WAVE_TABLE_MAP[slot.ws]
        if req & _UPDATE_TLL:
            idx = slot.blk_fnum >> 5
            if (slot.type & 1) == 0:
                slot.tll = _TLL_TABLE[idx][slot.patch.TL][slot.patch.KL]
            else:
                slot.tll = _TLL_TABLE[idx][slot.volume][slot.patch.KL]
        if req & _UPDATE_RKS:
            slot.rks = _RKS_TABLE[slot.blk_fnum >> 8][slot.patch.KR]
        if req & (_UPDATE_RKS | _UPDATE_EG):
            p_rate = self._get_parameter_rate(slot)
            if p_rate == 0:
                _set_eg_shift(slot, 0)
                slot.eg_rate_h = 0
                slot.eg_rate_l = 0
                slot.update_requests = 0
                return
            slot.eg_rate_h = min(15, p_rate + (slot.rks >> 2))
            slot.eg_rate_l = slot.rks & 3
            if slot.eg_state == _ATTACK:
                _set_eg_shift(slot, (13 - slot.eg_rate_h) if 0 < slot.eg_rate_h < 12 else 0)
            else:
                _set_eg_shift(slot, (13 - slot.eg_rate_h) if slot.eg_rate_h < 13 else 0)
        slot.update_requests = 0

    def _slot_on(self, i: int) -> None:
        slot = self._slot[i]
        slot.key_flag = 1
        slot.eg_state = _DAMP
        self._request_update(slot, _UPDATE_EG)

    def _slot_off(self, i: int) -> None:
        slot = self._slot[i]
        slot.key_flag = 0
        if slot.type & 1:
            slot.eg_state = _RELEASE
            self._request_update(slot, _UPDATE_EG)

    def _compute_key_status(self) -> int:
        """Decode registers 0x20-0x28's key-on bits (and, in rhythm mode,
        register 0x0E's five rhythm key bits) into an 18-bit mask, one bit
        per slot, of which operators should currently be keyed on.
        """
        r14 = self._reg[0x0E]
        new_status = 0
        for ch in range(9):
            if self._reg[0x20 + ch] & 0x10:
                new_status |= 3 << (ch * 2)
        if self._rhythm_mode:
            if r14 & 0x10:
                new_status |= 3 << _SLOT_BD1
            if r14 & 0x01:
                new_status |= 1 << _SLOT_HH
            if r14 & 0x08:
                new_status |= 1 << _SLOT_SD
            if r14 & 0x04:
                new_status |= 1 << _SLOT_TOM
            if r14 & 0x02:
                new_status |= 1 << _SLOT_CYM
        return new_status

    def _update_key_status(self) -> None:
        new_status = self._compute_key_status()
        updated = self._slot_key_status ^ new_status
        if updated:
            for i in range(18):
                if (updated >> i) & 1:
                    if (new_status >> i) & 1:
                        self._slot_on(i)
                    else:
                        self._slot_off(i)
        self._slot_key_status = new_status

    def _set_patch(self, ch: int, num: int) -> None:
        self._patch_number[ch] = num
        self._mod(ch).patch = self._patch[num * 2 + 0]
        self._car(ch).patch = self._patch[num * 2 + 1]
        self._refresh_pg(self._mod(ch))
        self._refresh_pg(self._car(ch))
        self._request_update(self._mod(ch), _UPDATE_ALL)
        self._request_update(self._car(ch), _UPDATE_ALL)

    def _set_sus_flag(self, ch: int, flag: int) -> None:
        car = self._car(ch)
        car.sus_flag = flag
        self._request_update(car, _UPDATE_EG)
        mod = self._mod(ch)
        if mod.type & 1:
            mod.sus_flag = flag
            self._request_update(mod, _UPDATE_EG)

    def _set_volume(self, ch: int, volume: int) -> None:
        car = self._car(ch)
        car.volume = volume
        self._request_update(car, _UPDATE_TLL)

    def _set_slot_volume(self, slot: _Slot, volume: int) -> None:
        slot.volume = volume
        self._request_update(slot, _UPDATE_TLL)

    def _set_fnumber(self, ch: int, fnum: int) -> None:
        car = self._car(ch)
        mod = self._mod(ch)
        car.fnum = fnum
        car.blk_fnum = (car.blk_fnum & 0xE00) | (fnum & 0x1FF)
        mod.fnum = fnum
        mod.blk_fnum = (mod.blk_fnum & 0xE00) | (fnum & 0x1FF)
        self._refresh_pg(car)
        self._refresh_pg(mod)
        self._request_update(car, _UPDATE_EG | _UPDATE_RKS | _UPDATE_TLL)
        self._request_update(mod, _UPDATE_EG | _UPDATE_RKS | _UPDATE_TLL)

    def _set_block(self, ch: int, blk: int) -> None:
        car = self._car(ch)
        mod = self._mod(ch)
        car.blk = blk
        car.blk_fnum = ((blk & 7) << 9) | (car.blk_fnum & 0x1FF)
        mod.blk = blk
        mod.blk_fnum = ((blk & 7) << 9) | (mod.blk_fnum & 0x1FF)
        self._refresh_pg(car)
        self._refresh_pg(mod)
        self._request_update(car, _UPDATE_EG | _UPDATE_RKS | _UPDATE_TLL)
        self._request_update(mod, _UPDATE_EG | _UPDATE_RKS | _UPDATE_TLL)

    def _update_rhythm_mode(self) -> None:
        new_mode = (self._reg[0x0E] >> 5) & 1
        if self._rhythm_mode != new_mode:
            if new_mode:
                self._slot[_SLOT_HH].type = _TYPE_RHYTHM
                self._slot[_SLOT_HH].buddy_index = None
                self._slot[_SLOT_HH].pg_keep = 1
                self._slot[_SLOT_SD].type = _TYPE_RHYTHM
                self._slot[_SLOT_SD].buddy_index = None
                self._slot[_SLOT_TOM].type = _TYPE_RHYTHM
                self._slot[_SLOT_TOM].buddy_index = None
                self._slot[_SLOT_CYM].type = _TYPE_RHYTHM
                self._slot[_SLOT_CYM].buddy_index = None
                self._slot[_SLOT_CYM].pg_keep = 1
                self._set_patch(6, 16)
                self._set_patch(7, 17)
                self._set_patch(8, 18)
                self._set_slot_volume(self._slot[_SLOT_HH], ((self._reg[0x37] >> 4) & 15) << 2)
                self._set_slot_volume(self._slot[_SLOT_TOM], ((self._reg[0x38] >> 4) & 15) << 2)
                # The Hi-Hat and Tom-tom modulators take the sustain bit of
                # 0x27/0x28 also when it was written before the rhythm mode:
                # a real YM2413 releases them at rate 5 then (SONY HB-F1XD +
                # FM-PAC, OPLLSUS.BAS, 2026-12-06), as
                # openMSX's YM2413NukeYKT core reads the stored bit at
                # release. emu2413 copies the bit only on a register write.
                self._set_sus_flag(7, (self._reg[0x27] >> 5) & 1)
                self._set_sus_flag(8, (self._reg[0x28] >> 5) & 1)
            else:
                self._slot[_SLOT_HH].type = _TYPE_MOD
                self._slot[_SLOT_HH].buddy_index = _buddy_index(_SLOT_HH, _TYPE_MOD)
                self._slot[_SLOT_HH].pg_keep = 0
                self._slot[_SLOT_SD].type = _TYPE_CAR
                self._slot[_SLOT_SD].buddy_index = _buddy_index(_SLOT_SD, _TYPE_CAR)
                self._slot[_SLOT_TOM].type = _TYPE_MOD
                self._slot[_SLOT_TOM].buddy_index = _buddy_index(_SLOT_TOM, _TYPE_MOD)
                self._slot[_SLOT_CYM].type = _TYPE_CAR
                self._slot[_SLOT_CYM].buddy_index = _buddy_index(_SLOT_CYM, _TYPE_CAR)
                self._slot[_SLOT_CYM].pg_keep = 0
                self._set_patch(6, self._reg[0x36] >> 4)
                self._set_patch(7, self._reg[0x37] >> 4)
                self._set_patch(8, self._reg[0x38] >> 4)
        self._rhythm_mode = new_mode

    def _write_user_patch_reg(self, reg: int, data: int) -> None:
        """Registers 0x00-0x07: the user instrument's two operator patches."""
        if reg == 0x00 or reg == 0x01:
            p = self._patch[reg]  # patch[0]=mod user, patch[1]=car user
            p.AM = (data >> 7) & 1
            p.PM = (data >> 6) & 1
            p.EG = (data >> 5) & 1
            p.KR = (data >> 4) & 1
            p.ML = data & 15
            select = self._mod if reg == 0x00 else self._car
            for ch in range(9):
                if self._patch_number[ch] == 0:
                    slot = select(ch)
                    self._refresh_pg(slot)  # ML and PM changed
                    self._request_update(slot, _UPDATE_RKS | _UPDATE_EG)
        elif reg == 0x02:
            p = self._patch[0]
            p.KL = (data >> 6) & 3
            p.TL = data & 63
            self._notify_user_patch_slots(self._mod, _UPDATE_TLL)
        elif reg == 0x03:
            self._patch[1].KL = (data >> 6) & 3
            self._patch[1].WS = (data >> 4) & 1
            self._patch[0].WS = (data >> 3) & 1
            self._patch[0].FB = data & 7
            self._notify_user_patch_slots(self._mod, _UPDATE_WS)
            self._notify_user_patch_slots(self._car, _UPDATE_WS | _UPDATE_TLL)
        elif reg == 0x04 or reg == 0x05:
            p = self._patch[0] if reg == 0x04 else self._patch[1]
            p.AR = (data >> 4) & 15
            p.DR = data & 15
            self._notify_user_patch_slots(self._mod if reg == 0x04 else self._car, _UPDATE_EG)
        elif reg == 0x06 or reg == 0x07:
            p = self._patch[0] if reg == 0x06 else self._patch[1]
            p.SL = (data >> 4) & 15
            p.RR = data & 15
            self._notify_user_patch_slots(self._mod if reg == 0x06 else self._car, _UPDATE_EG)

    def _write_reg(self, reg: int, data: int) -> None:  # emu2413: OPLL_writeReg
        if reg >= 0x40:
            return
        # Mirror registers (0x19-0x1f, 0x29-0x2f, 0x39-0x3f) map down by 9.
        if (0x19 <= reg <= 0x1F) or (0x29 <= reg <= 0x2F) or (0x39 <= reg <= 0x3F):
            reg -= 9
        self._reg[reg] = data

        if reg <= 0x07:
            self._write_user_patch_reg(reg, data)
        elif reg == 0x0E:
            self._update_rhythm_mode()
            self._update_key_status()
        elif reg == 0x0F:
            self._test_flag = data
        elif 0x10 <= reg <= 0x18:
            ch = reg - 0x10
            self._set_fnumber(ch, data + ((self._reg[0x20 + ch] & 1) << 8))
        elif 0x20 <= reg <= 0x28:
            ch = reg - 0x20
            self._set_fnumber(ch, ((data & 1) << 8) + self._reg[0x10 + ch])
            self._set_block(ch, (data >> 1) & 7)
            self._set_sus_flag(ch, (data >> 5) & 1)
            self._update_key_status()
        elif 0x30 <= reg <= 0x38:
            if self._rhythm_mode and reg >= 0x36:
                if reg == 0x37:
                    self._set_slot_volume(self._mod(7), ((data >> 4) & 15) << 2)
                elif reg == 0x38:
                    self._set_slot_volume(self._mod(8), ((data >> 4) & 15) << 2)
            else:
                self._set_patch(reg - 0x30, (data >> 4) & 15)
            self._set_volume(reg - 0x30, (data & 15) << 2)

    # ------------------------------------------------------- synthesis engine

    def _update_ampm(self) -> None:
        if self._test_flag & 2:
            self._pm_phase = 0
            self._am_phase = 0
        else:
            self._pm_phase = (self._pm_phase + (1024 if self._test_flag & 8 else 1)) & 0xFFFFFFFF
            # Mask to uint32 like emu2413's am_phase; 210 (len(_AM_TABLE)) does not
            # divide 2^32, so an unbounded accumulator would pick a different table
            # entry than hardware at the wrap boundary.
            self._am_phase = (self._am_phase + (64 if self._test_flag & 8 else 1)) & 0xFFFFFFFF
        self._lfo_am = _AM_TABLE[(self._am_phase >> 6) % _AM_TABLE_LEN]

    def _update_short_noise(self) -> None:
        pg_hh = self._slot[_SLOT_HH].pg_out
        pg_cym = self._slot[_SLOT_CYM].pg_out
        h_bit2 = (pg_hh >> (_PG_BITS - 8)) & 1
        h_bit7 = (pg_hh >> (_PG_BITS - 3)) & 1
        h_bit3 = (pg_hh >> (_PG_BITS - 7)) & 1
        c_bit3 = (pg_cym >> (_PG_BITS - 7)) & 1
        c_bit5 = (pg_cym >> (_PG_BITS - 5)) & 1
        self._short_noise = (h_bit2 ^ h_bit7) | (h_bit3 ^ c_bit5) | (c_bit3 ^ c_bit5)

    def _lookup_attack_step(self, slot: _Slot, counter: int) -> int:
        # rh (eg_rate_h) >= 12 clamps to the chip's fixed near-instant attack
        # timings rather than the normal per-tick step table; rh 0/15 never
        # attack at all. Mirrors emu2413's calc_envelope ATTACK switch.
        rh = slot.eg_rate_h
        if rh == 12:
            index = (counter & 0xC) >> 1
            return 4 - _EG_STEP_TABLES[slot.eg_rate_l][index]
        if rh == 13:
            index = (counter & 0xC) >> 1
            return 3 - _EG_STEP_TABLES[slot.eg_rate_l][index]
        if rh == 14:
            index = (counter & 0xC) >> 1
            return 2 - _EG_STEP_TABLES[slot.eg_rate_l][index]
        if rh == 0 or rh == 15:
            return 0
        index = counter >> slot.eg_shift
        return 4 if _EG_STEP_TABLES[slot.eg_rate_l][index & 7] else 0

    def _lookup_decay_step(self, slot: _Slot, counter: int) -> int:
        # rh >= 13 clamps to the chip's fixed fast-decay timings rather than
        # the normal per-tick step table; rh 0 never decays. Mirrors
        # emu2413's calc_envelope DECAY/SUSTAIN/RELEASE switch.
        rh = slot.eg_rate_h
        if rh == 0:
            return 0
        if rh == 13:
            index = ((counter & 0xC) >> 1) | (counter & 1)
            return _EG_STEP_TABLES[slot.eg_rate_l][index]
        if rh == 14:
            index = (counter & 0xC) >> 1
            return _EG_STEP_TABLES[slot.eg_rate_l][index] + 1
        if rh == 15:
            return 2
        index = counter >> slot.eg_shift
        return _EG_STEP_TABLES[slot.eg_rate_l][index & 7]

    def _start_envelope(self, slot: _Slot) -> None:
        if min(15, slot.patch.AR + (slot.rks >> 2)) == 15:
            slot.eg_state = _DECAY
            slot.eg_out = 0
        else:
            slot.eg_state = _ATTACK
        self._request_update(slot, _UPDATE_EG)

    def _update_slots(self) -> None:  # emu2413: calc_envelope + calc_phase, fused per slot
        """Advance every slot's envelope (Damp/Attack/Decay/Sustain/Release
        state machine + eg_out level) and phase generator by one chip tick.

        Runs once per native tick (~49.7 kHz) and loops over all 18 slots, so
        the envelope step, state transition and phase step are one loop body,
        with each slot's fields hoisted to locals, as in
        PSG._render and SCC.generate_samples. This is the CLAUDE.md "keep
        functions short" exception for hot-path code.
        """
        self._eg_counter = (self._eg_counter + 1) & 0xFFFFFFFF  # uint32, as emu2413
        eg_counter = self._eg_counter
        test = self._test_flag
        test_eg = test & 1
        test_reset = test & 4
        slots = self._slot
        lookup_attack_step = self._lookup_attack_step
        lookup_decay_step = self._lookup_decay_step
        start_envelope = self._start_envelope
        commit_slot_update = self._commit_slot_update
        # The PM table column; nothing in the loop changes _pm_phase.
        pm_col = (self._pm_phase >> 10) & 7
        for i in range(18):
            slot = slots[i]
            if slot.update_requests:
                commit_slot_update(slot)

            # --- envelope: step the rate, then run the state transition ---
            eg_state = slot.eg_state
            eg_out = slot.eg_out
            mask = slot.eg_mask
            if eg_state == _ATTACK:
                if 0 < eg_out and 0 < slot.eg_rate_h and (eg_counter & mask & ~3) == 0:
                    s = lookup_attack_step(slot, eg_counter)
                    if s > 0:
                        eg_out = max(0, eg_out - (eg_out >> s) - 1)
            else:
                if slot.eg_rate_h > 0 and (eg_counter & mask) == 0:
                    step = eg_out + lookup_decay_step(slot, eg_counter)
                    eg_out = _EG_MUTE if step > _EG_MUTE else step  # inlined min (hot path)

            if eg_state == _DAMP:
                if eg_out >= _EG_MAX and (eg_counter & mask) == 0:
                    start_envelope(slot)  # mutates slot.eg_state/eg_out directly
                    eg_state = slot.eg_state
                    eg_out = slot.eg_out
                    if slot.type & 1:
                        if not slot.pg_keep:
                            slot.pg_phase = 0
                        if slot.buddy_index is not None:
                            buddy = slots[slot.buddy_index]
                            if not buddy.pg_keep:
                                buddy.pg_phase = 0
            elif eg_state == _ATTACK:
                if eg_out == 0:
                    eg_state = _DECAY
                    slot.update_requests |= _UPDATE_EG  # inlined _request_update
            elif eg_state == _DECAY:
                if (eg_out >> 3) == slot.patch.SL:
                    eg_state = _SUSTAIN
                    slot.update_requests |= _UPDATE_EG  # inlined _request_update

            if test_eg:
                eg_out = 0

            slot.eg_state = eg_state
            slot.eg_out = eg_out

            # --- phase generator (increment precomputed: _pg_increments) ---
            pg_phase = 0 if test_reset else slot.pg_phase
            pg_phase = (pg_phase + slot.pg_inc[pm_col]) & (_DP_WIDTH - 1)
            slot.pg_phase = pg_phase
            slot.pg_out = pg_phase >> _DP_BASE_BITS

    def _update_output(self) -> int:  # emu2413: update_output, fused with mix/noise per tick
        """Advance one chip tick's LFOs, short-noise signal, envelope/phase
        generators (via `_update_slots`), then synthesize and mix all 14
        channel-output slots. Returns the summed output (formerly a separate
        `_mix()` call).

        Runs once per native tick (~49.7 kHz), so the operator math is folded
        into two module functions -- `_pair` for an ordinary 2-operator FM
        voice (melodic channels, and Bass Drum which stays a true mod/car
        pair in rhythm mode), `_voice` for a rhythm single-operator voice
        (Hi-Hat/Snare/Tom-tom/Top Cymbal, which take no feedback and no
        tremolo) -- rather than 9 duplicated inline copies. They take every
        input as an argument, so no closure is built per tick.
        `_update_noise`'s LFSR step is likewise inlined at its 3 fixed
        points (14/2/2 cycles) rather than called: the 14 shifts as one
        lookup per byte (_NOISE_JUMP14_*), each 2 shifts unrolled. That specific
        14/2/2 split and interleaving with the rhythm-voice calculations is
        NOT collapsed -- it is load-bearing (see
        test_noise_lfsr_advances_18_shifts_per_native_tick).
        """
        self._update_ampm()
        self._update_short_noise()
        self._update_slots()
        out = self._ch_out
        slots = self._slot  # resolve mod/car by index inline (hot path)
        lfo_am = self._lfo_am
        short_noise = self._short_noise
        noise = self._noise

        total = 0
        for i in range(6):
            val = -_pair(slots[i << 1], slots[(i << 1) | 1], lfo_am) >> 1
            out[i] = val
            total += val

        mod6, car6 = slots[12], slots[13]
        if not self._rhythm_mode:
            val = -_pair(mod6, car6, lfo_am) >> 1
            out[6] = val
        else:
            val = _pair(mod6, car6, lfo_am)
            out[9] = val
        total += val
        noise = (  # _update_noise(14), as one jump-table lookup per byte
            _NOISE_JUMP14_LO[noise & 0xFF]
            ^ _NOISE_JUMP14_MID[(noise >> 8) & 0xFF]
            ^ _NOISE_JUMP14_HI[(noise >> 16) & 0x7F]
        )

        if not self._rhythm_mode:
            val = -_pair(slots[14], slots[15], lfo_am) >> 1
            out[7] = val
            total += val
        else:
            hh = slots[_SLOT_HH]
            # Fixed rhythm-mode phase taps (emu2413: calc_slot_hat), chosen
            # by the shared short-noise signal and the shared noise bit.
            if short_noise:
                phase = 0x2D0 if (noise & 1) else 0x234
            else:
                phase = 0x34 if (noise & 1) else 0xD0
            val = _voice(hh, hh.wave_table[phase])
            out[10] = val
            total += val

            sd = slots[_SLOT_SD]
            # Fixed rhythm-mode phase taps (emu2413: calc_slot_snare) --
            # 0x0/0x100/0x200/0x300 select between the sine table's four
            # quadrants, chosen by the slot's own phase bit and the shared
            # noise bit; not independently meaningful constants otherwise.
            if (sd.pg_out >> (_PG_BITS - 2)) & 1:
                phase = 0x300 if (noise & 1) else 0x200
            else:
                phase = 0x0 if (noise & 1) else 0x100
            val = _voice(sd, sd.wave_table[phase])
            out[11] = val
            total += val
        if noise & 1:  # inlined _update_noise(2), unrolled
            noise ^= _NOISE_TAPS
        noise >>= 1
        if noise & 1:
            noise ^= _NOISE_TAPS
        noise >>= 1

        if not self._rhythm_mode:
            val = -_pair(slots[16], slots[17], lfo_am) >> 1
            out[8] = val
            total += val
        else:
            # Tom-tom behaves like an ordinary FM operator (its own phase,
            # no noise involvement) -- emu2413: calc_slot_tom.
            tom = slots[_SLOT_TOM]
            val = _voice(tom, tom.wave_table[tom.pg_out])
            out[12] = val
            total += val

            # Fixed rhythm-mode phase taps (emu2413: calc_slot_cym), chosen
            # by the shared short-noise signal -- see _update_short_noise.
            cym = slots[_SLOT_CYM]
            phase = 0x300 if short_noise else 0x100
            val = _voice(cym, cym.wave_table[phase])
            out[13] = val
            total += val
        if noise & 1:  # inlined _update_noise(2), unrolled
            noise ^= _NOISE_TAPS
        noise >>= 1
        if noise & 1:
            noise ^= _NOISE_TAPS
        noise >>= 1

        self._noise = noise
        return total

    def _is_idle(self) -> bool:
        """Whether the chip is silent and stays silent until a register
        write: the test register is 0, every channel output that
        _update_output writes in the current mode is 0 (0-5, then 6-8 for
        melody or 9-13 for rhythm; the others keep an old value that
        neither path touches), and every slot is in RELEASE or SUSTAIN at
        EG_MUTE with no update request and a zero output history. In that
        state _update_output keeps every
        slot's envelope where it is (the decay step is capped at EG_MUTE,
        and neither state has a transition) and gives 0, and only the
        counters, the phase generators and the noise move -- what
        _idle_tick does. A key-off moves only the carrier to RELEASE; a
        modulator that has decayed to EG_MUTE stays in SUSTAIN."""
        if self._test_flag != 0:
            return False
        out = self._ch_out
        for i in range(6):
            if out[i] != 0:
                return False
        mode_outputs = range(9, 14) if self._rhythm_mode else range(6, 9)
        for i in mode_outputs:
            if out[i] != 0:
                return False
        for slot in self._slot:
            if slot.eg_out != _EG_MUTE:
                return False
            if slot.eg_state != _RELEASE and slot.eg_state != _SUSTAIN:
                return False
            if slot.update_requests != 0:
                return False
            if slot.output[0] != 0 or slot.output[1] != 0:
                return False
        return True

    def _idle_tick(self) -> int:
        """One native tick of a chip in the _is_idle state: the same state
        change as _update_output there, without synthesizing the silent
        voices. Returns 0.

        KEEP IN SYNC with _update_output and _update_slots: the LFO and the
        short-noise signal as there, the envelope counter, the phase
        generator of _update_slots (the test register is 0, so no phase
        reset) and the 14 + 2 + 2 noise LFSR shifts, as one lookup of the
        18-shift tables (_NOISE_JUMP_*). tests/test_opll.py runs
        this and _update_output side by side.
        """
        self._update_ampm()
        self._update_short_noise()
        self._eg_counter = (self._eg_counter + 1) & 0xFFFFFFFF
        pm_col = (self._pm_phase >> 10) & 7
        slots = self._slot
        for i in range(18):
            slot = slots[i]
            pg_phase = (slot.pg_phase + slot.pg_inc[pm_col]) & (_DP_WIDTH - 1)
            slot.pg_phase = pg_phase
            slot.pg_out = pg_phase >> _DP_BASE_BITS
        noise = self._noise
        self._noise = (
            _NOISE_JUMP_LO[noise & 0xFF]
            ^ _NOISE_JUMP_MID[(noise >> 8) & 0xFF]
            ^ _NOISE_JUMP_HI[(noise >> 16) & 0x7F]
        )
        return 0

    def _idle_ticks(self, count: int) -> None:
        """count native ticks (count >= 1) of a chip in the _is_idle state:
        the same state as count calls of _idle_tick, in closed form.

        The test register is 0 while idle, so the LFO phases and the
        envelope counter each add 1 per tick, and each phase generator adds
        its cached increment for the tick's vibrato column. That column is
        bits 12:10 of the vibrato phase, so it changes every 1024 ticks, and
        the phase sum is done once per run of one column: adding the increment
        `run` times modulo _DP_WIDTH equals adding increment * run modulo
        _DP_WIDTH. The short noise is read from the phase outputs of the tick
        before, so the last tick runs through _idle_tick. The noise LFSR has
        no closed form here: it still takes one 18-shift table jump
        (_NOISE_JUMP_*) per tick.
        """
        bulk = count - 1  # the ticks before the last one
        if bulk > 0:
            pm_phase = self._pm_phase
            slots = self._slot
            done = 0
            while done < bulk:
                # The vibrato phase of tick done + 1, after its _update_ampm.
                next_pm = (pm_phase + done + 1) & 0xFFFFFFFF
                pm_col = (next_pm >> 10) & 7
                # The column is bits 12:10, so it holds for 1024 ticks: the
                # ticks left until bit 10 next changes.
                run = 1024 - (next_pm & 1023)
                if run > bulk - done:
                    run = bulk - done
                for i in range(18):
                    slot = slots[i]
                    # pg_inc <= 987_840 and run <= 1024, so the sum stays
                    # below 2**31 before the mask (fits a signed 32-bit int).
                    slot.pg_phase = (slot.pg_phase + slot.pg_inc[pm_col] * run) & (_DP_WIDTH - 1)
                done += run
            for i in range(18):
                slot = slots[i]
                slot.pg_out = slot.pg_phase >> _DP_BASE_BITS
            self._pm_phase = (pm_phase + bulk) & 0xFFFFFFFF
            am_phase = (self._am_phase + bulk) & 0xFFFFFFFF
            self._am_phase = am_phase
            self._lfo_am = _AM_TABLE[(am_phase >> 6) % _AM_TABLE_LEN]
            self._eg_counter = (self._eg_counter + bulk) & 0xFFFFFFFF
            noise = self._noise
            for _ in range(bulk):
                noise = (
                    _NOISE_JUMP_LO[noise & 0xFF]
                    ^ _NOISE_JUMP_MID[(noise >> 8) & 0xFF]
                    ^ _NOISE_JUMP_HI[(noise >> 16) & 0x7F]
                )
            self._noise = noise
        self._idle_tick()

    # ------------------------------------------------------- sample generation

    def generate_samples(self, n: int) -> bytearray:
        """Return n signed 16-bit little-endian mono PCM samples at AUDIO_SAMPLE_RATE.

        Runs the chip at its native clk/72 rate and decimates to the output
        rate with an accumulate-and-average step (emu2413's OPLL_calc timing,
        minus the windowed-sinc resampler). Gain is fixed so a mix of a few
        loud channels sits comfortably below full scale.
        """
        out = bytearray(n * 2)
        # The decimator phase, scaled by 72 so it stays an exact integer: a
        # native tick (CPU_CLOCK_HZ / 72 per second) adds 72 * AUDIO_SAMPLE_RATE,
        # an output sample subtracts CPU_CLOCK_HZ. It stays in
        # [0, _PHASE_PER_TICK), the range parse_state accepts.
        phase = self._resample_phase
        # Register writes come only between calls, so a chip that is silent
        # now stays silent for the whole call (see _is_idle): every sample is
        # 0, and the call runs the ticks of the loop below in one step. The
        # loop gives each sample the fewest ticks that bring the phase to
        # CPU_CLOCK_HZ, so after n samples the chip has run the fewest ticks
        # T with phase + T * _PHASE_PER_TICK >= n * CPU_CLOCK_HZ.
        # PORT-NOTE: n * CPU_CLOCK_HZ passes 2**31 at n = 600 (one NTSC frame
        # is n = 735), so these intermediates need a signed 64-bit integer;
        # only the new phase fits 32 bits.
        if self._is_idle():
            need = n * CPU_CLOCK_HZ - phase
            ticks = 0
            if need > 0:
                ticks = (need + _PHASE_PER_TICK - 1) // _PHASE_PER_TICK  # ceil(need / P)
                self._idle_ticks(ticks)
            self._resample_phase = phase + ticks * _PHASE_PER_TICK - n * CPU_CLOCK_HZ
            return out
        tick = self._update_output
        for i in range(n):
            acc = 0
            cnt = 0
            while CPU_CLOCK_HZ > phase:
                phase += _PHASE_PER_TICK
                acc += tick()
                cnt += 1
            phase -= CPU_CLOCK_HZ
            # PORT-NOTE: floor division, also for a negative sum. C, C++, Rust
            # and Zig `/` truncate; a port needs a floor divide to match by 1 LSB.
            raw = (acc // cnt) if cnt else 0
            # PORT-NOTE: `>>` of a negative product floors (arithmetic shift).
            scaled = (raw * _OUTPUT_GAIN_NUM) >> _OUTPUT_GAIN_SHIFT
            if scaled > 32767:
                scaled = 32767
            elif scaled < -32768:
                scaled = -32768
            out[i * 2] = scaled & 0xFF
            out[i * 2 + 1] = (scaled >> 8) & 0xFF
        self._resample_phase = phase
        return out

    # --------------------------------------------------------- save / restore
    # PORT-LIBRARY-NOTE: snapshot()/parse_state()/apply_state() emit,
    #   validate and consume each field explicitly via a TypedDict (OpllState,
    #   below), rather than by getattr/setattr reflection -- the same
    #   explicit-field pattern used by PSG.snapshot_synth()/
    #   parse_synth_state()/apply_synth_state(), SCC and FmPac
    #   snapshot()/parse_state()/apply_state(). parse_state() is the only
    #   step that can fail; apply_state() assigns an already-parsed value, and
    #   restore() is apply_state(parse_state(...)). The dict maps 1:1 onto the
    #   emu2413 OPLL_PATCH / OPLL_SLOT structs this file is a port of.
    # Rust crate candidates: serde + serde_json (or bincode) deriving
    #   Serialize/Deserialize directly on the equivalent OpllState/_Patch/
    #   _Slot structs -- the explicit field lists here already give the
    #   struct shape for free.
    # C++ library candidates: nlohmann::json (or hand-written struct
    #   (de)serialize functions mirroring snapshot()/parse_state() as written).
    # Not adopted now because: Python's stdlib dict/TypedDict already gives
    #   the save-state format for free; no serialization dependency needed
    #   in the Python codebase today.

    def snapshot(self) -> OpllState:
        """Capture full chip state for save-state (paired with restore)."""
        return {
            "reg": bytes(self._reg),
            "patch_number": list(self._patch_number),
            "user_patch": [_patch_fields(self._patch[0]), _patch_fields(self._patch[1])],
            "slots": [_slot_fields(s) for s in self._slot],
            "adr": self._adr,
            "pm_phase": self._pm_phase,
            "am_phase": self._am_phase,
            "lfo_am": self._lfo_am,
            "noise": self._noise,
            "short_noise": self._short_noise,
            "test_flag": self._test_flag,
            "rhythm_mode": self._rhythm_mode,
            "slot_key_status": self._slot_key_status,
            "eg_counter": self._eg_counter,
            "ch_out": list(self._ch_out),
            "resample_phase": self._resample_phase,
        }

    def parse_state(self, obj: object, label: str) -> OpllState:
        """Validate a snapshot() object (exact keys, types, ranges and
        lengths) and return it as an OpllState, without touching the chip.
        Raises SchemaError naming the field path.
        """
        d = check_object(obj, label, _OPLL_KEYS)
        user_patch_objs = check_list(d["user_patch"], f"{label}.user_patch", 2)
        user_patch: list[_PatchState] = []
        for i in range(2):
            user_patch.append(_parse_patch(user_patch_objs[i], f"{label}.user_patch[{i}]"))
        slot_objs = check_list(d["slots"], f"{label}.slots", 18)
        slots: list[_SlotState] = []
        for i in range(18):
            slots.append(_parse_slot(slot_objs[i], f"{label}.slots[{i}]"))
        return {
            "reg": bytes(check_bytes(d["reg"], f"{label}.reg", 0x40)),
            "patch_number": check_int_list(
                d["patch_number"], f"{label}.patch_number", 9, 0, 18
            ),
            "user_patch": user_patch,
            "slots": slots,
            "adr": check_int(d["adr"], f"{label}.adr", 0, 0xFF),
            "pm_phase": check_int(d["pm_phase"], f"{label}.pm_phase", 0, 0xFFFFFFFF),
            "am_phase": check_int(d["am_phase"], f"{label}.am_phase", 0, 0xFFFFFFFF),
            "lfo_am": check_int(d["lfo_am"], f"{label}.lfo_am", 0, 13),
            # The LFSR never reaches 0 (see _update_output's noise steps).
            "noise": check_int(d["noise"], f"{label}.noise", 1, 0x7FFFFF),
            "short_noise": check_int(d["short_noise"], f"{label}.short_noise", 0, 1),
            "test_flag": check_int(d["test_flag"], f"{label}.test_flag", 0, 0xFF),
            "rhythm_mode": check_int(d["rhythm_mode"], f"{label}.rhythm_mode", 0, 1),
            "slot_key_status": check_int(
                d["slot_key_status"], f"{label}.slot_key_status", 0, 0x3FFFF
            ),
            "eg_counter": check_int(d["eg_counter"], f"{label}.eg_counter", 0, 0xFFFFFFFF),
            "ch_out": check_int_list(
                d["ch_out"], f"{label}.ch_out", 14, _OUTPUT_MIN, _OUTPUT_MAX
            ),
            # generate_samples leaves the phase in [0, _PHASE_PER_TICK).
            "resample_phase": check_int(
                d["resample_phase"], f"{label}.resample_phase", 0, _PHASE_PER_TICK - 1
            ),
        }

    def apply_state(self, state: OpllState) -> None:
        """Assign an already-parsed OpllState (see parse_state)."""
        self._reg = bytearray(state["reg"])
        self._patch_number = list(state["patch_number"])
        # Rebuild the fixed preset bank, then the user tone from its saved fields.
        for i in range(19):
            mod, car = _dump_to_patch(_DEFAULT_INST[i])
            self._patch[i * 2 + 0] = mod
            self._patch[i * 2 + 1] = car
        _set_patch_fields(self._patch[0], state["user_patch"][0])
        _set_patch_fields(self._patch[1], state["user_patch"][1])
        for ch in range(9):
            self._mod(ch).patch = self._patch[self._patch_number[ch] * 2 + 0]
            self._car(ch).patch = self._patch[self._patch_number[ch] * 2 + 1]
        for i in range(18):
            _restore_slot_fields(self._slot[i], state["slots"][i])
            self._refresh_pg(self._slot[i])
        self._adr = state["adr"]
        self._pm_phase = state["pm_phase"]
        self._am_phase = state["am_phase"]
        self._lfo_am = state["lfo_am"]
        self._noise = state["noise"]
        self._short_noise = state["short_noise"]
        self._test_flag = state["test_flag"]
        self._rhythm_mode = state["rhythm_mode"]
        self._slot_key_status = state["slot_key_status"]
        self._eg_counter = state["eg_counter"]
        self._ch_out = list(state["ch_out"])
        self._resample_phase = state["resample_phase"]


# Output gain from the chip's raw mix (each channel roughly ±4000 pre-mix,
# melody halved) to signed 16-bit: (raw * 23) >> 3, 23/8. It sets FM against
# the PSG: at a cartridge sound gain of 256 the MIXLVL FM part at volume 0 is
# +3.49 dB against PSG channel A at volume 15, as on a real SONY HB-F1XD
# (audio-ym2413 "OPLL output gain").
_OUTPUT_GAIN_NUM = 23
_OUTPUT_GAIN_SHIFT = 3
# generate_samples' integer decimator phase step per native tick (see there).
_PHASE_PER_TICK = 72 * AUDIO_SAMPLE_RATE

# Save-state field helpers for OPLL.snapshot()/apply_state() -- see the
# PORT-LIBRARY-NOTE on OPLL.snapshot() for the explicit-field-vs-reflection
# rationale.


def _patch_fields(p: _Patch) -> _PatchState:
    return {
        "AM": p.AM, "PM": p.PM, "EG": p.EG, "KR": p.KR, "ML": p.ML, "KL": p.KL,
        "TL": p.TL, "FB": p.FB, "WS": p.WS, "AR": p.AR, "DR": p.DR, "SL": p.SL, "RR": p.RR,
    }


def _set_patch_fields(p: _Patch, d: _PatchState) -> None:
    p.AM = d["AM"]
    p.PM = d["PM"]
    p.EG = d["EG"]
    p.KR = d["KR"]
    p.ML = d["ML"]
    p.KL = d["KL"]
    p.TL = d["TL"]
    p.FB = d["FB"]
    p.WS = d["WS"]
    p.AR = d["AR"]
    p.DR = d["DR"]
    p.SL = d["SL"]
    p.RR = d["RR"]


def _slot_fields(s: _Slot) -> _SlotState:
    return {
        "type": s.type, "pg_keep": s.pg_keep, "pg_phase": s.pg_phase,
        "eg_state": s.eg_state, "eg_shift": s.eg_shift, "eg_rate_h": s.eg_rate_h,
        "eg_rate_l": s.eg_rate_l, "rks": s.rks, "tll": s.tll, "key_flag": s.key_flag,
        "sus_flag": s.sus_flag, "blk_fnum": s.blk_fnum, "blk": s.blk, "fnum": s.fnum,
        "volume": s.volume, "pg_out": s.pg_out, "eg_out": s.eg_out,
        "update_requests": s.update_requests,
        "output": list(s.output),
        "ws": s.ws,
    }


def _restore_slot_fields(s: _Slot, d: _SlotState) -> None:
    s.type = d["type"]
    s.buddy_index = _buddy_index(s.number, s.type)
    s.pg_keep = d["pg_keep"]
    s.pg_phase = d["pg_phase"]
    s.eg_state = d["eg_state"]
    _set_eg_shift(s, d["eg_shift"])
    s.eg_rate_h = d["eg_rate_h"]
    s.eg_rate_l = d["eg_rate_l"]
    s.rks = d["rks"]
    s.tll = d["tll"]
    s.key_flag = d["key_flag"]
    s.sus_flag = d["sus_flag"]
    s.blk_fnum = d["blk_fnum"]
    s.blk = d["blk"]
    s.fnum = d["fnum"]
    s.volume = d["volume"]
    s.pg_out = d["pg_out"]
    s.eg_out = d["eg_out"]
    s.update_requests = d["update_requests"]
    s.output = list(d["output"])
    s.ws = d["ws"]
    s.wave_table = _WAVE_TABLE_MAP[s.ws]


# Save-state parsers for Opll.parse_state(). Ranges are the values the chip
# itself produces (register masks and table bounds above).

# PORT-NOTE: key sets read from the TypedDicts at import time (see
#   msx/vdp/v9938.py's _STATE_KEYS note: serde `deny_unknown_fields` in Rust,
#   a constexpr key array in C++).
_OPLL_KEYS: frozenset[str] = frozenset(OpllState.__annotations__)
_PATCH_KEYS: frozenset[str] = frozenset(_PatchState.__annotations__)
_SLOT_KEYS: frozenset[str] = frozenset(_SlotState.__annotations__)

# Operator output bounds: (EXP_TABLE[255] + 1024) << 1 and its one's
# complement (_update_output's `res << 1` / `~res << 1`).
_OUTPUT_MAX = (_EXP_TABLE[0xFF] + 1024) << 1
_OUTPUT_MIN = ~(_EXP_TABLE[0xFF] + 1024) << 1
# Largest total level: _TLL_TABLE's top entry (KL 3 at the top block/fnum, TL 63).
_TLL_MAX = _TLL_TABLE[127][63][3]


def _parse_patch(obj: object, label: str) -> _PatchState:
    d = check_object(obj, label, _PATCH_KEYS)
    return {
        "AM": check_int(d["AM"], f"{label}.AM", 0, 1),
        "PM": check_int(d["PM"], f"{label}.PM", 0, 1),
        "EG": check_int(d["EG"], f"{label}.EG", 0, 1),
        "KR": check_int(d["KR"], f"{label}.KR", 0, 1),
        "ML": check_int(d["ML"], f"{label}.ML", 0, 15),
        "KL": check_int(d["KL"], f"{label}.KL", 0, 3),
        "TL": check_int(d["TL"], f"{label}.TL", 0, 63),
        "FB": check_int(d["FB"], f"{label}.FB", 0, 7),
        "WS": check_int(d["WS"], f"{label}.WS", 0, 1),
        "AR": check_int(d["AR"], f"{label}.AR", 0, 15),
        "DR": check_int(d["DR"], f"{label}.DR", 0, 15),
        "SL": check_int(d["SL"], f"{label}.SL", 0, 15),
        "RR": check_int(d["RR"], f"{label}.RR", 0, 15),
    }


def _parse_slot(obj: object, label: str) -> _SlotState:
    d = check_object(obj, label, _SLOT_KEYS)
    return {
        "type": check_int(d["type"], f"{label}.type", 0, 3),
        "pg_keep": check_int(d["pg_keep"], f"{label}.pg_keep", 0, 1),
        "pg_phase": check_int(d["pg_phase"], f"{label}.pg_phase", 0, _DP_WIDTH - 1),
        "eg_state": check_int(d["eg_state"], f"{label}.eg_state", _ATTACK, _DAMP),
        "eg_shift": check_int(d["eg_shift"], f"{label}.eg_shift", 0, 12),
        "eg_rate_h": check_int(d["eg_rate_h"], f"{label}.eg_rate_h", 0, 15),
        "eg_rate_l": check_int(d["eg_rate_l"], f"{label}.eg_rate_l", 0, 3),
        "rks": check_int(d["rks"], f"{label}.rks", 0, 15),
        "tll": check_int(d["tll"], f"{label}.tll", 0, _TLL_MAX),
        "key_flag": check_int(d["key_flag"], f"{label}.key_flag", 0, 1),
        "sus_flag": check_int(d["sus_flag"], f"{label}.sus_flag", 0, 1),
        "blk_fnum": check_int(d["blk_fnum"], f"{label}.blk_fnum", 0, 0xFFF),
        "blk": check_int(d["blk"], f"{label}.blk", 0, 7),
        "fnum": check_int(d["fnum"], f"{label}.fnum", 0, 0x1FF),
        "volume": check_int(d["volume"], f"{label}.volume", 0, 60),
        "pg_out": check_int(d["pg_out"], f"{label}.pg_out", 0, _PG_WIDTH - 1),
        "eg_out": check_int(d["eg_out"], f"{label}.eg_out", 0, _EG_MUTE),
        "update_requests": check_int(
            d["update_requests"], f"{label}.update_requests", 0, _UPDATE_ALL
        ),
        "output": check_int_list(d["output"], f"{label}.output", 2, _OUTPUT_MIN, _OUTPUT_MAX),
        "ws": check_int(d["ws"], f"{label}.ws", 0, 1),
    }
