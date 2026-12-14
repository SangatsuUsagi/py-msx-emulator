"""Tests for AY-3-8910 PSG synthesiser: tone, noise, envelope, mixer, generate_samples."""
import struct

from msx.boundary import AUDIO_SAMPLE_RATE
from msx.psg import _VOL_TABLE, PSG

_SAMPLES_PER_FRAME = AUDIO_SAMPLE_RATE // 60  # an NTSC frame

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _set_tone_period(psg: PSG, ch: int, period: int) -> None:
    """Write fine (R0+ch*2) and coarse (R1+ch*2) registers for the given period."""
    psg.regs[ch * 2] = period & 0xFF
    psg.regs[ch * 2 + 1] = (period >> 8) & 0x0F


def _samples_as_int16(buf: bytearray) -> list[int]:
    n = len(buf) // 2
    return list(struct.unpack_from(f"<{n}h", buf))


# ---------------------------------------------------------------------------
# generate_samples — basic output contract
# ---------------------------------------------------------------------------

def test_generate_samples_byte_count() -> None:
    psg = PSG()
    assert len(psg.generate_samples(735)) == 1470


def test_generate_samples_silence_all_volumes_zero() -> None:
    psg = PSG()
    # R7=0 enables all tone/noise, but volumes (R8–R10) are all 0 by default.
    psg.regs[7] = 0x00
    buf = psg.generate_samples(100)
    assert all(b == 0 for b in buf)


def test_generate_samples_returns_bytearray() -> None:
    psg = PSG()
    assert isinstance(psg.generate_samples(10), bytearray)


# ---------------------------------------------------------------------------
# Tone channel
# ---------------------------------------------------------------------------

def test_tone_period_zero_clamped_to_one() -> None:
    """Period=0 must be treated as 1 — no divide-by-zero, maximum frequency."""
    psg = PSG()
    psg.regs[0] = 0  # R0 fine = 0
    psg.regs[1] = 0  # R1 coarse = 0  → period = 0, clamped to 1
    psg.regs[7] = 0x3E   # tone A enabled, noise disabled, channels B/C disabled
    psg.regs[8] = 0x0F   # channel A max volume
    # Should not raise and should produce non-zero output.
    buf = psg.generate_samples(10)
    assert len(buf) == 20


def test_tone_produces_nonzero_output() -> None:
    """With a non-zero volume and tone enabled, output must have non-zero samples."""
    psg = PSG()
    _set_tone_period(psg, 0, 254)  # ≈ 440 Hz (A4) at PSG_CLOCK=223722
    psg.regs[7] = 0x3E  # tone A enabled only
    psg.regs[8] = 0x0F  # channel A max volume
    buf = psg.generate_samples(_SAMPLES_PER_FRAME)
    samples = _samples_as_int16(buf)
    assert any(s > 0 for s in samples)


def test_tone_channel_b_independent() -> None:
    """Channel B with volume 0 does not affect channel A output."""
    psg_a = PSG()
    _set_tone_period(psg_a, 0, 100)
    psg_a.regs[7] = 0x3E   # only tone A
    psg_a.regs[8] = 0x0F

    psg_ab = PSG()
    _set_tone_period(psg_ab, 0, 100)
    _set_tone_period(psg_ab, 1, 100)
    psg_ab.regs[7] = 0x3C  # tone A and B enabled
    psg_ab.regs[8] = 0x0F  # A max volume
    psg_ab.regs[9] = 0x00  # B volume = 0

    assert psg_a.generate_samples(50) == psg_ab.generate_samples(50)


def test_channel_a_and_c_produce_identical_output_for_identical_settings() -> None:
    """_render's per-channel blocks are hand-unrolled (channel 0/1/2 written out
    separately, not looped) -- this guards against a copy/paste slip between
    the three copies by checking channel A and channel C, driven with the same
    period/volume, produce byte-identical PCM."""
    psg_a = PSG()
    _set_tone_period(psg_a, 0, 173)
    psg_a.regs[7] = 0x3E   # tone A enabled, noise A disabled, B/C disabled
    psg_a.regs[8] = 0x0B   # channel A volume

    psg_c = PSG()
    _set_tone_period(psg_c, 2, 173)
    psg_c.regs[7] = 0x3B   # tone C enabled, noise C disabled, A/B disabled
    psg_c.regs[10] = 0x0B  # channel C volume

    assert psg_a.generate_samples(200) == psg_c.generate_samples(200)


def test_tone_state_advances_across_calls() -> None:
    """Synthesiser state persists between generate_samples calls."""
    psg = PSG()
    _set_tone_period(psg, 0, 10)
    psg.regs[7] = 0x3E
    psg.regs[8] = 0x0F
    cnt_before = psg._tone_cnt[0]
    psg.generate_samples(1)
    cnt_after = psg._tone_cnt[0]
    # Counter must have changed.
    assert cnt_before != cnt_after or psg._tone_out[0] != 0


# ---------------------------------------------------------------------------
# Noise channel
# ---------------------------------------------------------------------------

def test_noise_lfsr_never_zero() -> None:
    """LFSR must never reach 0 — the stuck-zero state is forbidden."""
    psg = PSG()
    psg.regs[6] = 1  # fastest noise
    for _ in range(10000):
        psg._step_noise(1)
        assert psg._lfsr != 0


def test_noise_lfsr_advances_each_period() -> None:
    psg = PSG()
    psg.regs[6] = 8  # period = 8
    # Force counter to exact period start so timing is predictable.
    psg._noise_cnt = 8
    initial_lfsr = psg._lfsr
    # Step 7 ticks — counter goes 8→1, no advance yet.
    psg._step_noise(7)
    assert psg._lfsr == initial_lfsr
    # Step 1 more — counter hits 0, LFSR advances.
    psg._step_noise(1)
    assert psg._lfsr != initial_lfsr


def test_noise_period_zero_clamped() -> None:
    psg = PSG()
    psg.regs[6] = 0
    psg._step_noise(1)  # must not raise


def test_noise_reload_is_2x_np() -> None:
    # Datasheet fN = PSG_CLOCK/(2*NP): after a shift the counter reloads to 2*NP,
    # so the LFSR clock is half the previous (buggy 1*NP) rate.
    psg = PSG()
    psg.regs[6] = 8  # NP = 8
    psg._noise_cnt = 1
    psg._step_noise(1)          # counter hits 0 → shift + reload
    assert psg._noise_cnt == 8 * 2  # reloaded with period * 2


# ---------------------------------------------------------------------------
# Envelope generator
# ---------------------------------------------------------------------------

def _run_envelope(shape: int, n_steps: int) -> list[int]:
    """Run the envelope for n_steps level changes at period=1, return level history.

    Uses the 32-step attack/alternate/hold model. Datasheet-correct rate: one
    counter step advances every `period` PSG ticks (period=1 → every tick), and
    two counter steps make one of the 16 output levels (level = step>>1). So
    _step_envelope(2) advances one output level. Attack bit direction
    (AY-3-8910): attack=1 ramps up, attack=0 ramps down.
    """
    psg = PSG()
    psg.regs[11] = 1   # period = 1
    psg.regs[12] = 0
    psg.regs[13] = shape
    psg._reset_envelope()

    levels: list[int] = [psg._env_output_level()]
    for _ in range(n_steps):
        psg._step_envelope(2)  # one output level per call (2 counter steps)
        levels.append(psg._env_output_level())
    return levels


def test_envelope_shape_08_decay_repeat() -> None:
    """Shape 0x08 (attack=0, continue=1): decays 15→0 then repeats."""
    levels = _run_envelope(0x08, 20)
    assert levels[0] == 15
    assert levels[15] == 0
    assert levels[16] == 15  # wrap-around: repeats from the top


def test_envelope_shape_0c_attack_repeat() -> None:
    """Shape 0x0C (attack=1, continue=1): rises 0→15 then repeats."""
    levels = _run_envelope(0x0C, 20)
    assert levels[0] == 0
    assert levels[15] == 15
    assert levels[16] == 0  # wrap-around: repeats from the bottom


def test_envelope_shape_09_decay_hold_0() -> None:
    """Shape 0x09 (attack=0, continue=1, hold=1): decays 15→0 then holds at 0."""
    levels = _run_envelope(0x09, 20)
    assert levels[0] == 15
    assert levels[15] == 0
    assert levels[16] == 0
    assert levels[20] == 0


def test_envelope_shape_0d_attack_hold_15() -> None:
    """Shape 0x0D (attack=1, continue=1, hold=1): rises 0→15 then holds at 15."""
    levels = _run_envelope(0x0D, 20)
    assert levels[0] == 0
    assert levels[15] == 15
    assert levels[16] == 15
    assert levels[20] == 15


def test_envelope_shape_0a_triangle_down_first() -> None:
    """Shape 0x0A (attack=0, continue=1, alternate=1): decays then reverses up."""
    levels = _run_envelope(0x0A, 35)
    assert levels[0] == 15
    assert levels[15] == 0     # reached the bottom
    assert levels[17] == 1     # reversed: now ascending
    assert levels[31] == 15    # reached the top
    assert levels[33] == 14    # reversed again: descending


def test_envelope_shape_00_single_decay_hold_0() -> None:
    """Shapes 0x00-0x07 (continue=0): single decay then hold at 0."""
    levels = _run_envelope(0x00, 20)
    assert levels[0] == 15
    assert levels[16] == 0
    assert levels[20] == 0


def test_envelope_advances_one_step_per_ep_ticks() -> None:
    # One 32-step count per EP PSG-clock ticks (no *8 / *16 multiplier).
    psg = PSG()
    psg.regs[11] = 3   # EP low
    psg.regs[12] = 0   # EP = 3
    psg.regs[13] = 0x08  # decay, repeating
    psg._reset_envelope()
    assert psg._env_cnt == 3      # reload = EP, not EP*8
    start = psg._env_step
    psg._step_envelope(3)         # exactly EP ticks → one counter step
    assert psg._env_step == start - 1


def test_envelope_reset_on_r13_write() -> None:
    """Writing R13 restarts the envelope from the beginning (step = 0x1F)."""
    psg = PSG()
    psg.regs[11] = 1
    psg.regs[12] = 0
    psg.regs[13] = 0x0C  # attack repeat (rises from 0)
    psg._reset_envelope()
    # Advance a few steps away from the start.
    psg._step_envelope(48)
    assert psg._env_output_level() > 0
    # Write R13 → restart at the beginning of the attack ramp.
    psg.write_port(0xA0, 13)
    psg.write_port(0xA1, 0x0C)
    assert psg._env_step == 0x1F
    assert psg._env_output_level() == 0


# ---------------------------------------------------------------------------
# Mixer
# ---------------------------------------------------------------------------

def test_mixer_both_disabled_returns_1() -> None:
    psg = PSG()
    psg.regs[7] = 0xFF  # all disabled
    assert psg._mix_channel(0) == 1
    assert psg._mix_channel(1) == 1
    assert psg._mix_channel(2) == 1


def test_mixer_tone_only_returns_tone_bit() -> None:
    psg = PSG()
    psg.regs[7] = 0x3E  # tone A enabled, noise A disabled
    psg._tone_out[0] = 1
    assert psg._mix_channel(0) == 1
    psg._tone_out[0] = 0
    assert psg._mix_channel(0) == 0


def test_mixer_tone_and_noise_and() -> None:
    # AY-3-8910 mixer ANDs tone and noise when both are enabled: a 0 from either
    # generator forces the channel low (previously OR; datasheet corrected).
    psg = PSG()
    psg.regs[7] = 0x36  # tone A and noise A both enabled
    psg._tone_out[0] = 0
    psg._lfsr = 0x10001  # bit 0 = 1
    assert psg._mix_channel(0) == 0  # tone 0 AND noise 1 = 0
    psg._tone_out[0] = 1
    assert psg._mix_channel(0) == 1  # tone 1 AND noise 1 = 1
    psg._lfsr = 0x10000  # bit 0 = 0
    assert psg._mix_channel(0) == 0  # tone 1 AND noise 0 = 0


def test_mixer_channel_b_tone_only_returns_tone_bit() -> None:
    # Same as test_mixer_tone_only_returns_tone_bit but channel B (mixer bits
    # 1/4), closing derived.tone_enabled_b/noise_enabled_b's own coverage --
    # channel A's variant does not exercise channel B's bit positions.
    psg = PSG()
    psg.regs[7] = 0x3D  # tone B enabled (bit1=0), noise B disabled (bit4=1)
    psg._tone_out[1] = 1
    assert psg._mix_channel(1) == 1
    psg._tone_out[1] = 0
    assert psg._mix_channel(1) == 0


def test_mixer_channel_b_tone_and_noise_and() -> None:
    psg = PSG()
    psg.regs[7] = 0x2D  # tone B and noise B both enabled (bits 1 and 4 clear)
    psg._tone_out[1] = 0
    psg._lfsr = 0x10001  # bit 0 = 1 (shared noise generator)
    assert psg._mix_channel(1) == 0  # tone 0 AND noise 1 = 0
    psg._tone_out[1] = 1
    assert psg._mix_channel(1) == 1  # tone 1 AND noise 1 = 1
    psg._lfsr = 0x10000  # bit 0 = 0
    assert psg._mix_channel(1) == 0  # tone 1 AND noise 0 = 0


def test_mixer_channel_c_tone_only_returns_tone_bit() -> None:
    # Channel C (mixer bits 2/5) -- test_mixer_both_disabled_returns_1 is the
    # only existing channel-C coverage, and only for the degenerate
    # both-disabled case.
    psg = PSG()
    psg.regs[7] = 0x3B  # tone C enabled (bit2=0), noise C disabled (bit5=1)
    psg._tone_out[2] = 1
    assert psg._mix_channel(2) == 1
    psg._tone_out[2] = 0
    assert psg._mix_channel(2) == 0


def test_mixer_channel_c_tone_and_noise_and() -> None:
    psg = PSG()
    psg.regs[7] = 0x1B  # tone C and noise C both enabled (bits 2 and 5 clear)
    psg._tone_out[2] = 0
    psg._lfsr = 0x10001  # bit 0 = 1 (shared noise generator)
    assert psg._mix_channel(2) == 0  # tone 0 AND noise 1 = 0
    psg._tone_out[2] = 1
    assert psg._mix_channel(2) == 1  # tone 1 AND noise 1 = 1
    psg._lfsr = 0x10000  # bit 0 = 0
    assert psg._mix_channel(2) == 0  # tone 1 AND noise 0 = 0


# ---------------------------------------------------------------------------
# Envelope flag in volume register
# ---------------------------------------------------------------------------

def test_envelope_flag_uses_envelope_level() -> None:
    """R8 bit 4 = 1 → channel A amplitude uses envelope level, not volume bits."""
    psg = PSG()
    _set_tone_period(psg, 0, 10)
    psg.regs[7] = 0x3E   # tone A enabled
    psg.regs[8] = 0x10   # envelope mode (bit 4 set)
    psg.regs[11] = 0xFF
    psg.regs[12] = 0xFF  # very slow envelope → level stays near 15
    psg.regs[13] = 0x0D  # attack then hold at 15
    psg._reset_envelope()
    psg._env_attack = 0x1F
    psg._env_step = 0x00      # (0x00 ^ 0x1F) >> 1 == 15
    psg._env_holding = True   # freeze at level 15

    buf = psg.generate_samples(100)
    samples = _samples_as_int16(buf)
    # Some samples must be non-zero (envelope level = 15 → amplitude from table)
    assert any(s > 0 for s in samples)


# ---------------------------------------------------------------------------
# Integration: 440 Hz tone on channel A
# ---------------------------------------------------------------------------

def test_440hz_tone_nonzero_and_transitions() -> None:
    """440 Hz square wave: output alternates between 0 and a positive value."""
    psg = PSG()
    _set_tone_period(psg, 0, 254)   # ≈ A4 at PSG_CLOCK=223722 Hz
    psg.regs[7] = 0x3E              # tone A enabled, noise disabled
    psg.regs[8] = 0x0F              # max volume (no envelope)
    buf = psg.generate_samples(_SAMPLES_PER_FRAME)
    samples = _samples_as_int16(buf)
    # There must be both zero and non-zero samples (square wave transitions).
    assert any(s == 0 for s in samples)
    assert any(s > 0 for s in samples)


# ---------------------------------------------------------------------------
# Sub-frame register-write timing (software PCM)
# ---------------------------------------------------------------------------

def _write(psg: PSG, reg: int, value: int) -> None:
    psg.write_port(0xA0, reg)
    psg.write_port(0xA1, value)


def test_subframe_volume_writes_reproduced() -> None:
    """Volume writes at distinct cycles within a frame appear at the matching
    sample positions (PCM not collapsed to the last value)."""
    psg = PSG()
    clock = psg._clock
    n, fs, fe = 100, 0, 1000
    clock.cycle = 0
    _write(psg, 7, 0x09)   # ch0: tone+noise disabled -> constant DC = volume(reg8)
    _write(psg, 8, 15)     # sample 0: full volume
    clock.cycle = 250
    _write(psg, 8, 0)      # sample 25: silence
    clock.cycle = 750
    _write(psg, 8, 15)     # sample 75: full volume
    s = struct.unpack("<%dh" % n, bytes(psg.generate_samples(n, fs, fe)))
    assert s[10] != 0      # first quarter: full
    assert s[40] == 0      # middle: silent
    assert s[90] != 0      # last quarter: full


def test_single_midframe_write_takes_effect_near_half() -> None:
    psg = PSG()
    clock = psg._clock
    n, fs, fe = 100, 0, 1000
    clock.cycle = 0
    _write(psg, 7, 0x09)
    _write(psg, 8, 15)     # loud from start
    clock.cycle = 500           # midpoint -> sample 50
    _write(psg, 8, 0)      # silence from half
    s = struct.unpack("<%dh" % n, bytes(psg.generate_samples(n, fs, fe)))
    assert s[10] != 0 and s[40] != 0     # first half loud
    assert s[60] == 0 and s[90] == 0     # second half silent


def test_fast_path_when_no_frame_window() -> None:
    """generate_samples(n) with no frame window uses the final registers (fast
    path) and equals a fresh PSG rendered from those same registers and the
    same generator state (a period write already moved the tone counter)."""
    a = PSG()
    b = PSG()
    for reg, val in ((7, 0x38), (8, 12), (0, 0x55), (1, 0x01)):
        _write(a, reg, val)
    b.regs = list(a.regs)  # same final registers, no events
    b.apply_synth_state(a.snapshot_synth())
    assert a.generate_samples(64) == b.generate_samples(64)


def test_event_buffer_is_bounded_without_generate() -> None:
    from msx.psg import _MAX_EVENTS
    psg = PSG()
    clock = psg._clock
    for i in range(_MAX_EVENTS + 500):
        clock.cycle = i
        _write(psg, 8, i & 0x0F)
    assert len(psg._events) <= _MAX_EVENTS


def test_generator_continuity_across_segment_boundary() -> None:
    """A mid-frame write must not reset the tone counters: rendering in two
    segments equals rendering the whole frame with the write applied up front."""
    # Reference: whole frame at final registers (no sub-frame write).
    ref = PSG()
    ref.regs[7] = 0x38          # ch0 tone enabled (bit0=0), others off
    _set_tone_period(ref, 0, 300)
    ref.regs[8] = 15
    ref_out = ref.generate_samples(200)
    # Same registers, but reg 8 (re-)written mid-frame to the SAME value via the
    # sub-frame path: output must be identical (write is a no-op change).
    sub = PSG()
    clock = sub._clock
    sub.regs[7] = 0x38
    _set_tone_period(sub, 0, 300)
    clock.cycle = 0
    _write(sub, 8, 15)          # at sample 0
    clock.cycle = 500
    _write(sub, 8, 15)          # same value mid-frame -> boundary but no change
    sub_out = sub.generate_samples(200, 0, 1000)
    assert sub_out == ref_out


def test_zero_period_tone_carrier_is_not_chopped() -> None:
    """Software PCM uses tone period 0 (ultrasonic carrier) with tone enabled;
    the volume register carries the PCM. Point-sampling would alias the ~223 kHz
    square into a full/zero chop; integrating over the sample yields the ~50%
    duty average, so a constant volume gives a steady (non-chopped) level."""
    psg = PSG()
    psg.regs[7] = 0x3E          # ch0 tone enabled (bit0=0), noise off, others off
    _set_tone_period(psg, 0, 0)  # period 0 -> ultrasonic carrier
    psg.regs[8] = 15            # constant full volume
    s = struct.unpack("<735h", bytes(psg.generate_samples(735)))
    full = _VOL_TABLE[15]
    assert all(x > 0 for x in s[1:])          # no zeroed (chopped) samples
    lo, hi = min(s[1:]), max(s[1:])
    # Level sits near the 50% duty average (small ±ripple from 5-vs-6 ticks per
    # sample), never the full/zero alternation that point-sampling would alias to.
    assert full * 0.3 < lo <= hi < full * 0.7


# ---------------------------------------------------------------------------
# Tone and noise period writes take effect at once
# ---------------------------------------------------------------------------

def test_shorter_tone_period_toggles_on_next_tick() -> None:
    psg = PSG()
    _write(psg, 0, 0xE8)
    _write(psg, 1, 0x03)        # period 1000
    psg._tone_cnt[0] = 100      # 100 ticks of the half-cycle remain
    out_before = psg._tone_out[0]
    _write(psg, 0, 0xF4)        # period 0x3F4 (1012) on the way to 500
    _write(psg, 1, 0x01)        # period 0x1F4 = 500
    assert psg._tone_cnt[0] == 1
    psg.generate_samples(1)     # one sample = 5 PSG ticks
    assert psg._tone_out[0] != out_before
    assert psg._tone_cnt[0] == 500 - 4


def test_longer_tone_period_extends_running_half_cycle() -> None:
    psg = PSG()
    _write(psg, 0, 100)         # period 100
    psg._tone_cnt[0] = 40
    _write(psg, 1, 0x01)        # period 0x164 = 356
    _write(psg, 0, 0x2C)        # period 0x12C = 300
    assert psg._tone_cnt[0] == 240


def test_noise_period_write_adjusts_by_twice_the_difference() -> None:
    psg = PSG()
    _write(psg, 6, 10)
    psg._noise_cnt = 15
    _write(psg, 6, 12)
    assert psg._noise_cnt == 19


def test_period_write_inside_frame_applies_at_its_sample_position() -> None:
    """Period 1000 from the frame start keeps channel A low all frame; a write
    of period 1 at the midpoint makes it toggle from that sample on, which only
    happens if the running count is cut at the write's position."""
    n, fs, fe = 100, 0, 1000

    def frame(with_midpoint_write: bool) -> tuple[int, ...]:
        psg = PSG()
        psg._clock.cycle = 0
        _write(psg, 7, 0x3E)    # tone A only
        _write(psg, 8, 15)
        _write(psg, 0, 0xE8)
        _write(psg, 1, 0x03)    # period 1000
        if with_midpoint_write:
            psg._clock.cycle = 500
            _write(psg, 0, 0x01)
            _write(psg, 1, 0x00)  # period 1
        return struct.unpack("<%dh" % n, bytes(psg.generate_samples(n, fs, fe)))

    held = frame(False)
    cut = frame(True)
    assert cut[:50] == held[:50]
    assert len(set(held[50:])) == 1     # no toggle in the second half
    assert cut[55:] != held[55:]


def test_power_on_envelope_state_equals_shape_0() -> None:
    fresh = PSG()
    shaped = PSG()
    _write(shaped, 13, 0x00)
    for psg in (fresh, shaped):
        assert psg._env_hold_flag is True
        assert psg._env_alternate is False
        assert psg._env_holding is False
        assert psg._env_attack == 0
        assert psg._env_step == 0x1F
    reset = PSG()
    _write(reset, 13, 0x0E)
    reset.reset()
    assert reset._env_hold_flag is True
    assert reset._env_alternate is False


# ---------------------------------------------------------------------------
# Volume table scale (audio-psg "Volume and amplitude table")
# ---------------------------------------------------------------------------

def test_level_15_is_the_table_maximum() -> None:
    # audio-psg "Level 15 is the table maximum".
    psg = PSG()
    psg.regs[7] = 0x3E          # channel A tone only
    _set_tone_period(psg, 0, 254)
    psg.regs[8] = 15
    s = struct.unpack("<735h", bytes(psg.generate_samples(735)))
    assert _VOL_TABLE[15] == 6144
    assert max(s) == 6144


def test_three_channels_at_max_do_not_clip() -> None:
    # audio-psg "Three channels at max do not clip".
    psg = PSG()
    psg.regs[7] = 0x38          # tones A, B, C, no noise
    for ch, period in ((0, 254), (1, 190), (2, 151)):
        _set_tone_period(psg, ch, period)
        psg.regs[8 + ch] = 15
    s = struct.unpack("<2940h", bytes(psg.generate_samples(2940)))
    assert max(s) == 18432


# ---------------------------------------------------------------------------
# The machine's volume table (audio-psg "Volume and amplitude table", "The
# three-channel sum is linear")
# ---------------------------------------------------------------------------

_HB_10_TABLE = (0, 11, 36, 59, 107, 154, 248, 340, 528, 711, 1088, 1454, 2218, 2968, 4549, 6144)
_HB_F1XD_TABLE = (0, 8, 26, 42, 77, 110, 180, 247, 385, 521, 809, 1093, 1696, 2325, 3940, 6144)


def test_a_fixed_volume_uses_the_machines_table() -> None:
    # audio-psg "A fixed volume uses the machine's table".
    psg = PSG(volume_table=_HB_F1XD_TABLE)
    psg.regs[7] = 0x3E          # channel A tone only
    _set_tone_period(psg, 0, 254)
    psg.regs[8] = 9
    s = struct.unpack("<735h", bytes(psg.generate_samples(735)))
    assert max(s) == 521


def test_the_envelope_uses_the_machines_table() -> None:
    # audio-psg "The envelope uses the machine's table".
    psg = PSG(volume_table=_HB_10_TABLE)
    psg.regs[7] = 0x3E
    _set_tone_period(psg, 0, 254)
    psg.regs[8] = 0x10          # envelope mode
    psg._env_step = 27          # output level 27 >> 1 = 13
    psg._env_attack = 0
    psg._env_holding = True
    s = struct.unpack("<735h", bytes(psg.generate_samples(735)))
    assert max(s) == 2968


def test_the_default_table_is_the_ayumi_table() -> None:
    # audio-psg "The default table is the ayumi table".
    assert PSG().volume_table == (
        0, 61, 89, 129, 189, 280, 396, 660, 778, 1259, 1795, 2291, 3026, 3903, 4950, 6144,
    )


def test_three_channels_at_max_sum_on_the_hb_f1xd_table() -> None:
    # audio-psg "Three channels at max sum on the HB-F1XD table": no
    # compression (a real HB-F1XD compresses this sum, not modelled).
    psg = PSG(volume_table=_HB_F1XD_TABLE)
    psg.regs[7] = 0x38
    for ch, period in ((0, 254), (1, 190), (2, 151)):
        _set_tone_period(psg, ch, period)
        psg.regs[8 + ch] = 15
    s = struct.unpack("<2940h", bytes(psg.generate_samples(2940)))
    assert max(s) == 18432
