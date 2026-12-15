"""Western Digital WD2793 floppy disk controller (functional model).

Register-level chip emulation. Transfers are resolved to/from a whole 512-byte
sector buffer and paced by DRQ per byte (the MSX DISK ROM polls STATUS/DRQ, not
T-states), so the model is deterministic rather than cycle-accurate. Type I
commands are the exception: their step, settle and verify times run on the
machine clock (msx/clock.py), and the state catches up at each register
access. With an index input, READ SECTOR, WRITE SECTOR and READ ADDRESS
also wait on that clock for their field on the turning disk. Status-bit
constants and command decode follow openMSX ``WD2793.cc`` and the WD279X data sheet
(references/docs/WESTERN_DIGITAL_WD279X.md).

The status byte's bit meanings depend on the command type:
  Type I  (positioning): INDEX/TRACK00/CRC/SEEK_ERROR/HEAD_LOADED/WPRT/NOT_READY
  Type II/III (transfer): DRQ/LOST_DATA/CRC/RECORD_NOT_FOUND/REC_TYPE/WPRT/NOT_READY
BUSY (bit 0) is common to both.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TypedDict

from msx.clock import CPU_CLOCK_HZ, CoreClock
from msx.fdc.disk_drive import MAX_SECTOR_ID, DiskDrive
from msx.snapshot_schema import (
    SAFE_INT_MAX,
    check_bool,
    check_bytes,
    check_choice,
    check_int,
    check_object,
)


class Mode(Enum):
    """Controller transfer state (an enum, not a string, for a clean port)."""
    IDLE = 0
    READ = 1
    WRITE = 2
    WRITE_TRACK = 3
    SEARCH = 4  # BUSY, no DRQ: a Type II/III command waits for its field


class Type1Phase(Enum):
    """What a running Type I command waits for (NONE: no Type I command runs)."""
    NONE = 0
    STEP = 1    # the step time after a step pulse
    SETTLE = 2  # the head settle time before a verify
    VERIFY = 3  # an ID field with the TRACK number
    NO_INDEX = 4  # a verify with no disk: index pulses to start the search
    VERIFY_ID = 5  # a matching verify: the next ID field to pass the head

# Status register bits (shared byte; meaning depends on command type).
BUSY: int = 0x01
S_DRQ: int = 0x02             # Type II/III: data request
INDEX: int = 0x02             # Type I: index pulse (0 with no index input)
TRACK00: int = 0x04           # Type I: head at track 0
CRC_ERROR: int = 0x08
SEEK_ERROR: int = 0x10        # Type I
RECORD_NOT_FOUND: int = 0x10  # Type II/III: addressed sector absent
HEAD_LOADED: int = 0x20       # Type I: the HLD output (HLT is tied high on MSX)
LOST_DATA: int = 0x04         # Type II/III
RECORD_TYPE: int = 0x20       # Type II/III
WRITE_PROTECTED: int = 0x40
NOT_READY: int = 0x80

# Status bits a Type II / Type III command clears when it starts.
_TYPE2_CLEAR: int = LOST_DATA | RECORD_NOT_FOUND | RECORD_TYPE | WRITE_PROTECTED
_TYPE3_CLEAR: int = LOST_DATA | RECORD_NOT_FOUND | RECORD_TYPE

# Type I command flags.
T_FLAG: int = 0x10            # STEP/STEP-IN/STEP-OUT: update TRACK too
H_FLAG: int = 0x08            # load the head at the start
V_FLAG: int = 0x04            # verify the track after the last step
STEP_RATE: int = 0x03         # r1r0: index into STEP_CYCLES
# FORCE INTERRUPT condition bit: hold INTRQ until a plain 0xD0.
IMMEDIATE_IRQ: int = 0x08
# FORCE INTERRUPT condition bit: INTRQ at the next index pulse.
INDEX_IRQ: int = 0x04

SECTOR_SIZE: int = 512
# Approximate 2DD MFM track capacity; WRITE TRACK consumes this many bytes then
# terminates. The DISK ROM polls DRQ (not a byte count), so any value in this
# range works — the exact count is not observable by software.
TRACK_BYTES: int = 6250


def _ms_to_cycles(ms: int) -> int:
    return CPU_CLOCK_HZ * ms // 1000


# Type I times for the 1 MHz FDC clock of MSX machines, in CPU T-states
# (WD279X data sheet; openMSX WD2793::step uses the same step times).
STEP_CYCLES: tuple[int, int, int, int] = (
    _ms_to_cycles(6), _ms_to_cycles(12), _ms_to_cycles(20), _ms_to_cycles(30),
)
SETTLE_CYCLES: int = _ms_to_cycles(30)
# No ID field with the TRACK number within 5 revolutions (300 rpm): seek error.
VERIFY_FAIL_CYCLES: int = _ms_to_cycles(1000)
# HLD drops after 15 index pulses with the controller idle (300 rpm).
HEAD_UNLOAD_CYCLES: int = _ms_to_cycles(3000)

# The index input of a connection style that models the rotation: a pulse
# every turn (300 rpm; real HB-F1XD FDCIDX.BAS: every 200 ms, about 1 ms
# wide). INDEX_NEVER as the window end: the drive does not stop.
INDEX_PERIOD_CYCLES: int = _ms_to_cycles(200)
INDEX_WIDTH_CYCLES: int = _ms_to_cycles(1)
INDEX_NEVER: int = SAFE_INT_MAX
# Index pulses counted for the waits, strictly after the wait starts. The
# data sheet says 15 pulses and 5 revolutions. A real HB-F1XD (FDCIDX2.BAS,
# 2026-12-15) drops HLD at the 15th index rise after a RESTORE written at
# four known disk angles, and ends a verify miss at the 6th rise after the
# search start.
HEAD_UNLOAD_PULSES: int = 15
VERIFY_FAIL_PULSES: int = 6


def _us_to_cycles(us: int) -> int:
    return CPU_CLOCK_HZ * us // 1000000


# The sector ID fields on a turning disk, as angles after an index edge.
# Fitted to a real HB-F1XD: RADDR3.BAS (2026-12-14) found IDs 1-9 in order,
# about 20 ms apart, 39 ms from ID 9 to ID 1 across the index gap; RADDR4.BAS
# (2026-12-15) put ID 1 at 4.54 ms on both sides (READ ADDRESS, part A) and
# IDs 3, 4, 5 and 8 on one line of step 20.08 ms (verify ends, part B).
# 8 steps + 39.36 ms fill the 200 ms turn. The data field's first byte comes
# 45 bytes after the ID's C byte (C H R N CRC CRC, gap 2 22, sync 12, data
# mark 4, the byte itself).
ID_FIRST_CYCLES: int = _us_to_cycles(4540)
ID_STEP_CYCLES: int = _us_to_cycles(20080)
ID_TO_DATA_CYCLES: int = _us_to_cycles(1440)
# A verify ends 8 bytes after the ID field's C byte: the H, R, N and CRC
# bytes (5) and about 3 more. Fitted to a real HB-F1XD (RADDR4.BAS part B,
# 2026-12-15, with ID 1 at 4.54 ms from part A).
ID_CRC_END_CYCLES: int = _us_to_cycles(260)
# _search_angle for a READ ADDRESS: the next ID field of any sector.
_ANY_ID: int = -1


def _id_angle(sector: int) -> int:
    """The angle at which the C byte of sector `sector`'s ID field has
    passed the head (1 <= sector <= MAX_SECTOR_ID)."""
    return ID_FIRST_CYCLES + (sector - 1) * ID_STEP_CYCLES


def _id_crc(c: int, h: int, r: int, n: int) -> int:
    """CRC-CCITT (polynomial 0x1021, start 0xFFFF) of an ID field: the
    three A1 sync marks, the FE address mark, then C H R N. Matches the CRC
    bytes a real HB-F1XD reads (RADDR3.BAS: 00 01 08 02 gives 47C7)."""
    crc = 0xFFFF
    for value in (0xA1, 0xA1, 0xA1, 0xFE, c & 0xFF, h & 0xFF, r & 0xFF, n & 0xFF):
        crc ^= value << 8
        for _bit in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def _is_type1(command: int) -> bool:
    """Type I (positioning) or FORCE INTERRUPT -- both read STATUS the same way."""
    return (command & 0x80) == 0 or (command & 0xF0) == 0xD0


def _is_restore_or_seek(command: int) -> bool:
    """RESTORE (0x0X) or SEEK (0x1X): the Type I commands that step toward
    a target track and always update TRACK."""
    return (command & 0xE0) == 0x00


class WD2793State(TypedDict):
    """Save-state schema for WD2793.snapshot()/apply_state().

    ``drive`` is not part of this state -- it's a live alias into whatever
    list the connection-style layer owns, reattached by the machine's own
    construction, same as a mapper's rom: bytes is never part of
    Mapper.snapshot().
    """

    command_reg: int
    track_reg: int
    sector_reg: int
    data_reg: int
    status_reg: int
    intrq: bool
    drq: bool
    mode: int
    buffer: bytearray
    index: int
    step_dir: int
    immediate_irq: bool
    type1_phase: int
    # Cycles from the save to the end of the current Type I phase (0 if due).
    type1_cycles_left: int
    hld: bool
    # Cycles from the controller going idle with the head loaded to the save.
    hld_idle_cycles: int
    # The READ SECTOR in progress ends with CRC ERROR.
    crc_error_pending: bool
    # With an index input: the index pulses the running wait (the head
    # unload, or a verify search) still needs.
    index_wait_left: int
    # A FORCE INTERRUPT with the index condition waits for its pulse.
    index_irq_armed: bool
    # With an index input, a Type II/III command in mode SEARCH: no ID field
    # matches (it ends at a counted index pulse, index_wait_left) ...
    search_miss: bool
    # ... else the angle of its first DRQ (-1: the next ID field of any
    # sector, a READ ADDRESS) ...
    search_angle: int
    # ... which comes strictly after this many cycles from the save.
    search_delay: int


# PORT-NOTE: key set read from the TypedDict at import time (see
#   msx/vdp/v9938.py's _STATE_KEYS note: serde `deny_unknown_fields` in Rust,
#   a constexpr key array in C++).
_STATE_KEYS: frozenset[str] = frozenset(WD2793State.__annotations__)


@dataclass
class WD2793:
    """WD2793 controller bound to a single selected drive.

    The connection-style interface sets ``drive`` on drive-select and updates
    ``drive.side`` on side-select before issuing transfer commands.
    """

    # PORT-NOTE: this is a live alias into whatever list the connection-style
    #   layer (e.g. FloppyDisk.drives) owns, reassigned on every drive-select
    #   write and read again inside several command handlers below. Fine under
    #   Python's GC/reference semantics.
    # Rust equivalent: this struct can't both own nothing and hold a
    #   persistent &mut into an element a sibling struct owns -- resolve by
    #   threading a selected-drive index/parameter through instead of storing
    #   a reference here.
    # C++ equivalent: a raw/shared pointer alias works, but is worth avoiding
    #   for the same lifetime-safety reason -- prefer a selected-drive index
    #   passed explicitly, same as the Rust shape.
    # Kept as-is here because: port target/shape not decided yet -- no
    #   C++/Rust port exists yet (see CLAUDE.md's "pure Python" tech-stack
    #   note), and the fix touches this class's entire public API plus every
    #   caller.
    drive: DiskDrive | None = None
    command_reg: int = 0
    track_reg: int = 0
    sector_reg: int = 1
    data_reg: int = 0
    status_reg: int = 0
    _intrq: bool = False
    _drq: bool = False
    _mode: Mode = Mode.IDLE
    _buffer: bytearray = field(default_factory=bytearray)
    _index: int = 0
    _step_dir: int = 1
    _immediate_irq: bool = False
    _clock: CoreClock = field(default_factory=CoreClock, repr=False)
    _phase: Type1Phase = Type1Phase.NONE
    _event_cycle: int = 0
    _hld: bool = False
    # The idle time for the head unload is _hld_base_age + (clock.cycle -
    # _hld_base_cycle). Two fields, so a restored state with more idle
    # cycles than the clock's count needs no base below zero (an unsigned
    # clock in a native core).
    _hld_base_cycle: int = 0
    _hld_base_age: int = 0
    # The READ SECTOR in progress reads a sector whose data field fails its
    # CRC: CRC_ERROR is set after the last byte. Latched at the start of the
    # command, so a save state taken in the middle keeps the result.
    _crc_error_pending: bool = False
    # The READY input's drive part: the connection style sets it from its
    # motor model before each register access. True for a WD2793 that no
    # connection style drives (READY then follows the disk alone). Not saved:
    # the connection style sets it again before the next access.
    motor_ready: bool = True
    # The index input: set by a connection style that models the rotation
    # (set_index_window). False: no index pulses reach the controller, so
    # the head unload and the verify use fixed times and INDEX reads 0.
    index_input: bool = False
    # The index window: the disk angle is _index_angle cycles past an index
    # edge at cycle _index_base, and the drive turns until _index_end. Not
    # saved: the connection style sets it again at a load.
    _index_base: int = 0
    _index_angle: int = 0
    _index_end: int = 0
    # The counted wait: _index_left pulses after cycle _index_from.
    _index_left: int = HEAD_UNLOAD_PULSES
    _index_from: int = 0
    # FORCE INTERRUPT 0xD4: INTRQ at the first pulse after _index_irq_from.
    _index_irq_armed: bool = False
    _index_irq_from: int = 0
    # Mode SEARCH: a miss ends at a counted index pulse (_index_left); else
    # the first DRQ comes at the first cycle after _search_from where the
    # disk angle is _search_angle (_ANY_ID: any ID field on the track).
    # Type1Phase.VERIFY_ID waits for the first ID field whose CRC has
    # passed after _search_from.
    _search_miss: bool = False
    _search_angle: int = 0
    _search_from: int = 0

    def __post_init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Power-on/reset state, then RESTORE, as openMSX WD2793::reset does.
        drive is kept: reset() does not disconnect the selected drive."""
        self.track_reg = 0
        self.sector_reg = 1
        self.data_reg = 0
        self.status_reg = 0
        self._intrq = False
        self._drq = False
        self._immediate_irq = False
        self._mode = Mode.IDLE
        self._buffer = bytearray()
        self._index = 0
        self._step_dir = 1
        self._phase = Type1Phase.NONE
        self._hld = False
        self._crc_error_pending = False
        self._index_left = HEAD_UNLOAD_PULSES
        self._index_from = self._clock.cycle
        self.set_command(0x03)

    # -- Register writes ---------------------------------------------------

    def set_command(self, value: int) -> None:
        self._stop_running_command()
        self._crc_error_pending = False
        self._index_irq_armed = False
        value &= 0xFF
        self.command_reg = value
        self._intrq = False  # a new command clears INTRQ
        high = value & 0xF0
        if high == 0xD0:
            self._force_interrupt(value)
        elif (value & 0x80) == 0:
            self._type1(value)
        elif high in (0x80, 0x90):
            self._read_sector()
        elif high in (0xA0, 0xB0):
            self._write_sector()
        elif high == 0xC0:
            self._read_address()
        elif high == 0xF0:
            self._write_track()
        else:  # 0xE0 READ TRACK: not needed for the MSX boot path
            self._hld = True
            self.status_reg = 0
            self._end_command()

    def set_track(self, value: int) -> None:
        self.catch_up()
        self.track_reg = value & 0xFF

    def set_sector(self, value: int) -> None:
        self.catch_up()
        self.sector_reg = value & 0xFF

    def set_data(self, value: int) -> None:
        self.catch_up()
        value &= 0xFF
        self.data_reg = value
        if self._mode == Mode.WRITE:
            self._buffer.append(value)
            self._index += 1
            if self._index >= SECTOR_SIZE:
                if self.drive is not None:
                    self.drive.write_sector(
                        self.drive.track, self.drive.side, self.sector_reg, bytes(self._buffer)
                    )
                self._end_command()
        elif self._mode == Mode.WRITE_TRACK:
            self._index += 1
            if self._index >= TRACK_BYTES:
                if self.drive is not None:
                    self.drive.format_track(self.drive.track, self.drive.side)
                self._end_command()

    # -- Register reads ----------------------------------------------------

    def get_status(self) -> int:
        """Rebuild the live bits into STATUS and return it, as openMSX
        WD2793::getStatusReg does. Clears INTRQ, but not the
        immediate-interrupt latch."""
        self.catch_up()
        status = self.status_reg
        if _is_type1(self.command_reg):
            status &= ~(INDEX | TRACK00 | HEAD_LOADED | WRITE_PROTECTED)
            if self._at_track00():
                status |= TRACK00
            if self._write_protect_signal():
                status |= WRITE_PROTECTED
            if self._hld:
                status |= HEAD_LOADED
            if self._index_on(self._clock.cycle):
                status |= INDEX
        elif self._drq:
            status |= S_DRQ
        else:
            status &= ~S_DRQ
        if self._ready():
            status &= ~NOT_READY
        else:
            status |= NOT_READY
        self.status_reg = status & 0xFF
        self._intrq = False
        return self.status_reg

    def get_track(self) -> int:
        self.catch_up()
        return self.track_reg & 0xFF

    def get_sector(self) -> int:
        self.catch_up()
        return self.sector_reg & 0xFF

    def get_data(self) -> int:
        self.catch_up()
        if self._mode == Mode.READ and self._index < len(self._buffer):
            value = self._buffer[self._index]
            self._index += 1
            self.data_reg = value
            if self._index >= len(self._buffer):
                # WD279X data sheet, READ SECTOR: a CRC error at the end of
                # the data field sets status bit 3 and ends the command.
                if self._crc_error_pending:
                    self.status_reg |= CRC_ERROR
                    self._crc_error_pending = False
                self._end_command()  # last byte consumed
            return value
        return self.data_reg & 0xFF

    def get_irq(self) -> bool:
        self.catch_up()
        return self._intrq or self._immediate_irq

    def get_drq(self) -> bool:
        self.catch_up()
        return self._drq

    # -- Drive signals -------------------------------------------------------

    def _ready(self) -> bool:
        return self.drive is not None and self.drive.has_disk and self.motor_ready

    def _index_pulses(self) -> bool:
        # A disk in the drive can give index pulses. With an index input,
        # when they come is the index window's job (_index_on,
        # _nth_edge_after); without one, a disk counts as turning whatever
        # the motor.
        return self.drive is not None and self.drive.has_disk

    def set_index_window(self, base: int, angle: int, end: int) -> None:
        """Set the index input: at cycle `base` the disk is `angle` cycles
        past an index edge (0 <= angle < INDEX_PERIOD_CYCLES), and it turns
        until cycle `end` (INDEX_NEVER: no stop planned). No pulse starts
        at or after `end`. The caller runs catch_up() first, so the pulses
        before `base` are counted with the old window."""
        self._index_base = base
        self._index_angle = angle
        self._index_end = end
        # A count or 0xD4 wait that caught up before `base` continues from
        # `base` (no pulse came in between: the caller caught up first).
        if self._index_from < base:
            self._index_from = base
        if self._index_irq_from < base:
            self._index_irq_from = base
        if self._search_from < base:
            self._search_from = base

    def _angle_at(self, cycle: int) -> int:
        # cycle >= _index_base: the window is set before any later access.
        return (self._index_angle + cycle - self._index_base) % INDEX_PERIOD_CYCLES

    def _index_on(self, now: int) -> bool:
        """The index input is in a pulse at `now`."""
        return (
            self.index_input
            and self._index_pulses()
            and now < self._index_end
            and self._angle_at(now) < INDEX_WIDTH_CYCLES
        )

    def _nth_edge_after(self, cycle: int, count: int) -> int:
        """The cycle of the `count`-th index edge after `cycle`, or -1 when
        it does not come (no disk, or the drive stops first)."""
        if not self._index_pulses():
            return -1
        edge = cycle + INDEX_PERIOD_CYCLES - self._angle_at(cycle)
        edge += (count - 1) * INDEX_PERIOD_CYCLES
        if edge >= self._index_end:
            return -1
        return edge

    def _edges_between(self, start: int, stop: int) -> int:
        """The index edges after `start`, up to and at `stop`."""
        if not self._index_pulses():
            return 0
        last = stop
        if last >= self._index_end:
            last = self._index_end - 1
        if last <= start:
            return 0
        return (self._angle_at(start) + last - start) // INDEX_PERIOD_CYCLES

    def _advance_index_wait(self, now: int) -> int:
        """The cycle of the pulse that ends the counted wait, if it has come
        by `now`; else count the pulses up to `now` and return -1."""
        edge = self._nth_edge_after(self._index_from, self._index_left)
        if 0 <= edge <= now:
            return edge
        self._index_left -= self._edges_between(self._index_from, now)
        self._index_from = now
        return -1

    def _start_index_wait(self, now: int, pulses: int) -> None:
        self._index_left = pulses
        self._index_from = now

    def _catch_up_index_irq(self, now: int) -> None:
        """Raise INTRQ at the first index pulse after a 0xD4."""
        edge = self._nth_edge_after(self._index_irq_from, 1)
        if 0 <= edge <= now:
            self._index_irq_armed = False
            self._intrq = True
        else:
            self._index_irq_from = now

    def _at_track00(self) -> bool:
        # openMSX's DummyDrive (no drive selected) never reports track 0.
        return self.drive is not None and self.drive.track == 0

    def _write_protect_signal(self) -> bool:
        # An empty drive reports write-protected (real SONY HB-F1XD,
        # FDCNODSK.BAS 2026-11-11: RESTORE ends at 0xC4), but a missing one
        # does not (FDCDRVB.BAS 2026-12-11: drive B on the one-drive HB-F1XD
        # ends at 0x80). openMSX's DummyDrive reports it for both.
        if self.drive is None:
            return False
        return not self.drive.has_disk or self.drive.write_protected

    def _sector_found(self, sector: int) -> bool:
        """The head's track has an ID field for `sector`, and TRACK matches
        the track in the head's sector IDs (the head position itself)."""
        if self.drive is None or self.track_reg != self.drive.track:
            return False
        return self.drive.has_sector(self.drive.track, self.drive.side, sector)

    def _sector_on_head_track(self) -> bytes | None:
        """The addressed sector's data, or None when _sector_found fails."""
        if self.drive is None or not self._sector_found(self.sector_reg):
            return None
        return self.drive.read_sector(self.drive.track, self.drive.side, self.sector_reg)

    # -- Command implementations ------------------------------------------

    def attach_clock(self, clock: CoreClock) -> None:
        """Time the Type I steps on the machine's clock record
        (msx/clock.py)."""
        self._clock = clock

    def catch_up(self) -> None:
        """Bring the controller up to now: raise the INTRQ of a 0xD4 at its
        index pulse, end a sector search that is due (start the transfer or
        RECORD NOT FOUND), run every Type I event that is due, then drop HLD
        when the controller has been idle for 15 index pulses. Every
        register access runs it; the interface also runs it before a drive
        or side select, so due steps reach the drive selected when they were
        due."""
        if (
            self._phase is Type1Phase.NONE
            and not self._hld
            and not self._index_irq_armed
            and self._mode is not Mode.SEARCH
        ):
            return  # no Type I event, no head to unload, no 0xD4, no search
        now = self._clock.cycle
        if self._index_irq_armed:
            self._catch_up_index_irq(now)
        if self._mode is Mode.SEARCH:
            self._catch_up_search(now)
        if self._phase is Type1Phase.NO_INDEX and self._index_pulses():
            self._phase = Type1Phase.NONE
            self._verify_search(now)  # a disk is in: the search starts now
        while self._phase is not Type1Phase.NONE and self._phase is not Type1Phase.NO_INDEX:
            if self._phase is Type1Phase.VERIFY_ID:
                if not self._index_pulses():
                    self._phase = Type1Phase.NO_INDEX  # the disk went out
                    break
                due = self._next_id_after(self._search_from, ID_CRC_END_CYCLES)[0]
                if due < 0 or due > now:
                    break  # not due yet, or never (a stopped drive): wait
                self._event_cycle = due
            elif self._phase is Type1Phase.VERIFY and self.index_input:
                if not self._index_pulses():
                    self._phase = Type1Phase.NO_INDEX  # the disk went out
                    break
                due = self._advance_index_wait(now)
                if due < 0:
                    break
                self._event_cycle = due  # the miss ends at that pulse
            elif self._event_cycle > now:
                break
            elif self._phase is Type1Phase.VERIFY and not self._index_pulses():
                self._phase = Type1Phase.NO_INDEX  # the disk went out
                break
            self._type1_event()
        if self._hld:
            self._update_head_unload(now)

    def _update_head_unload(self, now: int) -> None:
        """Drop HLD after 15 index pulses of idle time. With no index
        input that is a fixed time, and with no disk the idle count restarts
        at `now`. With an index input it is counted pulses, and the count
        holds while no pulses come."""
        idle = self._phase is Type1Phase.NONE and (self.status_reg & BUSY) == 0
        if not idle:
            return
        if self.index_input:
            if self._advance_index_wait(now) >= 0:
                self._hld = False
            return
        if not self._index_pulses():
            self._start_idle(now)  # no index pulses to count yet
        elif self._idle_cycles(now) >= HEAD_UNLOAD_CYCLES:
            self._hld = False

    def _start_idle(self, now: int) -> None:
        """Start the idle time for the head unload at `now`."""
        self._hld_base_cycle = now
        self._hld_base_age = 0
        self._start_index_wait(now, HEAD_UNLOAD_PULSES)

    def _idle_cycles(self, now: int) -> int:
        return self._hld_base_age + (now - self._hld_base_cycle)

    def _type1(self, value: int) -> None:
        self._mode = Mode.IDLE
        self._drq = False
        self.status_reg &= ~(SEEK_ERROR | CRC_ERROR)
        self.status_reg |= BUSY
        if value & H_FLAG:
            self._hld = True
        elif (value & V_FLAG) == 0:
            self._hld = False
        now = self._clock.cycle
        high = value & 0xF0
        if high == 0x00:            # RESTORE
            self.track_reg = 0xFF
            self.data_reg = 0
            self._seek_step(now)
        elif high == 0x10:          # SEEK
            self._seek_step(now)
        else:
            if high in (0x40, 0x50):    # STEP-IN
                self._step_dir = 1
            elif high in (0x60, 0x70):  # STEP-OUT
                self._step_dir = -1
            self._step_pulse(now)       # STEP (0x20/0x30) reuses the direction

    def _type1_event(self) -> None:
        """End the current Type I phase at its own cycle, not at the access
        that noticed it, so a late access does not stretch the command."""
        now = self._event_cycle
        phase = self._phase
        self._phase = Type1Phase.NONE
        if phase == Type1Phase.STEP:
            if _is_restore_or_seek(self.command_reg):   # next step
                self._seek_step(now)
            else:
                self._steps_done(now)
        elif phase == Type1Phase.SETTLE:
            if self._index_pulses():
                self._verify_search(now)
            else:
                self._phase = Type1Phase.NO_INDEX   # no disk: no ID field
        elif phase == Type1Phase.VERIFY_ID:  # the ID field has passed
            self._end_type1(now)
        else:  # VERIFY: 5 revolutions with no ID field of this track
            self.status_reg |= SEEK_ERROR
            self._end_type1(now)

    def _seek_step(self, now: int) -> None:
        """One SEEK decision: done when TRACK equals DATA, else a step
        toward DATA. Each step moves TRACK one closer, so a seek ends
        within 255 steps."""
        if self.track_reg == self.data_reg:
            self._steps_done(now)
            return
        self._step_dir = 1 if self.data_reg > self.track_reg else -1
        self._step_pulse(now)

    def _step_pulse(self, now: int) -> None:
        """One head step in the current direction, then the step time.
        TRACK follows it for RESTORE/SEEK and when the T flag is set. A step
        out that finds the head at track 0 ends the steps with TRACK = 0."""
        command = self.command_reg
        inward = self._step_dir > 0
        if (command & T_FLAG) or _is_restore_or_seek(command):
            if inward:
                self.track_reg = (self.track_reg + 1) & 0xFF
            else:
                self.track_reg = (self.track_reg - 1) & 0xFF
        if not inward and self._at_track00():
            self.track_reg = 0
            self._steps_done(now)
            return
        if self.drive is not None:
            self.drive.step(inward)
        self._phase = Type1Phase.STEP
        self._event_cycle = now + STEP_CYCLES[command & STEP_RATE]

    def _steps_done(self, now: int) -> None:
        """After the last step: end, or with V load the head and settle
        before the verify."""
        if self.command_reg & V_FLAG:
            self._hld = True
            self._phase = Type1Phase.SETTLE
            self._event_cycle = now + SETTLE_CYCLES
        else:
            self._end_type1(now)

    def _verify_search(self, now: int) -> None:
        """Look for an ID field of TRACK from cycle `now`: a match ends the
        command (with an index input, when the next ID field has passed),
        else SEEK_ERROR after 5 revolutions."""
        if self._track_id_found():
            if self.index_input:
                self._phase = Type1Phase.VERIFY_ID
                self._search_from = now
                return
            self._end_type1(now)
        else:
            self._phase = Type1Phase.VERIFY
            self._event_cycle = now + VERIFY_FAIL_CYCLES
            self._start_index_wait(now, VERIFY_FAIL_PULSES)

    def _track_id_found(self) -> bool:
        """The head's track has ID fields and their track equals TRACK."""
        return self._sector_found(1)

    def _end_type1(self, now: int) -> None:
        self._end_command()
        self._start_idle(now)

    def _start_transfer(self, clear: int) -> bool:
        """Clear the given status bits and set BUSY; end the command and
        return False when no disk is ready (openMSX startType2Cmd /
        startType3Cmd)."""
        self.status_reg &= ~clear
        self.status_reg |= BUSY
        self._hld = True
        if not self._ready():
            self._end_command()
            return False
        return True

    def _read_sector(self) -> None:
        if not self._start_transfer(_TYPE2_CLEAR):
            return
        if self.index_input:
            self._start_sector_search()
        elif self._sector_found(self.sector_reg):
            self._begin_read()
        else:
            self.status_reg |= RECORD_NOT_FOUND
            self._end_command()

    def _begin_read(self) -> None:
        """Start the READ SECTOR transfer of the addressed sector (found)."""
        data = self._sector_on_head_track()
        assert data is not None and self.drive is not None  # _sector_found
        self._crc_error_pending = self.drive.sector_has_crc_error(
            self.drive.track, self.drive.side, self.sector_reg
        )
        self._buffer = bytearray(data)
        self._index = 0
        self._mode = Mode.READ
        self._drq = True
        self.status_reg = BUSY | S_DRQ

    def _write_sector(self) -> None:
        if not self._start_transfer(_TYPE2_CLEAR):
            return
        assert self.drive is not None
        if self.drive.write_protected:
            self.status_reg |= WRITE_PROTECTED
            self._end_command()
            return
        if self.index_input:
            self._start_sector_search()
        elif self._sector_found(self.sector_reg):
            self._begin_write()
        else:
            self.status_reg |= RECORD_NOT_FOUND
            self._end_command()

    def _begin_write(self) -> None:
        self._buffer = bytearray()
        self._index = 0
        self._mode = Mode.WRITE
        self._drq = True
        self.status_reg = BUSY | S_DRQ

    def _write_track(self) -> None:
        if not self._start_transfer(_TYPE3_CLEAR):
            return
        assert self.drive is not None
        if self.drive.write_protected:
            self.status_reg |= WRITE_PROTECTED
            self._end_command()
            return
        self._index = 0
        self._mode = Mode.WRITE_TRACK
        self._drq = True
        self.status_reg = BUSY | S_DRQ

    def _read_address(self) -> None:
        if not self._start_transfer(_TYPE3_CLEAR):
            return
        if not self._track_has_ids():
            self.status_reg |= RECORD_NOT_FOUND  # no sector IDs on this track
            self._end_command()
        elif self.index_input:
            self._search_miss = False
            self._search_angle = _ANY_ID
            self._search_from = self._clock.cycle
            self._mode = Mode.SEARCH
        else:
            self._begin_read_address(1)  # no rotation: sector 1

    def _track_has_ids(self) -> bool:
        assert self.drive is not None  # a ready drive
        return self.drive.has_sector(self.drive.track, self.drive.side, 1)

    def _begin_read_address(self, sector: int) -> None:
        """Transfer the ID field of `sector` on the head's track: C H R N
        and its CRC. SECTOR gets C, as on the real WD2793."""
        assert self.drive is not None
        track = self.drive.track & 0xFF
        side = self.drive.side & 1
        crc = _id_crc(track, side, sector, 2)
        self._buffer = bytearray([track, side, sector & 0xFF, 2, crc >> 8, crc & 0xFF])
        self._index = 0
        self._mode = Mode.READ
        self._drq = True
        self.status_reg = BUSY | S_DRQ
        self.sector_reg = track

    # -- Sector search on a turning disk (index input) ---------------------

    def _start_sector_search(self) -> None:
        """READ SECTOR / WRITE SECTOR with an index input: wait for the data
        field of the addressed sector, or count index pulses to a miss."""
        now = self._clock.cycle
        self._mode = Mode.SEARCH
        if self._sector_found(self.sector_reg):
            self._search_miss = False
            data_angle = _id_angle(self.sector_reg) + ID_TO_DATA_CYCLES
            self._search_angle = data_angle % INDEX_PERIOD_CYCLES
            # The ID field must pass after the write: the data comes after
            # the write plus the ID-to-data time.
            self._search_from = now + ID_TO_DATA_CYCLES
        else:
            self._search_miss = True
            self._start_index_wait(now, VERIFY_FAIL_PULSES)

    def _next_angle_after(self, start: int, angle: int) -> int:
        """The first cycle after `start` where the disk is at `angle`, or -1
        when it does not come (no disk, or the drive stops first)."""
        if not self._index_pulses():
            return -1
        delta = (angle - self._angle_at(start)) % INDEX_PERIOD_CYCLES
        if delta == 0:
            delta = INDEX_PERIOD_CYCLES
        cycle = start + delta
        if cycle >= self._index_end:
            return -1
        return cycle

    def _search_due(self) -> tuple[int, int]:
        """(cycle, sector) of the first DRQ of a found search, or (-1, 0)
        when it does not come with this window."""
        if self._search_angle != _ANY_ID:
            return self._next_angle_after(self._search_from, self._search_angle), self.sector_reg
        return self._next_id_after(self._search_from, 0)

    def _next_id_after(self, start: int, offset: int) -> tuple[int, int]:
        """(cycle, sector) of the first ID field on the head's track to
        reach `offset` cycles past its angle after `start`, or (-1, 0) when
        none comes with this window."""
        assert self.drive is not None
        best = -1
        best_sector = 0
        for sector in range(1, MAX_SECTOR_ID + 1):
            if not self.drive.has_sector(self.drive.track, self.drive.side, sector):
                continue
            angle = (_id_angle(sector) + offset) % INDEX_PERIOD_CYCLES
            cycle = self._next_angle_after(start, angle)
            if cycle >= 0 and (best < 0 or cycle < best):
                best = cycle
                best_sector = sector
        return best, best_sector

    def _catch_up_search(self, now: int) -> None:
        """End a search that is due by `now`: start the transfer, or end
        with RECORD NOT FOUND at the counted index pulse."""
        if self.drive is None or not self.drive.has_disk:
            return  # no disk turns: the search waits
        if self._search_miss:
            if self._advance_index_wait(now) >= 0:
                self.status_reg |= RECORD_NOT_FOUND
                self._end_command()
            return
        due, sector = self._search_due()
        if due < 0 or due > now:
            return
        high = self.command_reg & 0xF0
        if high == 0xC0:
            self._begin_read_address(sector)
        elif high in (0x80, 0x90):
            self._begin_read()
        else:
            self._begin_write()

    def _force_interrupt(self, value: int) -> None:
        # The index-pulse condition (bit 2) raises INTRQ at the next index
        # pulse, once (openMSX WD2793::startType4Cmd); with no index input
        # it raises nothing. The not-ready/ready transitions (bits 0-1) are
        # not implemented by openMSX either.
        self._mode = Mode.IDLE
        self._drq = False
        self.status_reg &= ~BUSY
        if (value & 0x0F) == 0:
            self._immediate_irq = False
        if value & IMMEDIATE_IRQ:
            self._immediate_irq = True
        if (value & INDEX_IRQ) and self.index_input:
            self._index_irq_armed = True
            self._index_irq_from = self._clock.cycle

    def abort(self) -> None:
        """Abort any in-progress command, leaving the controller idle.

        Used on a disk swap so no read/write buffer keeps referencing the
        previous medium. It first runs the Type I events already due (which
        can move the head and TRACK), then stops a running Type I command
        where it is, with no INTRQ of its own. Unlike reset() this keeps the
        TRACK/SECTOR registers.
        """
        self._stop_running_command()
        self._mode = Mode.IDLE
        self._drq = False
        self._buffer = bytearray()
        self._index = 0
        self._crc_error_pending = False
        self.status_reg &= ~(BUSY | S_DRQ)

    def _stop_running_command(self) -> None:
        """Run the due Type I events, then stop any running command where it
        is. Stopping a busy command starts the idle time for the head unload."""
        self.catch_up()
        if self._phase != Type1Phase.NONE or (self.status_reg & BUSY):
            self._start_idle(self._clock.cycle)
        self._phase = Type1Phase.NONE

    def _end_command(self) -> None:
        self._mode = Mode.IDLE
        self._drq = False
        self.status_reg &= ~(BUSY | S_DRQ)
        self._intrq = True
        self._start_idle(self._clock.cycle)

    # ------------------------------------------------------------ save-state

    def snapshot(self) -> WD2793State:
        """Capture register/phase/buffer state; it changes nothing. Run
        catch_up() first, so the Type I events already due are in the
        capture. `drive` is not included -- see WD2793State."""
        cycles_left = 0
        if self._phase in (Type1Phase.STEP, Type1Phase.SETTLE, Type1Phase.VERIFY):
            cycles_left = max(0, self._event_cycle - self._clock.cycle)
        return {
            "command_reg": self.command_reg,
            "track_reg": self.track_reg,
            "sector_reg": self.sector_reg,
            "data_reg": self.data_reg,
            "status_reg": self.status_reg,
            "intrq": self._intrq,
            "drq": self._drq,
            "mode": self._mode.value,
            "buffer": bytearray(self._buffer),
            "index": self._index,
            "step_dir": self._step_dir,
            "immediate_irq": self._immediate_irq,
            "type1_phase": self._phase.value,
            "type1_cycles_left": cycles_left,
            "hld": self._hld,
            "hld_idle_cycles": min(SAFE_INT_MAX, self._idle_cycles(self._clock.cycle)),
            "crc_error_pending": self._crc_error_pending,
            "index_wait_left": self._index_left,
            "index_irq_armed": self._index_irq_armed,
            "search_miss": self._search_miss,
            "search_angle": self._search_angle,
            "search_delay": max(0, self._search_from - self._clock.cycle),
        }

    def parse_state(self, obj: object, label: str) -> WD2793State:
        """Validate a snapshot() object without mutating the controller.

        Raises:
            SchemaError: A missing/unknown key or a value of the wrong type
                or range.
        """
        fields = check_object(obj, label, _STATE_KEYS)
        return {
            "command_reg": check_int(fields["command_reg"], f"{label}.command_reg", 0, 0xFF),
            "track_reg": check_int(fields["track_reg"], f"{label}.track_reg", 0, 0xFF),
            "sector_reg": check_int(fields["sector_reg"], f"{label}.sector_reg", 0, 0xFF),
            "data_reg": check_int(fields["data_reg"], f"{label}.data_reg", 0, 0xFF),
            "status_reg": check_int(fields["status_reg"], f"{label}.status_reg", 0, 0xFF),
            "intrq": check_bool(fields["intrq"], f"{label}.intrq"),
            "drq": check_bool(fields["drq"], f"{label}.drq"),
            "mode": check_int(fields["mode"], f"{label}.mode", 0, len(Mode) - 1),
            "buffer": check_bytes(fields["buffer"], f"{label}.buffer", max_length=SECTOR_SIZE),
            "index": check_int(fields["index"], f"{label}.index", 0, TRACK_BYTES),
            "step_dir": check_choice(fields["step_dir"], f"{label}.step_dir", (-1, 1)),
            "immediate_irq": check_bool(fields["immediate_irq"], f"{label}.immediate_irq"),
            "type1_phase": check_int(
                fields["type1_phase"], f"{label}.type1_phase", 0, len(Type1Phase) - 1
            ),
            "type1_cycles_left": check_int(
                fields["type1_cycles_left"], f"{label}.type1_cycles_left", 0, SAFE_INT_MAX
            ),
            "hld": check_bool(fields["hld"], f"{label}.hld"),
            "hld_idle_cycles": check_int(
                fields["hld_idle_cycles"], f"{label}.hld_idle_cycles", 0, SAFE_INT_MAX
            ),
            "crc_error_pending": check_bool(
                fields["crc_error_pending"], f"{label}.crc_error_pending"
            ),
            "index_wait_left": check_int(
                fields["index_wait_left"], f"{label}.index_wait_left", 1, HEAD_UNLOAD_PULSES
            ),
            "index_irq_armed": check_bool(fields["index_irq_armed"], f"{label}.index_irq_armed"),
            "search_miss": check_bool(fields["search_miss"], f"{label}.search_miss"),
            "search_angle": check_int(
                fields["search_angle"], f"{label}.search_angle", _ANY_ID, INDEX_PERIOD_CYCLES - 1
            ),
            "search_delay": check_int(
                fields["search_delay"], f"{label}.search_delay", 0, ID_TO_DATA_CYCLES
            ),
        }

    def apply_state(self, state: WD2793State) -> None:
        """Assign a state returned by parse_state()."""
        self.command_reg = state["command_reg"]
        self.track_reg = state["track_reg"]
        self.sector_reg = state["sector_reg"]
        self.data_reg = state["data_reg"]
        self.status_reg = state["status_reg"]
        self._intrq = state["intrq"]
        self._drq = state["drq"]
        self._mode = Mode(state["mode"])
        self._buffer = bytearray(state["buffer"])
        self._index = state["index"]
        self._step_dir = state["step_dir"]
        self._immediate_irq = state["immediate_irq"]
        self._phase = Type1Phase(state["type1_phase"])
        self._event_cycle = self._clock.cycle + state["type1_cycles_left"]
        self._hld = state["hld"]
        self._hld_base_cycle = self._clock.cycle
        self._hld_base_age = state["hld_idle_cycles"]
        self._crc_error_pending = state["crc_error_pending"]
        self._index_left = state["index_wait_left"]
        self._index_from = self._clock.cycle
        self._index_irq_armed = state["index_irq_armed"]
        self._index_irq_from = self._clock.cycle
        self._search_miss = state["search_miss"]
        self._search_angle = state["search_angle"]
        self._search_from = self._clock.cycle + state["search_delay"]
