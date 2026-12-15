"""FDC connection-style layer: memory-mapped register decode + DISK ROM.

`FloppyDisk` owns a controller and a list of drives and exposes `read_mem` /
`write_mem` over its 32 KB window, 0x4000-0xBFFF (openMSX maps the interface
at base 0x4000, size 0x8000): the registers repeat at the top of both pages,
and the DISK ROM is visible in page 1 only. Concrete
subclasses implement a machine's "connection style" — how the CPU-visible
addresses map onto controller registers. `SonyPhilipsInterface` is the style used
by the Sony HB-F1XD (openMSX connection style "Sony", implemented by PhilipsFDC).

The drive list is present from the start (indexed by drive number) so a second
drive / runtime disk swap is an additive change, not a refactor.
"""
from __future__ import annotations

import abc
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, ClassVar, Generic, Protocol, TypedDict, TypeVar

from msx.clock import CPU_CLOCK_HZ, CoreClock
from msx.fdc.disk_drive import DiskDrive, DiskDriveState
from msx.fdc.disk_image import DskDiskImage
from msx.fdc.tc8566af import TC8566AF, TC8566AFState
from msx.fdc.wd2793 import INDEX_NEVER, INDEX_PERIOD_CYCLES, WD2793, WD2793State
from msx.snapshot_schema import (
    SchemaError,
    SnapshotMismatchError,
    check_bool,
    check_int,
    check_list,
    check_object,
    check_str,
)

# A controller's own parsed save-state (WD2793State / TC8566AFState).
S = TypeVar("S", bound=Mapping[str, object])
# A connection style's own parsed save-state (SonyPhilipsConnectionState / ...).
C = TypeVar("C", bound=Mapping[str, object])


class FdcController(Protocol[S]):
    """The members `FloppyDiskState`/`FloppyDisk` call on their controller,
    formalised as an explicit contract -- mirrors `Mapper(Protocol)`'s own
    rationale (msx/mapper.py): `WD2793`/`TC8566AF` satisfy this structurally,
    with no explicit inheritance. Generic in the controller's own state
    `TypedDict`, so `apply_state` takes exactly what `parse_state` returned."""

    drive: DiskDrive | None
    def abort(self) -> None: ...
    def catch_up(self) -> None: ...
    def attach_clock(self, clock: CoreClock) -> None: ...
    def snapshot(self) -> Mapping[str, object]: ...
    def parse_state(self, obj: object, label: str) -> S: ...
    def apply_state(self, state: S) -> None: ...


class FdcKind(str, Enum):
    """Closed save-state identity discriminant for a FloppyDisk connection
    style, mirroring MapperKind's own rationale (msx/mapper.py): one member
    per (controller, connection_style) pair in msx/machine_config.py's
    FDC_PAIRS -- a class rename must not change
    save-state compatibility."""

    WD2793_SONY = "wd2793_sony"
    TC8566AF = "tc8566af"


class FloppyDiskStateSnapshot(TypedDict):
    """Save-state schema for FloppyDiskState.snapshot()/parse_state()."""

    controller: Mapping[str, object]  # the controller's own WD2793State / TC8566AFState
    drives: list[DiskDriveState]


class FloppyDiskSnapshot(FloppyDiskStateSnapshot):
    """Save-state schema for FloppyDisk's full state (FloppyDisk.parse_state())."""

    kind: str  # an FdcKind value
    connection_style: Mapping[str, object]  # the connection style's own state


class SonyPhilipsConnectionState(TypedDict):
    """SonyPhilipsInterface's connection-style state."""

    side_reg: int
    drive_reg: int
    # CPU cycles left until bit 7 falls (0: no delay running).
    motor_off_cycles_left: int
    stop_flag: bool
    # The delay will set stop_flag at its flag time (start + 1.96 s).
    stop_flag_pending: bool
    # CPU cycles left until the drive is up to speed (0: up to speed, or the
    # drive is stopped).
    spin_ready_cycles_left: int
    # The disk angle in CPU cycles past the index (0 to one turn - 1): at
    # the save, or where a stopped drive stopped.
    index_angle_cycles: int


class TC8566AFConnectionState(TypedDict):
    """TC8566AFInterface's connection-style state: no registers of its own."""


@dataclass(frozen=True)
class FloppyDiskStateParsed(Generic[S]):
    """FloppyDiskState.parse_state()'s result: the controller's and every
    drive's parsed state (drives in FloppyDiskState.drives order)."""

    controller: S
    drives: list[DiskDriveState]


@dataclass(frozen=True)
class FloppyDiskParsedBase(FloppyDiskStateParsed[S], Generic[S, C]):
    """FloppyDisk.parse_state()'s result: FloppyDiskStateParsed plus the
    connection style's parsed state. The FdcKind is not kept -- parse_state()
    already checked it equals the running FDC's own."""

    connection_style: C


# PORT-NOTE: key sets read from the TypedDicts, inherited keys included (see
#   msx/vdp/v9938.py's _STATE_KEYS PORT-NOTE: serde `deny_unknown_fields` in
#   Rust, a constexpr key array in C++).
_FLOPPY_DISK_STATE_KEYS: frozenset[str] = frozenset(FloppyDiskStateSnapshot.__annotations__)
_FLOPPY_DISK_KEYS: frozenset[str] = frozenset(FloppyDiskSnapshot.__annotations__)
_SONY_PHILIPS_CONNECTION_KEYS: frozenset[str] = frozenset(
    SonyPhilipsConnectionState.__annotations__
)
_TC8566AF_CONNECTION_KEYS: frozenset[str] = frozenset(TC8566AFConnectionState.__annotations__)

# Sony/Philips register window offsets (addr & 0x3FFF), shared by
# SonyPhilipsInterface.read_mem/write_mem/reset and by _read_reg/_write_reg so
# the two decode tables can't drift apart from each other or from the class
# docstring below.
REG_STATUS_CMD: int = 0x3FF8      # STATUS (read) / COMMAND (write)
REG_TRACK: int = 0x3FF9
REG_SECTOR: int = 0x3FFA
REG_DATA: int = 0x3FFB
REG_SIDE: int = 0x3FFC
REG_DRIVE: int = 0x3FFD           # drive select (bits 1:0) / motor (bit 7)
REG_UNCONNECTED: int = 0x3FFE     # not wired to anything; reads open bus
REG_CONTROL_STATUS: int = 0x3FFF  # active-low INTRQ (bit 6) / DRQ (bit 7)

# Sony/Philips side and drive register read values (real SONY HB-F1XD):
# 0x3FFD keeps bits 1-0 of the written byte, bits 5-3 read 1 and bit 6
# reads 0; bits 7 and 2 follow the motor-off delay and the stop flag (see
# _drive_read_value). 0x3FFC keeps bit 0, bits 7-6 read 1 and bits 5-1
# read as 0x3FFD.
SONY_DRIVE_KEPT_BITS: int = 0x03
SONY_DRIVE_ONE_BITS: int = 0x38
SONY_SIDE_ONE_BITS: int = 0xC0
SONY_MOTOR_BIT: int = 0x80
SONY_STOP_BIT: int = 0x04
SONY_DRIVE_NONE: int = 0x03     # bits 1-0 = 11: no drive selected
# The motor-off delay has two stages (real HB-F1XD): bit 2 falls (the stop
# flag is set) 1.96 s after a write clears bit 7, if that write selected a
# drive (DSKCHG5: 17 and 18 reads about 0.115 s apart; FDCSTOP S1/S2), and
# bit 7 falls 2.08 s after that (FDCSTOP2 K0: 2.081 s in three runs).
SONY_STOP_FLAG_DELAY_CYCLES: int = CPU_CLOCK_HZ * 1960 // 1000
SONY_MOTOR_BIT_HOLD_CYCLES: int = CPU_CLOCK_HZ * 2080 // 1000
SONY_MOTOR_OFF_DELAY_CYCLES: int = SONY_STOP_FLAG_DELAY_CYCLES + SONY_MOTOR_BIT_HOLD_CYCLES
# The drive's READY output (real HB-F1XD, FDCSPIN.BAS 2026-12-14): a
# motor-on write to a stopped drive gives READY 479 ms later. After a
# motor-off write the drive keeps turning, and READY, while the motor-off
# delay runs (SONY_MOTOR_OFF_DELAY_CYCLES, 4.04 s): FDCSPIN read READY for
# 2034 ms from a point about 1986 ms after the write (the BASIC time
# between its cases 1 and 2, from an emulator run with the same 22 entries).
SONY_SPIN_UP_CYCLES: int = CPU_CLOCK_HZ * 479 // 1000


class FloppyDiskState(Generic[S]):
    """Owned device state every connection style composes: controller, drives,
    DISK ROM, plus the operations that only touch that state.

    Has-a half of the has-a/is-a split documented on `FloppyDisk` below --
    composed into each concrete connection style rather than inherited, so a
    Rust/C++ port's per-style struct can hold this as a plain field and
    implement a separate dispatch trait/interface (read_mem/write_mem/reset)
    on the side, which a single class combining both can't model directly.
    """

    def __init__(
        self,
        controller: FdcController[S],
        drives: list[DiskDrive],
        disk_rom: bytes | None = None,
    ) -> None:
        if not drives:
            raise ValueError("FloppyDisk requires at least one drive")
        self.controller = controller
        self.drives = drives
        self.disk_rom = disk_rom
        # The DISK ROM byte for each CPU address, read at a non-register
        # address of the window: visible in 0x4000-0x7FFF only, 0xFF
        # elsewhere and past a short ROM's end (openMSX MSXFDC's ROM
        # visibility). Built once, so a read is one index.
        view = bytearray(b"\xff" * 0x10000)
        if disk_rom is not None:
            size = min(len(disk_rom), 0x4000)
            view[0x4000:0x4000 + size] = disk_rom[:size]
        self.rom_view = bytes(view)
        # The active drive is tracked solely via self.controller.drive.
        self.controller.drive = self.drives[0]

    def mount(self, image: DskDiskImage | None, drive: int = 0) -> None:
        """Mount (or unmount with None) an image into a drive."""
        self.drives[drive].mount(image)

    def swap(self, drive: int, image: DskDiskImage | None) -> DskDiskImage | None:
        """Replace a drive's image at runtime (hot swap / eject).

        Aborts any in-progress controller command (when the swapped drive is
        the controller's), so no buffer keeps referencing the previous disk,
        then mounts the new image (or None to eject) and sets the drive's
        disk_changed, which no register reads. Returns the outgoing image when
        it holds unpersisted writes, for the host to write back; None
        otherwise.
        """
        target = self.drives[drive]
        outgoing = target.image
        # Only abort a transfer on the drive actually connected to the
        # controller -- swapping a *different* drive's disk on a multi-drive
        # machine must not disturb an in-progress transfer on the selected one.
        # Abort before the mount, so work that was due sees the old disk.
        if self.controller.drive is target:
            self.controller.abort()
        target.mount(image)  # also sets disk_changed
        if outgoing is not None and outgoing.dirty:
            return outgoing
        return None

    def snapshot(self) -> FloppyDiskStateSnapshot:
        """Capture the controller's and every drive's own state (in
        self.drives order). The connection-style-specific piece and the
        FdcKind discriminant are FloppyDisk's own concern, layered around
        this."""
        # Read-only: the caller runs catch_up() first (FloppyDisk.catch_up).
        controller = self.controller.snapshot()
        drives: list[DiskDriveState] = []
        for drive in self.drives:
            drives.append(drive.snapshot())
        return {"controller": controller, "drives": drives}

    def parse_state(self, obj: object, label: str) -> FloppyDiskStateParsed[S]:
        """Validate a snapshot() object -- the controller and every drive --
        without mutating anything.

        Raises:
            SchemaError: A malformed field (the message names its path).
            SnapshotMismatchError: A drive-count or mounted-disk identity mismatch.
        """
        controller, drives = self.parse_fields(
            check_object(obj, label, _FLOPPY_DISK_STATE_KEYS), label
        )
        return FloppyDiskStateParsed(controller=controller, drives=drives)

    def parse_fields(
        self, fields: dict[str, object], label: str
    ) -> tuple[S, list[DiskDriveState]]:
        """parse_state() on an object whose key set the caller already
        checked (FloppyDisk's own state adds keys around these two)."""
        drives_value = fields["drives"]
        # A list of the wrong length is a well-formed state for another machine
        # (a mismatch); anything that is not a list is a schema error.
        if isinstance(drives_value, list) and len(drives_value) != len(self.drives):
            raise SnapshotMismatchError(
                f"FDC drive count mismatch in {label}.drives: running has "
                f"{len(self.drives)} drive(s), saved state has {len(drives_value)}"
            )
        drive_objs = check_list(drives_value, f"{label}.drives", len(self.drives))
        controller = self.controller.parse_state(fields["controller"], f"{label}.controller")
        drives: list[DiskDriveState] = []
        for i, drive in enumerate(self.drives):
            drives.append(drive.parse_state(drive_objs[i], f"{label}.drives[{i}]"))
        return controller, drives

    def apply_state(self, state: FloppyDiskStateParsed[S]) -> None:
        """Assign a state returned by parse_state()."""
        self.controller.apply_state(state.controller)
        for i, drive in enumerate(self.drives):
            drive.apply_state(state.drives[i])


class FloppyDiskBase(abc.ABC, Generic[S, C]):
    """Base connection-style device: composes FloppyDiskState, declares the
    read_mem/write_mem/reset register-dispatch surface for subclasses to fill in.

    PORT-NOTE: is-a half of the has-a/is-a split -- read_mem/write_mem/reset
      and the three connection-style save-state hooks are abstract methods
      for subclasses to fill in (so a subclass missing one fails at
      construction, not on first call), while the has-a state (controller,
      drives, disk_rom) lives on the composed `self.state: FloppyDiskState`
      instead of directly on this class, exposed here only via read-only properties/thin delegating
      methods for external API compatibility (`.controller`, `.drives`,
      `.disk_rom`, `.mount()`, `.swap()`).
    This is the one place in msx/ using abc.ABC/abstractmethod rather than
      the Protocol + NotImplementedError convention every other interface
      here follows (Mapper, FdcController, VdpDevice): those are satisfied
      structurally by classes selected at runtime from config, with nothing
      to construct against ahead of time, whereas this base's two concrete
      subclasses (SonyPhilipsInterface, TC8566AFInterface) are its only
      intended subclasses, so failing at construction is a real benefit
      worth the deviation.
    Rust equivalent: FloppyDiskState -> an owned-state struct; this class's
      read_mem/write_mem/reset -> a `FloppyInterface` trait each concrete
      connection-style struct implements, holding a `FloppyDiskState` field.
    C++ equivalent: same split -- FloppyDiskState as an owned-state
      struct/class, a small abstract base (or concept) purely for
      read_mem/write_mem/reset.
    RESOLVED: this split was validated against two structurally different
      connection styles (SonyPhilipsInterface's externally-swapped WD2793
      `.drive` vs TC8566AFInterface's TC8566AF, which owns all drives
      directly) -- read_mem(addr) -> int / write_mem(addr, value) -> None /
      reset() -> None hold unchanged across both, confirmed against openMSX's
      own TC8566AF-based connection style (TurboRFDC) too.
      `self.state.controller`'s static type is `FdcController[S]` (not
      WD2793-specific), so neither connection style needs `typing.cast`:
      each keeps its own concretely typed reference to the controller it
      was constructed with (`_wd`, `_tc`).
    """

    # Save-state identity discriminant -- each concrete connection style
    # (SonyPhilipsInterface, TC8566AFInterface) assigns its own FdcKind.
    # Never assigned here: FloppyDisk is never instantiated directly, only
    # its two concrete subclasses (mirrors Mapper(Protocol)'s own required
    # `kind` member, msx/mapper.py).
    kind: ClassVar[FdcKind]

    def __init__(
        self,
        controller: FdcController[S],
        drives: list[DiskDrive],
        disk_rom: bytes | None = None,
    ) -> None:
        self.state = FloppyDiskState(controller, drives, disk_rom)

    @property
    def controller(self) -> FdcController[S]:
        return self.state.controller

    @property
    def drives(self) -> list[DiskDrive]:
        return self.state.drives

    @property
    def disk_rom(self) -> bytes | None:
        return self.state.disk_rom

    def mount(self, image: DskDiskImage | None, drive: int = 0) -> None:
        """Mount (or unmount with None) an image into a drive."""
        self.state.mount(image, drive)

    def swap(self, drive: int, image: DskDiskImage | None) -> DskDiskImage | None:
        """Replace a drive's image at runtime (hot swap / eject). See
        FloppyDiskState.swap for the full behaviour."""
        return self.state.swap(drive, image)

    def catch_up(self) -> None:
        """Run the controller's events already due, which can move a
        drive's head. A save runs it before snapshot(), so the capture
        holds them and snapshot() itself changes nothing."""
        self.state.controller.catch_up()

    def attach_clock(self, clock: CoreClock) -> None:
        """Give the controller the machine's clock record (msx/clock.py)."""
        self.state.controller.attach_clock(clock)

    @abc.abstractmethod
    def _snapshot_connection_style(self) -> C:
        """Connection-style-specific extra state beyond the controller/
        drives FloppyDiskState already captures."""
        raise NotImplementedError

    @abc.abstractmethod
    def _parse_connection_style(self, obj: object, label: str) -> C:
        """Validate a _snapshot_connection_style() object without mutating
        anything."""
        raise NotImplementedError

    @abc.abstractmethod
    def _apply_connection_style(self, state: C) -> None:
        """Assign a state returned by _parse_connection_style()."""
        raise NotImplementedError

    def snapshot(self) -> dict[str, object]:
        """Capture this FDC's full save-state: identity (FdcKind),
        connection-style-specific state, and the composed controller/drives
        state (FloppyDiskState.snapshot())."""
        state: FloppyDiskSnapshot = {
            **self.state.snapshot(),
            "kind": self.kind.value,
            "connection_style": self._snapshot_connection_style(),
        }
        # Returned as a plain dict: msx/state.py stores it as the snapshot's
        # dict[str, object] `fdc` object.
        return dict(state)

    def parse_state(self, obj: object, label: str) -> FloppyDiskParsedBase[S, C]:
        """Validate a snapshot() object -- kind, connection style, the drive
        count, the controller and every drive (with its mounted-disk
        identity) -- without mutating anything.

        Raises:
            SchemaError: A malformed field (the message names its path).
            SnapshotMismatchError: If the snapshot's FdcKind doesn't match this FDC's
                own kind (e.g. a WD2793/Sony state loaded into a TC8566AF
                machine, or vice versa), or on a drive-count or mounted-disk
                identity mismatch.
        """
        fields = check_object(obj, label, _FLOPPY_DISK_KEYS)
        kind_value = check_str(fields["kind"], f"{label}.kind")
        try:
            saved_kind = FdcKind(kind_value)
        except ValueError:
            raise SchemaError(
                f"{label}.kind must be an FdcKind value, got {kind_value!r}"
            ) from None
        if saved_kind != self.kind:
            raise SnapshotMismatchError(
                f"FDC kind mismatch: running {self.kind.value!r}, "
                f"saved {saved_kind.value!r}"
            )
        connection_style = self._parse_connection_style(
            fields["connection_style"], f"{label}.connection_style"
        )
        controller, drives = self.state.parse_fields(fields, label)
        return FloppyDiskParsedBase(
            controller=controller, drives=drives, connection_style=connection_style
        )

    def apply_state(self, state: FloppyDiskParsedBase[S, C]) -> None:
        """Assign a state returned by parse_state(): connection style first
        (it reselects the controller's drive), then controller and drives."""
        self._apply_connection_style(state.connection_style)
        self.state.apply_state(state)

    @abc.abstractmethod
    def read_mem(self, addr: int) -> int:
        raise NotImplementedError

    @abc.abstractmethod
    def write_mem(self, addr: int, value: int) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def reset(self) -> None:
        raise NotImplementedError


# The FDC as the rest of the machine holds it (Machine.fdc, MemoryBus.fdc):
# which connection style is wired is chosen at run time from the machine YAML,
# so its state types are unknown statically. FloppyDisk.parse_state() returns a
# FloppyDiskParsed, and apply_state() is only ever handed the result of the same
# instance's parse_state(), which keeps the Any sound.
# PORT-NOTE: Rust/C++ -- an enum over the concrete connection styles (and a
#   matching enum of their parsed states), or a trait object whose parsed state
#   is an associated type behind the same enum.
FloppyDisk = FloppyDiskBase[Any, Any]
FloppyDiskParsed = FloppyDiskParsedBase[Any, Any]


class SonyPhilipsInterface(FloppyDiskBase[WD2793State, SonyPhilipsConnectionState]):
    """Sony/Philips connection style (openMSX PhilipsFDC; the 0x3FF8-0x3FFF
    memory-mapped WD2793 window also matches the Philips row of
    references/docs/"Floppy Disk Access Low-Level I_O (TC8566AF Edition) #MSX -
    Qiita.md").

    Registers are decoded from ``addr & 0x3FFF`` and appear at 0x?FF8-0x?FFF;
    in the DISK-ROM page that is 0x7FF8-0x7FFF, mirrored at 0xBFF8-0xBFFF.
    The DISK ROM is visible at 0x4000-0x7FFF everywhere else in page 1.
    """

    kind: ClassVar[FdcKind] = FdcKind.WD2793_SONY

    def __init__(
        self,
        controller: WD2793,
        drives: list[DiskDrive],
        disk_rom: bytes | None = None,
        instant: bool = False,
    ):
        super().__init__(controller, drives, disk_rom)
        # instant (MachineConfig fdc_motor_timing "instant", for benchmarks):
        # no spin model, the WD2793 READY input stays high.
        self._instant = instant
        # The concrete controller, kept so register accesses need no
        # narrowing from the base class's FdcController type.
        self._wd = controller
        self._clock = CoreClock()
        self.side_reg = 0
        self.drive_reg = 0
        # Motor-off delay: bit 7 reads 1 until _motor_off_until; the flag
        # time is SONY_MOTOR_BIT_HOLD_CYCLES before it.
        self._motor_stopping = False
        self._motor_off_until = 0
        # The delay sets _stop_flag at the flag time.
        self._stop_flag_pending = False
        # Bit 2 reads 0 while set.
        self._stop_flag = False
        # Spin model: the drive turns while the written motor bit is 1 or
        # the motor-off delay runs (the same delay that holds bit 7 of the
        # read-back); it is up to speed while it turns, from _spin_ready_at
        # on.
        self._spin_ready_at = 0
        # Rotation (index pulses): the disk is _index_angle cycles past the
        # index at cycle _index_base and turns until _index_end (INDEX_NEVER
        # while the motor bit is 1). A stopped drive keeps its angle. The
        # WD2793 gets the same window; instant timing gives it none.
        self._index_base = 0
        self._index_angle = 0
        self._index_end = 0
        controller.index_input = not instant

    def attach_clock(self, clock: CoreClock) -> None:
        super().attach_clock(clock)
        self._clock = clock

    def _snapshot_connection_style(self) -> SonyPhilipsConnectionState:
        # Pure: a flag time that has passed shows as the flag, and a delay
        # that has ended as 0 cycles left (the order of _catch_up_motor).
        left = 0
        flag = self._stop_flag
        pending = self._stop_flag_pending
        if self._stop_flag_due():
            flag = True
            pending = False
        if self._motor_stopping and not self._motor_delay_ended():
            # Subtract only after the compare: with an unsigned cycle count
            # (a port) the difference must not go below 0.
            left = self._motor_off_until - self._clock.cycle
        return {
            "side_reg": self.side_reg,
            "drive_reg": self.drive_reg,
            "motor_off_cycles_left": left,
            "stop_flag": flag,
            "stop_flag_pending": pending,
            "spin_ready_cycles_left": self._spin_ready_left(),
            "index_angle_cycles": self._index_angle_at_stop_or_now(),
        }

    def _parse_connection_style(self, obj: object, label: str) -> SonyPhilipsConnectionState:
        fields = check_object(obj, label, _SONY_PHILIPS_CONNECTION_KEYS)
        return {
            "side_reg": check_int(fields["side_reg"], f"{label}.side_reg", 0, 0xFF),
            "drive_reg": check_int(fields["drive_reg"], f"{label}.drive_reg", 0, 0xFF),
            "motor_off_cycles_left": check_int(
                fields["motor_off_cycles_left"],
                f"{label}.motor_off_cycles_left",
                0,
                SONY_MOTOR_OFF_DELAY_CYCLES,
            ),
            "stop_flag": check_bool(fields["stop_flag"], f"{label}.stop_flag"),
            "stop_flag_pending": check_bool(
                fields["stop_flag_pending"], f"{label}.stop_flag_pending"
            ),
            "spin_ready_cycles_left": check_int(
                fields["spin_ready_cycles_left"],
                f"{label}.spin_ready_cycles_left",
                0,
                SONY_SPIN_UP_CYCLES,
            ),
            "index_angle_cycles": check_int(
                fields["index_angle_cycles"],
                f"{label}.index_angle_cycles",
                0,
                INDEX_PERIOD_CYCLES - 1,
            ),
        }

    def _apply_connection_style(self, state: SonyPhilipsConnectionState) -> None:
        self.side_reg = state["side_reg"]
        self.drive_reg = state["drive_reg"]
        left = state["motor_off_cycles_left"]
        self._motor_stopping = left > 0
        self._motor_off_until = self._clock.cycle + left
        # A pending flag needs a running delay to give its time.
        self._stop_flag_pending = state["stop_flag_pending"] and left > 0
        self._stop_flag = state["stop_flag"]
        self._spin_ready_at = self._clock.cycle + state["spin_ready_cycles_left"]
        self._index_base = self._clock.cycle
        self._index_angle = state["index_angle_cycles"]
        if self.drive_reg & SONY_MOTOR_BIT:
            self._index_end = INDEX_NEVER
        elif self._motor_stopping:
            self._index_end = self._motor_off_until
        else:
            self._index_end = self._clock.cycle  # stopped
        self._select_drive(self.drive_reg)
        self._set_index_window()

    @property
    def controller(self) -> WD2793:
        return self._wd

    def reset(self) -> None:
        """Power-on/Z80-reset: WD2793 core, side select, and drive/motor
        select -- mirrors openMSX's PhilipsFDC::reset() (WD2793BasedFDC::reset()
        plus writing 0 to both 0x3FFC and 0x3FFD). Reuses write_mem() so side 0
        reaches every drive and drive A is reselected regardless of drive count.
        """
        self._wd.reset()
        self.write_mem(REG_SIDE, 0x00)
        self.write_mem(REG_DRIVE, 0x00)
        self._motor_stopping = False  # also stops the drive (spin model)
        self._stop_flag_pending = False
        self._stop_flag = False
        self._stop_index()

    def read_mem(self, addr: int) -> int:
        reg = addr & 0x3FFF
        if REG_STATUS_CMD <= reg <= REG_CONTROL_STATUS:
            return self._read_reg(reg)
        return self.state.rom_view[addr]

    def write_mem(self, addr: int, value: int) -> None:
        reg = addr & 0x3FFF
        if REG_STATUS_CMD <= reg <= REG_CONTROL_STATUS:
            self._write_reg(reg, value & 0xFF)
        # DISK ROM (non-register addresses in the window) is read-only.

    def _read_reg(self, reg: int) -> int:
        if not self._instant:
            self._wd.motor_ready = self._spin_up_to_speed()
        if reg == REG_STATUS_CMD:
            return self._wd.get_status()
        if reg == REG_TRACK:
            return self._wd.get_track()
        if reg == REG_SECTOR:
            return self._wd.get_sector()
        if reg == REG_DATA:
            return self._wd.get_data()
        if reg == REG_SIDE:
            self._catch_up_motor()
            return SONY_SIDE_ONE_BITS | (self._drive_read_value() & 0x3E) | (self.side_reg & 0x01)
        if reg == REG_DRIVE:
            # A swap does not show here (real HB-F1XD; openMSX reports a
            # consumed disk-change flag in bit 2 instead). The disk ROM's
            # DSKCHG re-reads the FAT when bit 2 is 0.
            self._catch_up_motor()
            return self._drive_read_value()
        if reg == REG_UNCONNECTED:
            return 0xFF  # not connected
        # REG_CONTROL_STATUS: active low (bit 6 = !INTRQ, bit 7 = !DRQ).
        value = 0xFF
        if self._wd.get_irq():
            value &= ~0x40
        if self._wd.get_drq():
            value &= ~0x80
        return value

    def _motor_delay_ended(self) -> bool:
        """The motor-off delay was running and bit 7's time has come."""
        return self._motor_stopping and self._clock.cycle >= self._motor_off_until

    def _stop_flag_due(self) -> bool:
        """The delay has a pending flag and the flag time has come."""
        # Add on the clock side, not subtract from the deadline: with an
        # unsigned cycle count (a port) the difference must not go below 0.
        return (
            self._stop_flag_pending
            and self._clock.cycle + SONY_MOTOR_BIT_HOLD_CYCLES >= self._motor_off_until
        )

    def _catch_up_motor(self) -> None:
        # In time order: at the flag time the pending flag is set (bit 2
        # falls), and at the end of the delay bit 7 falls.
        if self._stop_flag_due():
            self._stop_flag_pending = False
            self._stop_flag = True
        if self._motor_delay_ended():
            self._motor_stopping = False

    def _drive_read_value(self) -> int:
        # 0x3FFD as read, after _catch_up_motor (a rule fitted to a real
        # HB-F1XD, DSKCHG4/DSKCHG5, FDCSTOP): bit 7 = written bit 7 or the delay
        # running, bit 2 = 1 with no drive selected (bits 1-0 = 11), else
        # NOT written bit 2 AND NOT the stop flag.
        res = (self.drive_reg & SONY_DRIVE_KEPT_BITS) | SONY_DRIVE_ONE_BITS
        if (self.drive_reg & SONY_MOTOR_BIT) or self._motor_stopping:
            res |= SONY_MOTOR_BIT
        no_drive = (self.drive_reg & SONY_DRIVE_NONE) == SONY_DRIVE_NONE
        if no_drive or not ((self.drive_reg & SONY_STOP_BIT) or self._stop_flag):
            res |= SONY_STOP_BIT
        return res

    def _write_drive_latch(self, value: int) -> None:
        # The read-back state a 0x3FFD write leaves: the write clears the
        # stop flag unless no drive was selected before it (real HB-F1XD:
        # FDCLATCH W03 then W80 reads BC, DSKCHG5 3F left by DOS then W00
        # reads 38); a write that clears bit 7 after it was set starts the
        # motor-off delay, with the flag pending if that write selects a
        # drive (FDCSTOP S1: W80 W03 sets no flag); a further motor-off
        # write keeps both (the disk ROM writes 0x3C, 0x3D, 0x3F in turn), and a write that
        # sets bit 7 ends both.
        self._catch_up_motor()
        from_none = (self.drive_reg & SONY_DRIVE_NONE) == SONY_DRIVE_NONE
        if value & SONY_MOTOR_BIT:
            self._motor_stopping = False
            self._stop_flag_pending = False
        elif self.drive_reg & SONY_MOTOR_BIT:
            self._motor_stopping = True
            self._motor_off_until = self._clock.cycle + SONY_MOTOR_OFF_DELAY_CYCLES
            self._stop_flag_pending = (value & SONY_DRIVE_NONE) != SONY_DRIVE_NONE
        if not from_none:
            self._stop_flag = False

    def _spin_turning(self) -> bool:
        if self.drive_reg & SONY_MOTOR_BIT:
            return True
        return self._motor_stopping and self._clock.cycle < self._motor_off_until

    def _spin_up_to_speed(self) -> bool:
        return self._spin_turning() and self._clock.cycle >= self._spin_ready_at

    def _spin_ready_left(self) -> int:
        # Compare before the subtraction: an unsigned cycle count (a port)
        # must not go below 0.
        if not self._spin_turning() or self._clock.cycle >= self._spin_ready_at:
            return 0
        return self._spin_ready_at - self._clock.cycle

    def _write_spin(self, value: int) -> None:
        # Called before _write_drive_latch, which ends the motor-off delay
        # on a motor-on write: a motor-on write to a stopped drive starts
        # the spin-up (up to speed after SONY_SPIN_UP_CYCLES); one to a
        # turning drive keeps its state. The stop needs nothing here: the
        # motor-off delay of _write_drive_latch is the hold.
        if (value & SONY_MOTOR_BIT) and not self._spin_turning():
            self._spin_ready_at = self._clock.cycle + SONY_SPIN_UP_CYCLES

    def _index_angle_at_stop_or_now(self) -> int:
        """The disk angle now, or where the drive stopped."""
        cycle = self._clock.cycle
        if cycle > self._index_end:
            cycle = self._index_end
        if cycle < self._index_base:
            # A stopped drive rebased after its stop: no more turning.
            cycle = self._index_base
        return (self._index_angle + cycle - self._index_base) % INDEX_PERIOD_CYCLES

    def _rebase_index(self) -> None:
        """Move the window base to now, keeping the angle (held if stopped)."""
        self._index_angle = self._index_angle_at_stop_or_now()
        self._index_base = self._clock.cycle

    def _write_index(self, value: int) -> None:
        # Called before _write_drive_latch, like _write_spin: a motor-on
        # write keeps a turning drive's angle, or restarts a stopped one at
        # the angle where it stopped; a motor-off write with the motor bit
        # set stops the drive when the motor-off delay ends.
        turning = self._spin_turning()
        self._rebase_index()
        if value & SONY_MOTOR_BIT:
            self._index_end = INDEX_NEVER
        elif turning and (self.drive_reg & SONY_MOTOR_BIT):
            self._index_end = self._clock.cycle + SONY_MOTOR_OFF_DELAY_CYCLES

    def _stop_index(self) -> None:
        """Stop the rotation now (reset), keeping the angle."""
        if self._instant:
            return
        self._wd.catch_up()
        self._rebase_index()
        self._index_end = self._clock.cycle
        self._set_index_window()

    def _set_index_window(self) -> None:
        if not self._instant:
            self._wd.set_index_window(self._index_base, self._index_angle, self._index_end)

    def _write_reg(self, reg: int, value: int) -> None:
        if not self._instant:
            self._wd.motor_ready = self._spin_up_to_speed()
        if reg == REG_STATUS_CMD:
            self._wd.set_command(value)
        elif reg == REG_TRACK:
            self._wd.set_track(value)
        elif reg == REG_SECTOR:
            self._wd.set_sector(value)
        elif reg == REG_DATA:
            self._wd.set_data(value)
        elif reg == REG_SIDE:
            # bit 0 = side select
            self._wd.catch_up()  # due steps use the old selection
            self.side_reg = value
            for drive in self.drives:
                drive.side = value & 1
        elif reg == REG_DRIVE:
            # bits 1:0 -> drive (00/10 = A, 01 = B, 11 = none); bit 7 -> motor.
            self._wd.catch_up()  # due steps go to the old drive
            if not self._instant:
                self._write_spin(value)  # reads the delay before the latch ends it
                self._write_index(value)
            self._write_drive_latch(value)
            self.drive_reg = value
            self._select_drive(value)
            self._set_index_window()
        # REG_UNCONNECTED / REG_CONTROL_STATUS: no writable control bits.

    def _select_drive(self, value: int) -> None:
        # bits 1:0 -> drive (00/10 = A, 01 = B, 11 = none). Shared by the
        # register write path and _apply_connection_style, so a restored
        # snapshot reattaches whichever drive drive_reg encodes (or none),
        # instead of leaving FloppyDiskState.__init__'s construction-time
        # drives[0] default in place.
        sel = value & 0x03
        if sel in (0, 2):
            idx: int | None = 0
        elif sel == 1:
            idx = 1
        else:
            idx = None
        if idx is not None and idx < len(self.drives):
            self._wd.drive = self.drives[idx]
        else:
            self._wd.drive = None


# TC8566AF connection style register window offsets (addr & 0x3FFF), used by
# the non-turboR TC8566AF-based machines (e.g. Panasonic FS-A1F) -- the
# "R7FF8" register set from openMSX's TurboRFDC.cc (the 0x7FF8-based
# register window also matches references/docs/"Floppy Disk Access Low-Level
# I_O (TC8566AF Edition) #MSX - Qiita.md").
TC_REG_WINDOW: int = 0x3FF0    # 0x3FF0-0x3FF7 read 0xFF, never DISK ROM
TC_REG_CONTROL0: int = 0x3FF8  # write-only
TC_REG_CONTROL1: int = 0x3FF9  # write-only
TC_REG_STATUS: int = 0x3FFA    # read-only Main Status Register
TC_REG_DATA: int = 0x3FFB      # read/write Data Register
# 0x3FFC-0x3FFF: not wired to controller state; reads return fixed values
# observed on real non-turboR TC8566AF-based MSX hardware.
_TC_RESERVED: dict[int, int] = {0x3FFC: 0xFC, 0x3FFD: 0xFC, 0x3FFE: 0xFF, 0x3FFF: 0x3F}


class TC8566AFInterface(FloppyDiskBase[TC8566AFState, TC8566AFConnectionState]):
    """TC8566AF connection style (Panasonic FS-A1F).

    Registers are decoded from ``addr & 0x3FFF`` and appear at 0x?FF8-0x?FFF,
    0x?FF0-0x?FF7 read 0xFF; in the DISK-ROM page that is 0x7FF0-0x7FFF,
    mirrored at 0xBFF0-0xBFFF. The DISK ROM is visible at 0x4000-0x7FFF
    everywhere else in page 1, same as SonyPhilipsInterface.
    Unlike SonyPhilipsInterface's WD2793, the TC8566AF controller owns all
    drives directly (Control Register 0 addresses one of them) rather than
    being handed a single externally-swapped "current drive" reference.
    """

    kind: ClassVar[FdcKind] = FdcKind.TC8566AF

    def __init__(
        self,
        controller: TC8566AF,
        drives: list[DiskDrive],
        disk_rom: bytes | None = None,
    ) -> None:
        super().__init__(controller, drives, disk_rom)
        # The concrete controller, kept so register accesses need no
        # narrowing from the base class's FdcController type.
        self._tc = controller

    def _snapshot_connection_style(self) -> TC8566AFConnectionState:
        return {}

    def _parse_connection_style(self, obj: object, label: str) -> TC8566AFConnectionState:
        check_object(obj, label, _TC8566AF_CONNECTION_KEYS)
        return {}

    def _apply_connection_style(self, state: TC8566AFConnectionState) -> None:
        pass  # no connection-style registers

    def reset(self) -> None:
        self._tc.reset()

    def read_mem(self, addr: int) -> int:
        reg = addr & 0x3FFF
        if reg >= TC_REG_WINDOW:
            # The whole 0x3FF0-0x3FFF window (including the two write-only
            # control registers, which have no read behaviour) is never DISK
            # ROM, matching openMSX TurboRFDC::peekMem's default 0xFF for
            # undefined offsets in this region.
            if reg == TC_REG_STATUS:
                return self._tc.read_main_status()
            if reg == TC_REG_DATA:
                return self._tc.read_data()
            if reg in _TC_RESERVED:
                return _TC_RESERVED[reg]
            return 0xFF  # 0x3FF0-0x3FF7, and the write-only control registers
        return self.state.rom_view[addr]

    def write_mem(self, addr: int, value: int) -> None:
        reg = addr & 0x3FFF
        value &= 0xFF
        if reg == TC_REG_CONTROL0:
            self._tc.write_control_reg0(value)
        elif reg == TC_REG_CONTROL1:
            self._tc.write_control_reg1(value)
        elif reg == TC_REG_DATA:
            self._tc.write_data(value)
        # TC_REG_STATUS / reserved offsets / DISK ROM: not writable.
