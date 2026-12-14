from __future__ import annotations

from dataclasses import dataclass, field
from typing import TypedDict

from msx.boundary import AUDIO_SAMPLE_RATE
from msx.clock import CPU_CLOCK_HZ
from msx.snapshot_schema import check_int, check_int_list, check_list, check_object

SCC_SCALE: int = 197        # per-channel amplitude scale in 1/16 units,
SCC_SCALE_SHIFT: int = 4    # applied after the volume's >> 4
# A channel's level is (((wave * volume) >> 4) * SCC_SCALE) >> SCC_SCALE_SHIFT,
# a scale of 12.3125: wave -128 at volume 15 gives -1478, wave 127 gives 1465.
# The scale comes from SCCLVL.BAS on a real SONY HB-F1XD with an SCC-I in slot
# 1 (2026-12-14): SCC channel 1 at volume 15 is 6.40 dB under PSG channel A at
# volume 15 (440 Hz squares, the fundamental); this scale gives -6.39 dB. The
# same scale serves every SCC (051649 and 052539); only the SCC-I was measured
# (openspec audio-scc). Before, the scale was 48 (openMSX SCC.cc's `adjust`
# 96 less 6 dB), with no hardware basis.
# PORT-NOTE: both `>> 4` shifts of a negative product must be arithmetic
#   (flooring), as Python's are: -1920 >> 4 == -120, -15 >> 4 == -1 and
#   -23640 >> 4 == -1478. Rust `>>` on
#   i32, Zig `>>` on i32 (arithmetic for signed integers) and C/C++ `>>` on
#   int32_t (arithmetic on every target compiler) match.
# A channel holds its index (no step) while its frequency register is at most
# this value (openMSX SCC::setFreqVol sets incr 0 for a period of 8 or less).
FREQ_HOLD_MAX: int = 8
NUM_CHANNELS: int = 5
WAVE_BANKS: int = 5
WAVE_LEN: int = 32          # bytes per waveform bank, and steps per playback cycle

# PORT-NOTE: _waves (WAVE_BANKS banks of WAVE_LEN bytes) and
#   _freq/_vol/_phase_cnt/_phase_idx (NUM_CHANNELS entries each) are
#   fixed-length for the object's whole lifetime -- constructed once and only
#   ever indexed, never resized or appended to.
# Rust equivalent: fixed-size arrays ([[u8; 32]; 5], [u16; 5], etc.), not
#   Vec/Vec<Vec<_>> -- the same convention msx/mapper.py's fixed-length-list
#   notes document for their own fields.
# C++ equivalent: std::array<std::array<uint8_t,32>,5>, std::array<uint16_t,5>,
#   etc.
# Kept as-is here because: no fixed-size array type is idiomatic in plain
#   Python; the fields are still constant-size in practice, so a plain list
#   costs nothing extra here versus a hypothetical fixed-array wrapper.

__all__ = ["SCC", "SccState"]


class SccState(TypedDict):
    """Save-state schema for SCC.snapshot()/SCC.apply_state().

    Covers all of SCC's persistent state (waveform banks, frequency/volume/
    enable registers, and synthesis phase state) -- unlike PSG, SCC has no
    separate register-file/synth split, so one method pair covers it all.
    """

    waves: list[list[int]]
    freq: list[int]
    vol: list[int]
    enable: int
    phase_cnt: list[int]
    phase_idx: list[int]
    clk_frac: int


# PORT-NOTE: key set read from the TypedDict at import time (see
#   msx/vdp/v9938.py's _STATE_KEYS note: serde `deny_unknown_fields` in Rust,
#   a constexpr key array in C++).
_SCC_STATE_KEYS: frozenset[str] = frozenset(SccState.__annotations__)


@dataclass
class SCC:
    # 5 waveform banks, one per channel. In Compatible mode (the default) a
    # write to bank 3 (channel 4) is mirrored into bank 4 as well, since
    # channel 5 has no independent waveform of its own on real Compatible-mode
    # hardware; Plus mode writes bank 4 directly, no mirroring. See write().
    # Every byte is 0xFF at power-on: a real SCC-I gives random-looking bytes
    # (SCCPWR.BAS on a real HB-F1XD, 2026-12-14), and 0xFF matches openMSX's
    # power-up fill. The enable is 0, so the chip is silent all the same.
    _waves: list[list[int]] = field(
        default_factory=lambda: [[0xFF] * WAVE_LEN for _ in range(WAVE_BANKS)],
        init=False, repr=False
    )
    # Frequency registers: 12-bit per channel (0–4095).
    _freq: list[int] = field(default_factory=lambda: [0] * NUM_CHANNELS, init=False, repr=False)
    # Volume registers: 4-bit per channel (0–15).
    _vol: list[int] = field(default_factory=lambda: [0] * NUM_CHANNELS, init=False, repr=False)
    # Channel enable: bit N = channel N+1 (bits 0–4).
    _enable: int = field(default=0, init=False, repr=False)
    # Synthesis state.
    _phase_cnt: list[int] = field(
        default_factory=lambda: [0] * NUM_CHANNELS, init=False, repr=False
    )
    _phase_idx: list[int] = field(
        default_factory=lambda: [0] * NUM_CHANNELS, init=False, repr=False
    )
    _clk_frac: int = field(default=0, init=False, repr=False)
    # Compatible mode (default): wave region 0x00-0x7F (banks 0-3), freq/vol/
    # enable at 0x80-0x9F. Plus mode: wave region 0x00-0x9F (banks 0-4, all
    # independent), freq/vol/enable at 0xA0-0xBF. Not part of SccState — a
    # cartridge mapper (e.g. SCCICart) re-derives it from its own saved mode
    # register on restore(), same as reset() re-derives it below.
    _plus_mode: bool = field(default=False, init=False, repr=False)
    # Chip identity, fixed for the instance's whole lifetime (never toggled by
    # set_mode() or reset() — unlike real hardware, this codebase has no
    # separate chip class per variant, so this flag stands in for "which
    # physical chip is this"). False (default): a real Konami 051649 —
    # the only chip KonamiSCCMapper ever carries. True: a Konami/SCC-I
    # 052539 (msx/mapper.py:SCCICart's chip). See read() for the one
    # Compatible-mode behaviour this changes.
    is_052539: bool = field(default=False, repr=False)

    # ------------------------------------------------------------------ I/O

    def set_mode(self, plus: bool) -> None:
        """Select Plus mode (5 independent waveform banks) or Compatible mode
        (channel 5 mirrors channel 4's bank). Does not alter register
        contents, only how read()/write() decode the address offset."""
        self._plus_mode = plus

    def read(self, addr: int) -> int:
        """Return the register byte at the given offset from 0x9800
        (Compatible mode) or 0xB800 (Plus mode)."""
        addr = addr & 0xFF
        wave_limit = 0xA0 if self._plus_mode else 0x80
        if addr < wave_limit:
            # Waveform banks: 32 bytes each, one bank per channel.
            bank = addr >> 5
            byte = addr & 0x1F
            return self._waves[bank][byte] & 0xFF
        if self.is_052539 and not self._plus_mode and 0xA0 <= addr < 0xC0:
            # 052539 Compatible-mode quirk: channel 5's waveform bank is
            # separately readable here even though it is only writable via
            # channel 4's mirrored write (see write()) — real 051649 hardware
            # has no such storage and reads 0xFF through this whole range
            # instead (openMSX SCC::peekMem, Mode::Compatible vs Mode::Real;
            # references/docs/"Konami's Sound Cartridge (SCC+) for the MSX.md":
            # 98A0h-98BFh "read: waveform channel 5 (no write)", and
            # references/docs/"Konami SCC Sound Chip.md": 9880h-98FFh is
            # write-only and reads FFh).
            return self._waves[4][addr & 0x1F] & 0xFF
        # The frequency/volume/enable block, the deformation register, and any
        # no-function gap are all write-only on real hardware and read back as
        # 0xFF. Reading the deformation range is a harmless no-op here;
        # rotation / frequency-mode emulation is intentionally omitted.
        return 0xFF

    def write(self, addr: int, value: int) -> None:
        """Write value to the register at the given offset from 0x9800
        (Compatible mode) or 0xB800 (Plus mode)."""
        addr = addr & 0xFF
        value = value & 0xFF
        wave_limit = 0xA0 if self._plus_mode else 0x80
        if addr < wave_limit:
            bank = addr >> 5
            byte = addr & 0x1F
            self._waves[bank][byte] = value
            if not self._plus_mode and bank == 3:
                # Compatible mode only: channel 5 has no independent waveform
                # of its own, so it mirrors whatever channel 4 was just
                # written (openMSX SCC::writeWave; references/docs/"Konami SCC
                # Sound Chip.md": channel 4 shares its waveform with
                # channel 5).
                self._waves[4][byte] = value
            return
        freq_vol_limit = 0xC0 if self._plus_mode else 0xA0
        if addr < freq_vol_limit:
            # Frequency/volume/enable block, mirrored twice within its 32-byte
            # span: only the low 4 bits of the offset are decoded.
            reg = addr & 0x0F
            if reg <= 0x09:
                ch = reg >> 1
                if (reg & 1) == 0:
                    self._freq[ch] = (self._freq[ch] & 0xF00) | value
                else:
                    self._freq[ch] = (self._freq[ch] & 0x0FF) | ((value & 0x0F) << 8)
                # A frequency write restarts the period count (openMSX
                # SCC::setFreqVol); the waveform index is kept.
                self._phase_cnt[ch] = 0
            elif reg <= 0x0E:
                self._vol[reg - 0x0A] = value & 0x0F
            else:
                self._enable = value & 0x1F
            return
        # The deformation register and any no-function gap are a safe no-op:
        # they do not alter waveform/frequency/volume/enable state.

    # --------------------------------------------------------------- reset

    def reset(self) -> None:
        """Clear the channel enable and force Compatible mode. The waveforms,
        frequency and volume registers and the synthesis phase are kept.

        SCCRST.BAS on a real HB-F1XD with an SCC-I (2026-12-14): the tone stops
        at the reset, and after it an enable write alone sounds the old
        waveform at the old period and volume. openMSX SCC::reset() likewise
        clears only the deform register (not emulated here) and the enable.
        Only the 052539 was measured; the 051649 takes the same rule
        (openspec audio-scc "SCC reset keeps the sound registers"). A
        cartridge mapper re-selects Plus mode afterward if its own mode
        register calls for it."""
        self._enable = 0
        self._plus_mode = False

    # ------------------------------------------------------------ save-state
    # PORT-LIBRARY-NOTE: see msx/opll.py's snapshot()/restore() for the
    #   canonical note on this explicit-TypedDict-field save-state boundary
    #   pattern (shared by PSG/SCC/OPLL/FmPac) and its Rust serde /
    #   C++ nlohmann::json crate candidates.

    def snapshot(self) -> SccState:
        """Capture full chip state for save-state (paired with restore)."""
        return {
            "waves": [list(w) for w in self._waves],
            "freq": list(self._freq),
            "vol": list(self._vol),
            "enable": self._enable,
            "phase_cnt": list(self._phase_cnt),
            "phase_idx": list(self._phase_idx),
            "clk_frac": self._clk_frac,
        }

    def parse_state(self, obj: object, label: str) -> SccState:
        """Validate a snapshot() object without touching the chip."""
        state = check_object(obj, label, _SCC_STATE_KEYS)
        waves_label = f"{label}.waves"
        waves_obj = check_list(state["waves"], waves_label, WAVE_BANKS)
        waves: list[list[int]] = []
        for bank in range(WAVE_BANKS):
            waves.append(
                check_int_list(waves_obj[bank], f"{waves_label}[{bank}]", WAVE_LEN, 0, 0xFF)
            )
        return {
            "waves": waves,
            "freq": check_int_list(state["freq"], f"{label}.freq", NUM_CHANNELS, 0, 0xFFF),
            "vol": check_int_list(state["vol"], f"{label}.vol", NUM_CHANNELS, 0, 0x0F),
            "enable": check_int(state["enable"], f"{label}.enable", 0, 0x1F),
            # The period counter wraps modulo freq + 1 <= 4096.
            "phase_cnt": check_int_list(
                state["phase_cnt"], f"{label}.phase_cnt", NUM_CHANNELS, 0, 0xFFF
            ),
            "phase_idx": check_int_list(
                state["phase_idx"], f"{label}.phase_idx", NUM_CHANNELS, 0, WAVE_LEN - 1
            ),
            "clk_frac": check_int(
                state["clk_frac"], f"{label}.clk_frac", 0, AUDIO_SAMPLE_RATE - 1
            ),
        }

    def apply_state(self, state: SccState) -> None:
        """Assign an already-parsed SccState (see parse_state)."""
        waves: list[list[int]] = []
        for w in state["waves"]:
            waves.append(list(w))
        self._waves = waves
        self._freq = list(state["freq"])
        self._vol = list(state["vol"])
        self._enable = state["enable"]
        self._phase_cnt = list(state["phase_cnt"])
        self._phase_idx = list(state["phase_idx"])
        self._clk_frac = state["clk_frac"]

    # -------------------------------------------------------- sample generation

    def generate_samples(self, n: int) -> bytearray:
        """Return n signed 16-bit little-endian mono PCM samples.

        Hot path (audio callback, 735 or 882 samples/frame): the registers are constant
        across a buffer (the CPU only writes SCC registers between buffers), so
        the per-channel period and level table (waveform, volume and enable
        folded together) are precomputed once, and the phase state is bound
        to locals — mirroring PSG._render
        (the PSG's hot loop), including its own per-channel loop unrolling
        ("channels 1 and 2: identical integration, unrolled for the hot loop").
        Phase still advances for every channel each sample (even disabled
        ones); a disabled channel's level table is all 0. Behaviour is
        identical to the straightforward per-sample form.
        """
        out = bytearray(n * 2)
        freq = self._freq
        vol = self._vol
        waves = self._waves
        enable = self._enable
        # --- per-channel buffer-constant precompute ---
        period = [max(1, freq[ch] + 1) for ch in range(NUM_CHANNELS)]
        # 1 for a stepping channel, 0 for one held by a low frequency value.
        run = [0 if freq[ch] <= FREQ_HOLD_MAX else 1 for ch in range(NUM_CHANNELS)]
        # One bank per channel (bank == channel index): in Compatible mode
        # bank 4 already mirrors bank 3's content via write()'s mirroring, so
        # no mode branch is needed here. Each table holds the channel's scaled
        # level per waveform step, all 0 for a disabled channel.
        amp = [
            _amp_table(waves[ch], vol[ch], (enable >> ch) & 1)
            for ch in range(NUM_CHANNELS)
        ]
        wave_mask = WAVE_LEN - 1  # hoisted out of the hot loop below
        # --- bind phase state to locals (scalars written back after the loop) ---
        clk = self._clk_frac
        period0, period1, period2, period3, period4 = period
        run0, run1, run2, run3, run4 = run
        amp0, amp1, amp2, amp3, amp4 = amp
        pc0, pc1, pc2, pc3, pc4 = self._phase_cnt
        pi0, pi1, pi2, pi3, pi4 = self._phase_idx

        for i in range(n):
            clk += CPU_CLOCK_HZ
            ticks = clk // AUDIO_SAMPLE_RATE
            clk %= AUDIO_SAMPLE_RATE

            sample = 0

            steps, pc0 = divmod(pc0 + ticks * run0, period0)
            pi0 = (pi0 + steps) & wave_mask  # wraps within one waveform
            sample += amp0[pi0]

            steps, pc1 = divmod(pc1 + ticks * run1, period1)
            pi1 = (pi1 + steps) & wave_mask
            sample += amp1[pi1]

            steps, pc2 = divmod(pc2 + ticks * run2, period2)
            pi2 = (pi2 + steps) & wave_mask
            sample += amp2[pi2]

            steps, pc3 = divmod(pc3 + ticks * run3, period3)
            pi3 = (pi3 + steps) & wave_mask
            sample += amp3[pi3]

            steps, pc4 = divmod(pc4 + ticks * run4, period4)
            pi4 = (pi4 + steps) & wave_mask
            sample += amp4[pi4]

            if sample > 32767:
                sample = 32767
            elif sample < -32768:
                sample = -32768

            # Signed 16-bit little-endian; masking yields two's-complement bytes.
            out[i * 2] = sample & 0xFF
            out[i * 2 + 1] = (sample >> 8) & 0xFF

        self._clk_frac = clk
        self._phase_cnt[0], self._phase_cnt[1], self._phase_cnt[2] = pc0, pc1, pc2
        self._phase_cnt[3], self._phase_cnt[4] = pc3, pc4
        self._phase_idx[0], self._phase_idx[1], self._phase_idx[2] = pi0, pi1, pi2
        self._phase_idx[3], self._phase_idx[4] = pi3, pi4
        return out


def _amp_table(wave: list[int], volume: int, enabled: int) -> list[int]:
    """The scaled level (((signed * volume) >> 4) * SCC_SCALE) >>
    SCC_SCALE_SHIFT for each of the WAVE_LEN waveform bytes, or all 0 when the
    channel is disabled."""
    table = [0] * WAVE_LEN
    if not enabled:
        return table
    for i in range(WAVE_LEN):
        raw = wave[i]
        signed = raw if raw < 128 else raw - 256  # unsigned byte -> signed 8-bit
        table[i] = (((signed * volume) >> 4) * SCC_SCALE) >> SCC_SCALE_SHIFT
    return table
