from __future__ import annotations

from dataclasses import dataclass, field
from typing import TypedDict

from msx.boundary import AUDIO_SAMPLE_RATE
from msx.clock import CPU_CLOCK_HZ, CoreClock
from msx.snapshot_schema import check_int, check_int_list, check_list, check_object

SCC_SCALE: int = 197        # per-channel amplitude scale in 1/16 units,
SCC_SCALE_SHIFT: int = 4    # applied after the volume's >> 4
# A channel's level is (((wave * volume) >> 4) * SCC_SCALE) >> SCC_SCALE_SHIFT,
# a scale of 12.3125: wave -128 at volume 15 gives -1478, wave 127 gives 1465.
# The scale comes from SCCLVL.BAS on a real SONY HB-F1XD with an SCC-I in slot
# 1 (2026-12-14): SCC channel 1 at volume 15 is 6.40 dB under PSG channel A at
# volume 15 (440 Hz squares, the fundamental); this scale gives -6.39 dB. The
# same scale serves every SCC (051649 and 052539); only the SCC-I was measured
# (openspec audio-scc).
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

# Deform register bits that change the sound (real HB-F1XD + SCC-I SCCDEF and
# SCCDEF2, 2026-12-14). Bits 6-7 rotate waveform reads (see _rotation); bits
# 2-4 are stored only.
DEFORM_FMLT0: int = 0x01   # period = freq >> 8 (pitch x256)
DEFORM_FMLT1: int = 0x02   # period = freq & 0xFF (pitch x16); wins over FMLT0
DEFORM_CNTRES: int = 0x20  # a frequency write also restarts the waveform
DEFORM_ROTAT0: int = 0x40  # rotate waveform reads (both chips)
DEFORM_ROTAT1: int = 0x80  # rotate bank 3 (051649 only)
_DEFORM_ROTATION: int = DEFORM_ROTAT0 | DEFORM_ROTAT1
# _rotation() value for a bank that does not rotate.
_NO_ROTATION: int = -1
# The range of the saved phase_age (a cycle difference).
_MAX_AGE: int = (1 << 53) - 1

# Recorded writes per frame (as the PSG's cap); a write past it is applied
# live only, and generate_samples ends with the live registers.
_MAX_EVENTS: int = 4096
# Decoded write operations recorded for the in-frame replay (see write()).
_OP_WAVE: int = 0         # index = bank * 32 + byte
_OP_WAVE_SHARED: int = 1  # Compatible bank 3: index = byte, banks 3 and 4
_OP_FREQ: int = 2         # index = channel, value = the 12-bit register
_OP_VOL: int = 3          # index = channel
_OP_ENABLE: int = 4
_OP_DEFORM: int = 5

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
    deform: int
    phase_age: int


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
    # Each channel's level table (_amp_table of its waveform, volume and
    # enable bit), kept between segments and frames: _apply marks the
    # channels whose waveform, volume or enable it changes in _amp_dirty
    # (bit N = channel N + 1), and _render rebuilds only those. Derived
    # state, not saved: _load marks every channel.
    _amp: list[list[int]] = field(
        default_factory=lambda: [[0] * WAVE_LEN for _ in range(NUM_CHANNELS)],
        init=False, repr=False
    )
    _amp_dirty: int = field(default=0x1F, init=False, repr=False)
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
    # The deform (test) register, 8 bits as written; see write() for where
    # each chip decodes it and _period() for the bits that act.
    _deform: int = field(default=0, init=False, repr=False)
    # In-frame write timing, as the PSG's: writes are recorded with the clock
    # record's cycle (build_machine gives the machine's record) as decoded
    # operations (cycle, op, index, value), and generate_samples replays them
    # at their sample positions from _base, the state at the frame's first
    # write. A bare SCC() has its own record at cycle 0.
    # PORT-NOTE: a port would use a small struct array for _events.
    _clock: CoreClock = field(default_factory=CoreClock, repr=False)
    _events: list[tuple[int, int, int, int]] = field(
        default_factory=list, init=False, repr=False
    )
    # PORT-NOTE: _base is a whole SccState copied into a dict (the waves and
    #   phase lists included) at a frame's first write, and generate_samples
    #   takes another copy for the registers it restores. A port keeps both
    #   as fixed register structs (waves [5][32]u8, freq/vol/phase [5])
    #   copied by value, and a `base_valid` flag in place of None.
    _base: SccState | None = field(default=None, init=False, repr=False)
    # The clock record's cycle the live phase (_phase_cnt, _phase_idx)
    # belongs to: the last frame window's end (generate_samples). A rotated
    # read finds the play index from it (_play_index). Saved as phase_age,
    # the cycles from it to the save.
    _phase_cycle: int = field(default=0, init=False, repr=False)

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
            return self._read_wave(addr >> 5, addr & 0x1F)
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
            return self._read_wave(4, addr & 0x1F)
        # The frequency/volume/enable block, the deform register, and any
        # no-function gap are all write-only on real hardware and read back as
        # 0xFF. A read of the deform register also writes 0xFF to it (real
        # HB-F1XD + SCC-I SCCROT part B, 2026-12-15: the waveform rotates
        # and FMLT1 plays 437 Hz after one read of &H98C0; references/docs/
        # "Konami SCC Sound Chip.md", "Weird Behaviour", for the 051649).
        if self._is_deform_offset(addr):
            self._record(_OP_DEFORM, 0, 0xFF)
        return 0xFF

    def _is_deform_offset(self, addr: int) -> bool:
        """Whether offset addr (0x80-0xFF) is the deform register: 0xC0-0xDF
        on the 052539 in both modes, 0xE0-0xFF on the 051649."""
        if self.is_052539:
            return 0xC0 <= addr < 0xE0
        return addr >= 0xE0

    def _read_wave(self, bank: int, byte: int) -> int:
        """Waveform byte `byte` of `bank`, offset by the play index of the
        bank's channel while the deform register rotates it."""
        if self._deform & _DEFORM_ROTATION:
            ch = self._rotation(bank)
            if ch != _NO_ROTATION:
                byte = (byte + self._play_index(ch, self._clock.cycle)) & (WAVE_LEN - 1)
        return self._waves[bank][byte] & 0xFF

    def _rotation(self, bank: int) -> int:
        """The channel whose play index offsets a read of `bank` under the
        current deform register, or _NO_ROTATION. Banks and the returned
        channel are 0-based; "channel N" below is 1-based (channel 1 is
        index 0).

        052539 (real HB-F1XD + SCC-I SCCROT A1/A2 and SCCROT2, 2026-12-15):
        bit 7 does nothing; bit 6 rotates every bank with its own channel in
        both modes. So in Compatible mode bank 3 (0x60-0x7F) follows channel
        4, and the 0xA0-0xBF readback of bank 4 follows channel 5 (openMSX's
        SCC::readWave has channel 5 for both). 051649 (references/docs/
        "Konami SCC Sound Chip.md" and openMSX; not measured): bit 6 alone
        rotates banks 0-2 with their own channel and bank 3 with channel 5,
        bit 7 alone bank 3 with channel 4, both bits banks 0-2 only."""
        rot = self._rotation_bits()
        if rot == 0:
            return _NO_ROTATION
        if self.is_052539:
            return bank
        if bank < 3:
            return _NO_ROTATION if rot == DEFORM_ROTAT1 else bank
        if rot == DEFORM_ROTAT0:
            return 4
        if rot == DEFORM_ROTAT1:
            return 3
        return _NO_ROTATION

    def _rotation_bits(self) -> int:
        """The deform register's rotation bits that act on this chip: bit 6
        only on the 052539 (bit 7 does nothing there), bits 6 and 7 on the
        051649."""
        rot = self._deform & _DEFORM_ROTATION
        if self.is_052539:
            return rot & DEFORM_ROTAT0
        return rot

    def _wave_write_blocked(self, bank: int) -> bool:
        """Whether the deform register blocks waveform writes to `bank`:
        a rotating bank, and with both rotation bits (051649) every bank."""
        rot = self._rotation_bits()
        if rot == 0:
            return False
        if rot == _DEFORM_ROTATION:
            return True
        return self._rotation(bank) != _NO_ROTATION

    def _play_index(self, ch: int, cycle: int) -> int:
        """The waveform index channel `ch` plays at clock-record `cycle`.

        It starts from the phase at _phase_cycle (the frame's replay base
        if the frame has records, else the live phase), steps by whole
        periods between the frame's records up to `cycle`, and applies their
        frequency and deform writes as _apply does. The audio steps on
        sample-quantized ticks, so the two can differ by one step at a step
        edge."""
        events = self._events
        base = self._base
        if events and base is not None:
            freq = base["freq"][ch]
            deform = base["deform"]
            cnt = base["phase_cnt"][ch]
            idx = base["phase_idx"][ch]
        else:
            freq = self._freq[ch]
            deform = self._deform
            cnt = self._phase_cnt[ch]
            idx = self._phase_idx[ch]
        at = self._phase_cycle
        for cyc, op, index, value in events:
            if cyc > cycle:
                break
            if cyc > at:
                cnt, idx = _advance(cnt, idx, _period(freq, deform), cyc - at)
                at = cyc
            if op == _OP_FREQ and index == ch:
                freq = value
                cnt = 0
                if deform & DEFORM_CNTRES:
                    idx = 0
            elif op == _OP_DEFORM:
                deform = value
        if cycle > at:
            cnt, idx = _advance(cnt, idx, _period(freq, deform), cycle - at)
        return idx

    def write(self, addr: int, value: int) -> None:
        """Write value to the register at the given offset from 0x9800
        (Compatible mode) or 0xB800 (Plus mode). The write is decoded here,
        applied at once and recorded for the in-frame replay (_record)."""
        addr = addr & 0xFF
        value = value & 0xFF
        wave_limit = 0xA0 if self._plus_mode else 0x80
        if addr < wave_limit:
            bank = addr >> 5
            byte = addr & 0x1F
            if self._deform & _DEFORM_ROTATION and self._wave_write_blocked(bank):
                # A rotating waveform cannot be written (real SCCROT A1:
                # FF written to byte 0 during &H40 never reads back, and
                # the RAM is unchanged after deform 0).
                return
            if not self._plus_mode and bank == 3:
                # Compatible mode only: channel 5 has no independent waveform
                # of its own, so it mirrors whatever channel 4 was just
                # written (openMSX SCC::writeWave; references/docs/"Konami SCC
                # Sound Chip.md": channel 4 shares its waveform with
                # channel 5).
                self._record(_OP_WAVE_SHARED, byte, value)
            else:
                self._record(_OP_WAVE, addr, value)
            return
        freq_vol_limit = 0xC0 if self._plus_mode else 0xA0
        if addr < freq_vol_limit:
            # Frequency/volume/enable block, mirrored twice within its 32-byte
            # span: only the low 4 bits of the offset are decoded.
            reg = addr & 0x0F
            if reg <= 0x09:
                ch = reg >> 1
                if (reg & 1) == 0:
                    freq = (self._freq[ch] & 0xF00) | value
                else:
                    freq = (self._freq[ch] & 0x0FF) | ((value & 0x0F) << 8)
                self._record(_OP_FREQ, ch, freq)
            elif reg <= 0x0E:
                self._record(_OP_VOL, reg - 0x0A, value & 0x0F)
            else:
                self._record(_OP_ENABLE, 0, value & 0x1F)
            return
        # The deform register: offsets 0xC0-0xDF on the 052539 in both modes
        # (real HB-F1XD + SCC-I SCCREG2, 2026-12-14: &H98C0, &H9FC0, &HB8C0,
        # &HBFC0 and &HBFDF reach it, &H98E0, &H9FE0 and &HB8E0 do not;
        # openMSX Mode::Compatible and Mode::Plus), 0xE0-0xFF on the 051649
        # (openMSX Mode::Real and references/docs/"Konami SCC Sound
        # Chip.md"; not measured). Everything else here has no function,
        # 0xA0-0xBF in Compatible mode on the 052539 included (openMSX
        # Mode::Compatible ignores it).
        if self._is_deform_offset(addr):
            self._record(_OP_DEFORM, 0, value)

    def _record(self, op: int, index: int, value: int) -> None:
        """Apply one decoded write and record it with the clock record's
        cycle; the frame's first record copies the state as the replay
        base."""
        events = self._events
        if len(events) < _MAX_EVENTS:
            if not events:
                self._base = self.snapshot()
            events.append((self._clock.cycle, op, index, value))
        self._apply(op, index, value)

    def _apply(self, op: int, index: int, value: int) -> None:
        """Apply one decoded write to the registers and the phase."""
        if op == _OP_WAVE:
            self._waves[index >> 5][index & 0x1F] = value
            self._amp_dirty |= 1 << (index >> 5)
        elif op == _OP_WAVE_SHARED:
            self._waves[3][index] = value
            self._waves[4][index] = value
            self._amp_dirty |= 0x18
        elif op == _OP_FREQ:
            self._freq[index] = value
            # A frequency write restarts the period count (openMSX
            # SCC::setFreqVol; real SCCDEF2: rewrites every 1 ms play
            # 89.8 Hz instead of 109.2). With CNTRES it also restarts the
            # waveform (real SCCDEF2: 20/1 ms silent, 20/20 ms 49.5 Hz).
            self._phase_cnt[index] = 0
            if self._deform & DEFORM_CNTRES:
                self._phase_idx[index] = 0
        elif op == _OP_VOL:
            self._vol[index] = value
            self._amp_dirty |= 1 << index
        elif op == _OP_ENABLE:
            self._enable = value
            self._amp_dirty = 0x1F
        else:
            self._deform = value

    # --------------------------------------------------------------- reset

    def reset(self) -> None:
        """Clear the channel enable and force Compatible mode. The waveforms,
        frequency and volume registers and the synthesis phase are kept.

        SCCRST.BAS on a real HB-F1XD with an SCC-I (2026-12-14): the tone stops
        at the reset, and after it an enable write alone sounds the old
        waveform at the old period and volume. openMSX SCC::reset() likewise
        clears only the deform register and the enable; the deform clear is
        taken from it (not measured).
        Only the 052539 was measured; the 051649 takes the same rule
        (openspec audio-scc "SCC reset keeps the sound registers"). A
        cartridge mapper re-selects Plus mode afterward if its own mode
        register calls for it."""
        self._record(_OP_ENABLE, 0, 0)
        self._record(_OP_DEFORM, 0, 0)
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
            "deform": self._deform,
            "phase_age": self._clock.cycle - self._phase_cycle,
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
            "deform": check_int(state["deform"], f"{label}.deform", 0, 0xFF),
            "phase_age": check_int(
                state["phase_age"], f"{label}.phase_age", -_MAX_AGE, _MAX_AGE
            ),
        }

    def apply_state(self, state: SccState) -> None:
        """Assign an already-parsed SccState (see parse_state). The writes
        recorded in the current frame are dropped."""
        self._events = []
        self._base = None
        self._load(state)

    def _load(self, state: SccState) -> None:
        """Assign every SccState field (apply_state, and the replay rewind)."""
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
        self._deform = state["deform"]
        self._phase_cycle = self._clock.cycle - state["phase_age"]
        self._amp_dirty = 0x1F

    def _restore_registers(self, state: SccState) -> None:
        """Assign the register fields of `state` and keep the phase (the
        phase_cnt, phase_idx, clk_frac and phase_age fields): the end of an
        in-frame replay. A new register field goes here and in _load."""
        self._waves = state["waves"]
        self._freq = state["freq"]
        self._vol = state["vol"]
        self._enable = state["enable"]
        self._deform = state["deform"]
        self._amp_dirty = 0x1F

    # -------------------------------------------------------- sample generation

    def generate_samples(
        self, n: int, frame_start: int = 0, frame_end: int = 0
    ) -> bytearray:
        """Return n signed 16-bit little-endian mono PCM samples.

        The writes recorded during the frame (write()) are replayed at their
        sample positions (cycle - frame_start) * n // (frame_end -
        frame_start), as PSG.generate_samples does: the state is rewound to
        the frame's first write, each segment between writes is rendered
        with the registers of that time, and the registers end as the live
        ones. With no recorded write, or no frame window, the whole buffer
        is one segment.
        """
        out = bytearray(n * 2)
        events = self._events
        base = self._base
        if frame_end > frame_start:
            phase_cycle = frame_end
        else:
            phase_cycle = self._clock.cycle
        if not events or frame_end <= frame_start or base is None:
            self._events = []
            self._base = None
            self._render(out, 0, n)
            self._phase_cycle = phase_cycle
            return out
        final = self.snapshot()
        self._load(base)
        span = frame_end - frame_start
        lo = 0
        for cyc, op, index, value in events:
            num = (cyc - frame_start) * n
            pos = num // span
            if pos < 0:
                pos = 0
            elif pos > n:
                pos = n
            if pos > lo:
                self._render(out, lo, pos)
                lo = pos
            if op == _OP_FREQ and 0 < num and pos < n:
                self._apply_freq_in_sample(
                    index, value,
                    (num % span) * CPU_CLOCK_HZ // (span * AUDIO_SAMPLE_RATE),
                )
            else:
                self._apply(op, index, value)
        if lo < n:
            self._render(out, lo, n)
        # The registers end as the live ones (this also covers writes past
        # the cap); the phase is the replay's.
        self._restore_registers(final)
        self._events = []
        self._base = None
        self._phase_cycle = phase_cycle
        return out

    def _apply_freq_in_sample(self, ch: int, value: int, before: int) -> None:
        """Apply a frequency write `before` ticks into the next sample to
        render: the channel first steps those ticks with its old period,
        then its count starts at -before, so the next step comes period + 1
        ticks after the write (real SCCCNT, 2026-12-15: a rewrite 1015 T
        after the last is silent, 1029 T steps once). `before` is at most
        81 and the sample renders at least 81 ticks, so the count is not
        negative after it. A held period (FREQ_HOLD_MAX or less) does not
        count, so its count stays 0, as _play_index has it.
        PORT-NOTE: _render's divide then never sees a negative count, so a
        truncating divide gives the same steps as Python's floor divmod."""
        cnt, idx = _advance(
            self._phase_cnt[ch], self._phase_idx[ch],
            _period(self._freq[ch], self._deform), before,
        )
        self._phase_idx[ch] = idx
        self._apply(_OP_FREQ, ch, value)
        if _period(value, self._deform) > FREQ_HOLD_MAX:
            self._phase_cnt[ch] -= before

    def _render(self, out: bytearray, lo: int, hi: int) -> None:
        """Render samples lo to hi - 1 of out with the current registers.

        Hot path (audio callback, 735 or 882 samples/frame): the registers are constant
        across a segment (generate_samples splits the frame at each write), so
        the per-channel period and level table (waveform, volume and enable
        folded together) are precomputed once, and the phase state is bound
        to locals — mirroring PSG._render
        (the PSG's hot loop), including its own per-channel loop unrolling
        ("channels 1 and 2: identical integration, unrolled for the hot loop").
        Phase still advances for every channel each sample (even disabled
        ones); a disabled channel's level table is all 0. Behaviour is
        identical to the straightforward per-sample form.
        """
        freq = self._freq
        vol = self._vol
        waves = self._waves
        enable = self._enable
        # --- per-channel buffer-constant precompute ---
        deform = self._deform
        per = [_period(freq[ch], deform) for ch in range(NUM_CHANNELS)]
        period = [per[ch] + 1 for ch in range(NUM_CHANNELS)]
        # 1 for a stepping channel, 0 for one held by a low period.
        run = [0 if per[ch] <= FREQ_HOLD_MAX else 1 for ch in range(NUM_CHANNELS)]
        # One bank per channel (bank == channel index): in Compatible mode
        # bank 4 already mirrors bank 3's content via write()'s mirroring, so
        # no mode branch is needed here. Each table holds the channel's scaled
        # level per waveform step, all 0 for a disabled channel; only the
        # channels a write changed are rebuilt (_amp_dirty).
        amp = self._amp
        dirty = self._amp_dirty
        if dirty:
            for ch in range(NUM_CHANNELS):
                if (dirty >> ch) & 1:
                    amp[ch] = _amp_table(waves[ch], vol[ch], (enable >> ch) & 1)
            self._amp_dirty = 0
        wave_mask = WAVE_LEN - 1  # hoisted out of the hot loop below
        # --- bind phase state to locals (scalars written back after the loop) ---
        clk = self._clk_frac
        period0, period1, period2, period3, period4 = period
        run0, run1, run2, run3, run4 = run
        amp0, amp1, amp2, amp3, amp4 = amp
        pc0, pc1, pc2, pc3, pc4 = self._phase_cnt
        pi0, pi1, pi2, pi3, pi4 = self._phase_idx

        for i in range(lo, hi):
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


def _advance(cnt: int, idx: int, per: int, ticks: int) -> tuple[int, int]:
    """The period count and waveform index after `ticks` clock ticks at
    period `per` (a step every per + 1 ticks; none at FREQ_HOLD_MAX or
    less), as _render steps them."""
    if per <= FREQ_HOLD_MAX:
        return cnt, idx
    steps, cnt = divmod(cnt + ticks, per + 1)
    return cnt, (idx + steps) & (WAVE_LEN - 1)


def _period(freq: int, deform: int) -> int:
    """The period a channel steps with: the frequency register through the
    deform register's multipliers, applied at once (real HB-F1XD + SCC-I
    SCCDEF part B, 2026-12-14: the deform written after the period still
    gives 437 Hz for FMLT1, 6990 Hz for FMLT0 and 437 Hz for both at period
    &HFFF). openMSX SCC::setFreqVol applies them only at the next frequency
    write."""
    if deform & DEFORM_FMLT1:
        return freq & 0xFF
    if deform & DEFORM_FMLT0:
        return freq >> 8
    return freq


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
