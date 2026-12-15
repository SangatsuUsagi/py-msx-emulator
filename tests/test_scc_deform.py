"""The SCC deform register and the in-frame write timing (openspec audio-scc
"SCC deform register decode and read", "SCC deform frequency multipliers",
"SCC deform CNTRES restarts the waveform", "SCC writes take effect at their
time in the frame", "SCC reset keeps the sound registers"; real SONY HB-F1XD with
an SCC-I sound cartridge, SCCDEF, SCCDEF2 and SCCREG2, 2026-12-14, and
SCCCNT, 2026-12-15)."""
from __future__ import annotations

from msx.boundary import AUDIO_SAMPLE_RATE
from msx.clock import CPU_CLOCK_HZ, CoreClock
from msx.scc import SCC

_N = 1000
_FRAME = 59736  # NTSC frame, T-states
_SAMPLES = 735


def _tone(freq: int, deform_addr: int = 0xE0, deform: int = 0,
          chip: SCC | None = None) -> SCC:
    """Channel 1 square (16 x 7F, 16 x 80) at volume 15, enabled, with the
    given frequency and deform register (written after the frequency)."""
    scc = chip if chip is not None else SCC()
    for i in range(32):
        scc.write(i, 0x7F if i < 16 else 0x80)
    scc.write(0x80, freq & 0xFF)
    scc.write(0x81, freq >> 8)
    scc.write(0x8A, 15)
    scc.write(0x8F, 0x01)
    if deform:
        scc.write(deform_addr, deform)
    return scc


def _assert_steps_every(scc: SCC, ticks_per_step: int) -> None:
    """From a fresh phase, _N samples move channel 1 by one step every
    ticks_per_step SCC clock ticks."""
    scc._phase_cnt[0] = 0
    scc._phase_idx[0] = 0
    scc._clk_frac = 0
    scc.generate_samples(_N)
    ticks = _N * CPU_CLOCK_HZ // AUDIO_SAMPLE_RATE
    assert scc._phase_idx[0] == (ticks // ticks_per_step) & 31
    assert scc._phase_cnt[0] == ticks % ticks_per_step


# --- SCC deform register decode and read ----------------------------------------

def test_the_052539_decodes_c0_df_in_compatible_mode() -> None:
    scc = SCC(is_052539=True)
    scc.write(0xC0, 0x02)
    scc.write(0xE0, 0x01)
    assert scc._deform == 0x02


def test_the_052539_decodes_c0_df_in_plus_mode() -> None:
    scc = SCC(is_052539=True)
    scc.set_mode(True)
    scc.write(0xDF, 0x02)
    scc.write(0xE0, 0x01)
    assert scc._deform == 0x02


def test_the_052539_ignores_a0_bf_in_compatible_mode() -> None:
    # Compatible mode: 0xA0-0xBF is no register on a write (openMSX
    # Mode::Compatible), so neither the deform register nor the sound
    # registers change.
    scc = SCC(is_052539=True)
    scc.write(0xA0, 0x40)
    scc.write(0xBF, 0x20)
    assert scc._deform == 0x00
    assert scc._freq == [0] * 5 and scc._vol == [0] * 5 and scc._enable == 0


def test_the_051649_decodes_e0_ff() -> None:
    scc = SCC()
    scc.write(0xC0, 0x01)
    scc.write(0xE0, 0x02)
    assert scc._deform == 0x02


# --- SCC deform frequency multipliers ------------------------------------

def test_fmlt1_multiplies_the_pitch_by_16() -> None:
    _assert_steps_every(_tone(0xFFF, deform=0x02), 256)


def test_fmlt0_multiplies_the_pitch_by_256() -> None:
    _assert_steps_every(_tone(0xFFF, deform=0x01), 16)


def test_fmlt1_wins_over_fmlt0() -> None:
    _assert_steps_every(_tone(0xFFF, deform=0x03), 256)


def test_the_hold_rule_uses_the_multiplied_period() -> None:
    scc = _tone(0x8FF, deform=0x01)
    scc._phase_idx[0] = 5
    scc.generate_samples(100)
    assert scc._phase_idx[0] == 5


def test_clearing_the_deform_register_restores_the_pitch() -> None:
    scc = _tone(0xFFF, deform=0x02)
    scc.write(0xE0, 0x00)
    _assert_steps_every(scc, 4096)
    assert scc._freq[0] == 0xFFF


# --- SCC deform CNTRES restarts the waveform -----------------------------

def test_a_frequency_write_with_cntres_restarts_the_index() -> None:
    scc = _tone(0x3FF, deform=0x20)
    scc._phase_idx[0] = 7
    scc._phase_cnt[0] = 100
    scc.write(0x80, 0xFF)
    assert scc._phase_idx[0] == 0
    assert scc._phase_cnt[0] == 0


def test_a_frequency_write_without_cntres_keeps_the_index() -> None:
    scc = _tone(0x3FF)
    scc._phase_idx[0] = 7
    scc._phase_cnt[0] = 100
    scc.write(0x80, 0xFF)
    assert scc._phase_idx[0] == 7
    assert scc._phase_cnt[0] == 0


def test_cntres_alone_changes_nothing() -> None:
    _assert_steps_every(_tone(0x3FF, deform=0x20), 1024)


# --- SCC writes take effect at their time in the frame -------------------

def _windowed_tone(freq: int) -> tuple[SCC, CoreClock]:
    clock = CoreClock()
    scc = SCC()
    scc._clock = clock
    _tone(freq, chip=scc)
    scc.generate_samples(_SAMPLES)  # the set-up writes are not in a frame
    return scc, clock


def test_a_mid_frame_write_lands_at_its_sample() -> None:
    scc, clock = _windowed_tone(0x3FF)
    clock.cycle = _FRAME // 2
    scc.write(0x8A, 0)
    pcm = scc.generate_samples(_SAMPLES, 0, _FRAME)
    pos = (_FRAME // 2) * _SAMPLES // _FRAME
    samples = [int.from_bytes(pcm[i:i + 2], "little", signed=True)
               for i in range(0, len(pcm), 2)]
    assert all(v != 0 for v in samples[:pos])
    assert all(v == 0 for v in samples[pos:])


def test_period_rewrites_lower_the_pitch() -> None:
    # Real SCCDEF2 00/1: 89.8 Hz with a 1.04 ms loop; every 3580 T-states
    # (1 ms) the count restarts after 3 steps of 1024 ticks.
    scc, clock = _windowed_tone(0x3FF)
    frames = 60
    writes = 0
    signs: list[bool] = []
    for f in range(frames):
        start = f * _FRAME
        for cyc in range(start, start + _FRAME):
            if cyc % 3580 == 0:
                clock.cycle = cyc
                scc.write(0x80, 0xFF)
                writes += 1
        pcm = scc.generate_samples(_SAMPLES, start, start + _FRAME)
        for i in range(0, len(pcm), 2):
            signs.append(int.from_bytes(pcm[i:i + 2], "little", signed=True) >= 0)
    flips = sum(1 for i in range(1, len(signs)) if signs[i] != signs[i - 1])
    # A square flips every 16 steps: 3 steps per write gives writes * 3 / 16.
    assert abs(flips - writes * 3 / 16) <= 2


def _rewrite_every(interval: int) -> tuple[int, int]:
    """Rewrite channel 1's period (0x3FF, a square) every `interval` cycles
    for 60 frames from a fresh phase; return (writes, sign flips)."""
    scc, clock = _windowed_tone(0x3FF)
    scc._phase_idx[0] = 0
    scc._phase_cnt[0] = 0
    writes = 0
    signs: list[bool] = []
    cyc = interval
    for f in range(60):
        start = f * _FRAME
        while cyc < start + _FRAME:
            clock.cycle = cyc
            scc.write(0x80, 0xFF)
            writes += 1
            cyc += interval
        pcm = scc.generate_samples(_SAMPLES, start, start + _FRAME)
        for i in range(0, len(pcm), 2):
            signs.append(int.from_bytes(pcm[i:i + 2], "little", signed=True) >= 0)
    flips = sum(1 for i in range(1, len(signs)) if signs[i] != signs[i - 1])
    return writes, flips


def test_a_rewrite_under_one_step_stops_the_wave() -> None:
    # Real SCCCNT A69: writes 1015 T apart, period 0x3FF (1024 ticks): silent.
    _, flips = _rewrite_every(1015)
    assert flips == 0


def test_a_rewrite_over_one_step_steps_once_a_write() -> None:
    # Real SCCCNT A70: writes 1029 T apart, 108.7 Hz: one step a write, and
    # a square flips every 16 steps.
    writes, flips = _rewrite_every(1029)
    assert abs(flips - writes / 16) <= 1


def test_a_held_period_written_inside_a_sample_holds_the_wave() -> None:
    # A frequency write inside a sample that gives a held period (0..8):
    # the wave stays where the write left it, as _play_index has it
    # (review 2026-12-15: a negative count moved the index backward).
    scc, clock = _windowed_tone(0x100)
    for cyc in (_FRAME // 2 + 40, _FRAME // 2 + 41, _FRAME // 2 + 80):
        scc, clock = _windowed_tone(0x100)
        scc._phase_idx[0] = 10
        scc._phase_cnt[0] = 0
        clock.cycle = cyc
        scc.write(0x81, 0x00)  # period 0x000: held
        at_write = scc._play_index(0, cyc)
        scc.generate_samples(_SAMPLES, 0, _FRAME)
        assert scc._phase_idx[0] == at_write
        assert scc._phase_cnt[0] == 0


def test_the_registers_end_as_written() -> None:
    scc, clock = _windowed_tone(0x3FF)
    for i in range(5000):
        clock.cycle = i
        scc.write(0x8A, i & 0x0F)
    scc.generate_samples(_SAMPLES, 0, _FRAME)
    assert scc._vol[0] == 4999 & 0x0F
    assert scc._events == []


def test_a_frame_without_writes_is_one_segment() -> None:
    a = _tone(0x123)
    b = _tone(0x123)
    a.generate_samples(_SAMPLES)
    b.generate_samples(_SAMPLES)
    assert a.generate_samples(_SAMPLES, 0, _FRAME) == b.generate_samples(_SAMPLES)


# --- reset and save state -------------------------------------------------

def test_reset_clears_the_deform_register() -> None:
    scc = SCC(is_052539=True)
    scc.write(0xC0, 0x22)
    scc.reset()
    assert scc._deform == 0x00


def test_a_save_state_keeps_the_deform_register() -> None:
    src = _tone(0xFFF, deform=0x02)
    src.generate_samples(_SAMPLES)
    dst = SCC()
    dst.apply_state(dst.parse_state(src.snapshot(), "scc"))
    assert dst._deform == 0x02
    assert dst.generate_samples(_SAMPLES) == src.generate_samples(_SAMPLES)
