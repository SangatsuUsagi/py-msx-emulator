"""SCC deform register read side effect and waveform rotation (openspec
audio-scc "SCC deform register decode and read", "SCC deform rotation on the
052539 per bank", "SCC deform rotation on the 051649"; real SONY HB-F1XD
with an SCC-I sound cartridge, SCCROT.BAS and SCCROT2.BAS, 2026-12-15)."""
from __future__ import annotations

from msx.boundary import AUDIO_SAMPLE_RATE
from msx.clock import CPU_CLOCK_HZ, CoreClock
from msx.scc import SCC

_FRAME = 59736  # NTSC frame, T-states
_SAMPLES = 735


def _ramp(is_052539: bool) -> tuple[SCC, CoreClock]:
    """Banks 0-3 hold a ramp (byte n = n * 8; Compatible mode mirrors bank
    3 into bank 4), every channel at frequency 0x3FF. The set-up writes are
    rendered away, so the live phase belongs to cycle 0."""
    clock = CoreClock()
    scc = SCC(is_052539=is_052539)
    scc._clock = clock
    for bank in range(4):
        for i in range(32):
            scc.write(bank * 32 + i, i * 8)
    for ch in range(5):
        scc.write(0x80 + ch * 2, 0xFF)
        scc.write(0x81 + ch * 2, 0x03)
    scc.generate_samples(_SAMPLES)
    for ch in range(5):
        scc._phase_cnt[ch] = 0
        scc._phase_idx[ch] = 0
    return scc, clock


# --- SCC deform register decode and read ---------------------------------

def test_a_read_of_the_deform_register_writes_ff() -> None:
    scc = SCC(is_052539=True)
    assert scc.read(0xC0) == 0xFF
    assert scc._deform == 0xFF


def test_the_deform_read_takes_effect_at_its_time_in_the_frame() -> None:
    clock = CoreClock()
    scc = SCC(is_052539=True)
    scc._clock = clock
    for i in range(32):
        scc.write(i, 0x7F if i < 16 else 0x80)
    scc.write(0x80, 0xFF)
    scc.write(0x81, 0x0F)
    scc.write(0x8A, 15)
    scc.write(0x8F, 0x01)
    scc.generate_samples(_SAMPLES)
    scc._phase_cnt[0] = 0
    scc._phase_idx[0] = 0
    scc._clk_frac = 0
    clock.cycle = _FRAME // 2
    scc.read(0xC0)
    scc.generate_samples(_SAMPLES, 0, _FRAME)
    pos = (_FRAME // 2) * _SAMPLES // _FRAME
    first = pos * CPU_CLOCK_HZ // AUDIO_SAMPLE_RATE
    total = _SAMPLES * CPU_CLOCK_HZ // AUDIO_SAMPLE_RATE
    steps = first // 4096 + (first % 4096 + total - first) // 256
    assert scc._phase_idx[0] == steps & 31


def test_the_051649_read_writes_ff_at_e0_ff_only() -> None:
    scc = SCC()
    scc.read(0xC0)
    assert scc._deform == 0x00
    scc.read(0xE0)
    assert scc._deform == 0xFF


# --- SCC deform rotation on the 052539 per bank --------------------------

def _rotated_at_11() -> tuple[SCC, CoreClock]:
    scc, clock = _ramp(True)
    scc._phase_idx[0] = 11
    scc.write(0xC0, 0x40)
    return scc, clock


def test_a_rotated_read_gives_the_byte_being_played() -> None:
    scc, _ = _rotated_at_11()
    assert scc.read(0x00) == 0x58
    assert scc.read(0x01) == 0x60


def test_the_rotated_read_follows_the_play_position() -> None:
    scc, clock = _rotated_at_11()
    clock.cycle = 3 * 1024
    assert scc.read(0x00) == 0x70


def test_a_write_during_the_rotation_does_not_land() -> None:
    scc, _ = _rotated_at_11()
    scc.write(0x00, 0xFF)
    scc.write(0xC0, 0x00)
    assert scc.read(0x00) == 0x00
    assert scc.read(0x01) == 0x08


def test_bit_7_alone_does_nothing_on_the_052539() -> None:
    scc, _ = _ramp(True)
    scc._phase_idx[3] = 5
    scc.write(0xC0, 0x80)
    scc.write(0x60, 0xAA)
    assert scc.read(0x60) == 0xAA
    assert scc.read(0x61) == 0x08


def _bank3_at_2_and_9(deform: int) -> SCC:
    scc, _ = _ramp(True)
    scc._phase_idx[3] = 2
    scc._phase_idx[4] = 9
    scc.write(0xC0, deform)
    return scc


def test_compatible_bank_3_follows_channel_4_and_the_readback_channel_5() -> None:
    scc = _bank3_at_2_and_9(0x40)
    assert scc.read(0x60) == 0x10
    assert scc.read(0xA0) == 0x48


def test_deform_c0_acts_as_40_on_the_052539() -> None:
    scc = _bank3_at_2_and_9(0xC0)
    assert scc.read(0x60) == 0x10
    assert scc.read(0xA0) == 0x48


def test_a_save_state_keeps_the_play_position() -> None:
    src, clock = _rotated_at_11()
    dst = SCC(is_052539=True)
    dst._clock.cycle = clock.cycle
    dst.apply_state(dst.parse_state(src.snapshot(), "scc"))
    assert dst.read(0x00) == 0x58


def test_the_rotation_does_not_change_the_sound() -> None:
    a, _ = _rotated_at_11()
    b, _ = _ramp(True)
    b._phase_idx[0] = 11
    b.write(0x8A, 15)
    b.write(0x8F, 0x01)
    a.write(0x8A, 15)
    a.write(0x8F, 0x01)
    assert a.generate_samples(_SAMPLES, 0, _FRAME) == b.generate_samples(_SAMPLES, 0, _FRAME)


# --- SCC deform rotation on the 051649 -----------------------------------

def test_bit_7_rotates_only_bank_3_with_channel_4_on_the_051649() -> None:
    scc, _ = _ramp(False)
    scc._phase_idx[3] = 2
    scc._phase_idx[4] = 9
    scc.write(0xE0, 0x80)
    scc.write(0x00, 0xAA)
    scc.write(0x60, 0xAA)
    assert scc.read(0x00) == 0xAA
    assert scc.read(0x60) == 0x10
    assert scc._waves[3][0] == 0x00


def test_both_bits_block_every_write_on_the_051649() -> None:
    scc, _ = _ramp(False)
    scc._phase_idx[3] = 2
    scc.write(0xE0, 0xC0)
    scc.write(0x60, 0xAA)
    scc.write(0x00, 0xAA)
    assert scc.read(0x60) == 0x00
    assert scc._waves[0][0] == 0x00


def test_bit_6_alone_rotates_bank_3_with_channel_5_on_the_051649() -> None:
    scc, _ = _ramp(False)
    scc._phase_idx[3] = 2
    scc._phase_idx[4] = 9
    scc.write(0xE0, 0x40)
    assert scc.read(0x60) == 0x48
