from __future__ import annotations

from collections.abc import Mapping
from dataclasses import InitVar, dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, ClassVar, Protocol, TypedDict, cast

from msx.boundary import (
    ASCII8_SRAM2_SIZE,
    ASCII8_SRAM8_SIZE,
    ASCII16_SRAM2_SIZE,
    ASCII16_SRAM8_SIZE,
    BANK_NONE,
    BANK_SRAM_PAGE,
    BANK_WINDOW_16K,
    BANK_WINDOWS_8K,
    GAME_MASTER2_SRAM_SIZE,
    HALNOTE_SRAM_SIZE,
    KOEI_SRAM32_SIZE,
    TRACE_EVENT_MAP_BANK,
    TRACE_MAPPER,
    WINDOW_NONE,
    WINDOW_OPEN,
    WINDOW_PAGE,
    WINDOW_SRAM,
    MapperId,
)
from msx.clock import CoreClock
from msx.dac import EventDac
from msx.snapshot_schema import (
    check_bool,
    check_bytes,
    check_choice,
    check_int,
    check_int_list,
    check_list,
    check_object,
)
from msx.sram import SramImage

if TYPE_CHECKING:
    from msx.scc import SCC
    from msx.trace import TraceLog

_PAGE_8K = 8192
_PAGE_16K = 16384
# Flat-mirror span for every banked mapper: 4 windows * 8 KB == 2 windows *
# 16 KB == 32768 bytes (0x4000-0xBFFF). Hoisted so read()'s hot-path bounds
# check does a plain int compare instead of a per-call global-lookup multiply.
_WINDOW_BYTES = 4 * _PAGE_8K

# PORT-NOTE: every mapper's `addr - base` bounds check in this module (e.g.
#   FixedPageMapper.read, GameMaster2Mapper.read, _read_out_of_window on the
#   banked mappers) relies on Python's arbitrary-precision int subtraction to
#   produce a negative value when `addr` falls below `base`, which the
#   subsequent `0 <=` comparison then rejects. `addr` is not pre-clamped to a
#   mapper's own window before `read()` is called (a BIOS/slot scan can probe
#   any address in cartridge space), so `addr < base` is a real, expected
#   case. Also applies to every per-site repeat of this pattern in this file
#   (GameMaster2Mapper.read, and the other banked mappers' equivalent bounds
#   checks) -- one note, not repeated per class.
# Rust equivalent: cast to a signed intermediate (i32) before subtracting, or
#   compare `addr >= base` before computing the offset -- fixed-width
#   unsigned subtraction underflow-wraps instead of going negative.
# C++ equivalent: same -- subtract into a signed intermediate, or compare
#   before subtracting; unsigned underflow wraps in C++ too.
# Kept as-is here because: semantic necessity, not performance -- Python's
#   arbitrary-precision int already gives the signed-subtraction behavior a
#   port must introduce explicitly.

# R-Type (Irem) bank register masks (openMSX RomRType).
_RTYPE_HI_BIT = 0x10   # when set, only the low 3 bits of the mask apply
_RTYPE_MASK_HI = 0x17
_RTYPE_MASK = 0x1F
# Fixed window's ROM block (openMSX RomRType.cc reset(): setRom(1, 0x17)).
# Hardcoded, not derived from ROM size: real R-Type cartridges wire two
# physical ROM chips with asymmetric addressing (see RTypeMapper's own
# docstring), and 0x17 is one of two content-identical "last page" blocks
# (0x0F and 0x17) regardless of which physical dump size is loaded.
_RTYPE_FIXED_BLOCK = 0x17


class MapperKind(str, Enum):
    """Closed, port-friendly identifier for each concrete Mapper implementer.

    Persisted in save-state (see msx/state.py's MachineSnapshot.mapper_kind)
    in place of the mapper's Python class name, so a class rename during a
    future refactor does not silently change save-state compatibility.
    Values are stable identifiers, deliberately decoupled from the class
    names -- do not rename an existing member's value once released.
    """

    FLAT = "flat"
    FIXED_PAGE = "fixed_page"
    ASCII8 = "ascii8"
    ASCII16 = "ascii16"
    ASCII8_SRAM2 = "ascii8_sram2"
    ASCII8_SRAM8 = "ascii8_sram8"
    KOEI_SRAM32 = "koei_sram32"
    GAME_MASTER2 = "game_master2"
    ASCII16_SRAM2 = "ascii16_sram2"
    ASCII16_SRAM8 = "ascii16_sram8"
    R_TYPE = "r_type"
    KONAMI = "konami"
    MAJUTSUSHI = "majutsushi"
    KONAMI_SCC = "konami_scc"
    SCC_I_CART = "scc_i_cart"
    HALNOTE = "halnote"
    # FmPac (msx/fmpac.py) structurally satisfies Mapper (it's assignable to
    # Memory.mapper2, see machine_loader.py), so it needs a kind too --
    # msx/state.py's mapper2_kind identity check covers slot 2 (Memory.
    # mapper2/mapper2_subslots) the same way mapper_kind already covers
    # slot 1 (Memory.mapper1), see machine-state "Slot 2 mapper state save
    # and restore".
    FMPAC = "fmpac"
    # RamMapper (msx/ram_mapper.py) structurally satisfies Mapper so it can be
    # placed in Memory.mapper2_subslots (an expanded slot 2's --extension
    # memory_512k RAM cartridge) and covered by the same generic slot-2
    # save-state mechanism as every other slot-2 device kind above.
    RAM_MAPPER = "ram_mapper"


# The core API's integer for each kind (msx/boundary.py MapperId, the
# slot description's `mapper`): an explicit table, so the id does not come
# from a name lookup. The host keeps the display names (host/debugger/slots.py).
_KIND_ID: dict[MapperKind, MapperId] = {
    MapperKind.FLAT: MapperId.FLAT,
    MapperKind.FIXED_PAGE: MapperId.FIXED_PAGE,
    MapperKind.ASCII8: MapperId.ASCII8,
    MapperKind.ASCII16: MapperId.ASCII16,
    MapperKind.ASCII8_SRAM2: MapperId.ASCII8_SRAM2,
    MapperKind.ASCII8_SRAM8: MapperId.ASCII8_SRAM8,
    MapperKind.KOEI_SRAM32: MapperId.KOEI_SRAM32,
    MapperKind.GAME_MASTER2: MapperId.GAME_MASTER2,
    MapperKind.ASCII16_SRAM2: MapperId.ASCII16_SRAM2,
    MapperKind.ASCII16_SRAM8: MapperId.ASCII16_SRAM8,
    MapperKind.R_TYPE: MapperId.R_TYPE,
    MapperKind.KONAMI: MapperId.KONAMI,
    MapperKind.MAJUTSUSHI: MapperId.MAJUTSUSHI,
    MapperKind.KONAMI_SCC: MapperId.KONAMI_SCC,
    MapperKind.SCC_I_CART: MapperId.SCC_I_CART,
    MapperKind.HALNOTE: MapperId.HALNOTE,
    MapperKind.FMPAC: MapperId.FMPAC,
    MapperKind.RAM_MAPPER: MapperId.RAM_MAPPER,
}


def mapper_id(kind: MapperKind) -> MapperId:
    """The core API's MapperId of a MapperKind."""
    return _KIND_ID[kind]


class Mapper(Protocol):
    # PORT-NOTE: one class per MapperKind (18) implements this Protocol,
    #   and the loader picks one per slot at build time. A port uses one
    #   tagged union keyed by MapperKind (Rust `enum Mapper`, Zig
    #   `union(enum)`) and a switch in read/write, not a vtable.
    kind: ClassVar[MapperKind]
    def read(self, addr: int) -> int: ...
    def write(self, addr: int, value: int) -> None: ...
    # Mapping (read-only, covariant), not dict (invariant): a snapshot is
    # only ever read to serialise, never mutated in place, and a covariant
    # return type lets an implementer narrow to its own TypedDict schema
    # (e.g. FmPacState in msx/fmpac.py) without breaking Protocol
    # conformance -- dict[str, object] blocks that narrowing even in return
    # position, since dict's mutating methods make it invariant.
    def snapshot(self) -> Mapping[str, object]: ...
    # parse_state validates a save-state object against this mapper's schema
    # without touching the mapper; apply_state assigns a state this same
    # instance's parse_state returned and performs no checks; restore() is
    # apply_state(parse_state(...)).
    # PORT-NOTE: mappers are selected at runtime, so the parsed state crosses
    # this Protocol as Mapping[str, object] and each implementation casts it
    # once, in apply_state, to its own TypedDict. A Rust port uses
    # `enum MapperState { Ascii8(Ascii8State), ... }` keyed by MapperKind, with
    # `parse_state -> Result<MapperState, SchemaError>` and
    # `apply_state(MapperState)`.
    def parse_state(self, obj: object, label: str) -> Mapping[str, object]: ...
    def apply_state(self, state: Mapping[str, object]) -> None: ...
    def debug_bank(self, page: int) -> BankView: ...
    def reset(self) -> None: ...
    # The battery-backed SRAM the host persists, or None for a mapper without
    # one -- declared on the Protocol so a generic caller (e.g. the media
    # list) asks directly instead of probing with hasattr.
    def sram_medium(self) -> SramImage | None: ...


# One window of a page: a WINDOW_* kind and its value (a page index or an
# SRAM offset).
Window = tuple[int, int]


@dataclass(frozen=True)
class BankView:
    """What a page's bank maps, as the slot description reports it: the
    bank fields of msx/boundary.py SlotInfo, integers only (debug-monitor
    "sl -- cartridge ROM mapper bank column")."""

    bank: int = BANK_NONE
    window_kinds: tuple[int, int] = (WINDOW_NONE, WINDOW_NONE)
    window_values: tuple[int, int] = (0, 0)
    sub_bank_count: int = 0
    sub_banks: tuple[int, int] = (0, 0)
    sub_offsets: tuple[int, int] = (0, 0)


# A page with no bank (flat ROM, no window over the page).
NO_BANK = BankView()


def _rom_window(page: int, page_size: int, rom: bytes) -> Window:
    """A window that maps ROM page `page`, or open bus when the page lies
    past the end of the ROM (it reads 0xFF)."""
    if page * page_size >= len(rom):
        return (WINDOW_OPEN, 0)
    return (WINDOW_PAGE, page)


def _sram_window(offset: int) -> Window:
    """A window that maps the SRAM from `offset`."""
    return (WINDOW_SRAM, offset)


def _bank_view(windows: list[Window], page: int) -> BankView:
    """The windows of the mapper that cover a CPU page (1=0x4000,
    2=0x8000), resolved as the mapper's reads resolve them. Two entries
    are two 16 KB windows (page 1 -> window 0, page 2 -> window 1); four
    are 8 KB windows (page 1 -> windows 0 and 1, page 2 -> windows 2 and
    3). NO_BANK for a page outside the windows."""
    if len(windows) == 2:
        win = page - 1
        if win not in (0, 1):
            return NO_BANK
        kind, value = windows[win]
        return BankView(BANK_WINDOW_16K, (kind, WINDOW_NONE), (value, 0))
    if len(windows) == 4:
        if page == 1:
            first, second = windows[0], windows[1]
        elif page == 2:
            first, second = windows[2], windows[3]
        else:
            return NO_BANK
        return BankView(BANK_WINDOWS_8K, (first[0], second[0]), (first[1], second[1]))
    return NO_BANK


@dataclass
class BankTracingMapper:
    """Shared bank-change tracing state for the bank-switching mappers.

    Consolidated into one base so every mapper carries the same trace field
    instead of redeclaring it, and so _trace_bank can reach it with static
    typing rather than getattr. The loader sets it after construction
    (init=False).
    """

    # The machine's trace buffer (msx/trace.py), set at build time for the
    # slot 1 and slot 2 mappers; bank changes are recorded while
    # TRACE_MAPPER is on.
    _trace: "TraceLog | None" = field(default=None, init=False, repr=False)

    def debug_bank(self, page: int) -> BankView:
        """Default for a BankTracingMapper subclass with no bank to report;
        every current subclass overrides it."""
        return NO_BANK

    def reset(self) -> None:
        """No-op fallback for a BankTracingMapper subclass with genuinely no
        reset-affected state. Every current direct subclass carries
        bank-register (or other power-on) state and overrides this with a
        real restore -- see e.g. KonamiMapper.reset(), GameMaster2Mapper.
        reset(), RTypeMapper.reset(), SCCICart.reset(), HalnoteMapper.
        reset(), and _WindowedRomMapperMixin.reset() (shared by
        Ascii8Mapper/Ascii16Mapper and their SRAM variants) -- so this
        default is currently unreachable, kept only for a future subclass
        that genuinely has none. tests/test_mapper_kind.py's
        test_every_banktracingmapper_subclass_overrides_reset enforces
        that no subclass silently falls back to it."""
        pass

    def sram_medium(self) -> SramImage | None:
        """None: overridden by the SRAM-carrying subclasses."""
        return None

    def parse_state(self, obj: object, label: str) -> Mapping[str, object]:
        """Overridden by every concrete subclass with its own state schema."""
        raise NotImplementedError

    def apply_state(self, state: Mapping[str, object]) -> None:
        """Overridden by every concrete subclass with its own state schema."""
        raise NotImplementedError


_GM2_SRAM_HALVES: tuple[int, ...] = (0, 0x1000)

# PORT-NOTE: each mapper's `_*_KEYS` set (defined beside its `*State` TypedDict)
#   is read from that TypedDict, inherited keys included, so it cannot drift
#   from the schema -- see msx/vdp/v9938.py's _STATE_KEYS PORT-NOTE.
# Rust equivalent: serde `#[serde(deny_unknown_fields)]` on the struct.
# C++ equivalent: a hand-written constexpr array of key names per struct.


def _parse_banks(obj: dict[str, object], label: str, count: int) -> list[int]:
    """The `banks` list of a mapper state: `count` raw register bytes."""
    return check_int_list(obj["banks"], f"{label}.banks", count, 0, 0xFF)


def _trace_bank(mapper: BankTracingMapper, window: int, old: int, new: int, addr: int) -> None:
    """Record a bank change in the trace buffer while TRACE_MAPPER is on.
    No-op when the bank is kept."""
    if old == new:
        return
    trace = mapper._trace
    if trace is not None and trace.kinds & TRACE_MAPPER:
        trace.record(TRACE_EVENT_MAP_BANK, window, old, new, addr)


class NoStateMapperState(TypedDict):
    """Save-state schema for _NoStateMapperMixin -- always empty."""


_NO_STATE_KEYS: frozenset[str] = frozenset(NoStateMapperState.__annotations__)


class _NoStateMapperMixin:
    """Shared no-op write/snapshot/restore for mappers with no persisted state
    (no bank registers, no SRAM)."""

    def write(self, addr: int, value: int) -> None:
        pass

    def snapshot(self) -> NoStateMapperState:
        return {}

    def parse_state(self, obj: object, label: str) -> NoStateMapperState:
        check_object(obj, label, _NO_STATE_KEYS)
        return {}

    def apply_state(self, state: Mapping[str, object]) -> None:
        pass

    def debug_bank(self, page: int) -> BankView:
        return NO_BANK

    def reset(self) -> None:
        pass

    def sram_medium(self) -> SramImage | None:
        return None


@dataclass
class FlatMapper(_NoStateMapperMixin):
    """Flat (non-bank-switching) cartridge mapper. Reproduces the original behaviour."""

    kind: ClassVar[MapperKind] = MapperKind.FLAT
    cartridge: bytes | None

    def read(self, addr: int) -> int:
        if not self.cartridge:
            return 0xFF
        # Mirror the ROM across the full cartridge region (e.g., 8 KB ROM repeats in 32 KB space).
        offset = (addr - 0x4000) % len(self.cartridge)
        return self.cartridge[offset]


@dataclass
class FixedPageMapper(_NoStateMapperMixin):
    """Non-bank-switched cartridge mapper: ROM appears only at a fixed base address;
    every other page in the cartridge region reads as 0xFF (open bus). Reproduces
    openMSX RomPlain(mirrored=False) for the 0x4000 / 0x8000 ROM database mapper
    types, RomPageNN for "Page2" given page2_rom_image(rom), and RomPlain NORMAL
    for "Normal" given guess_plain_rom_base(rom) as the base.
    """

    kind: ClassVar[MapperKind] = MapperKind.FIXED_PAGE
    rom: bytes
    base: int
    # Cached at construction so the hot read() path does a plain int compare
    # instead of a per-call len() lookup (same rationale as _WINDOW_BYTES above).
    _rom_len: int = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._rom_len = len(self.rom)

    def read(self, addr: int) -> int:
        offset = addr - self.base
        if 0 <= offset < self._rom_len:
            return self.rom[offset]
        return 0xFF


def _resolve_block(value: int, count: int) -> int:
    """The ROM block that a block number selects, as openMSX
    RomBlocks::setRom resolves it with the default block mask (count - 1):
    the block itself when the ROM has it, else value & (count - 1). The
    mask keeps only low bits when count is a power of two. For another
    count it differs from value % count (24 blocks: 25 selects block 17,
    not block 1). With count >= 1 the result is always below count."""
    if value < count:
        return value
    return value & (count - 1)


def page2_rom_image(rom: bytes) -> bytes:
    """The 16 KB that a "Page2" ROM shows at 0x8000-0xBFFF: 8 KB blocks 0 and
    1, each resolved as openMSX RomBlocks::setRom does (_resolve_block). An
    8 KB ROM therefore repeats at 0xA000, and a ROM longer than 16 KB shows
    only its first 16 KB (openMSX RomPageNN maps page 2 only)."""
    block_count = max(1, (len(rom) + _PAGE_8K - 1) // _PAGE_8K)
    padded = rom + b"\xff" * (block_count * _PAGE_8K - len(rom))
    image = bytearray()
    for block in (0, 1):
        resolved = _resolve_block(block, block_count)
        image += padded[resolved * _PAGE_8K:(resolved + 1) * _PAGE_8K]
    return bytes(image)


def _count_header_pointers(rom: bytes, offset: int, pages: list[int]) -> None:
    """Add one to pages[p] for each non-zero routine pointer of an "AB"
    header at `offset` that points into page p (0-2) relative to the header."""
    if rom[offset] != 0x41 or rom[offset + 1] != 0x42:  # "AB"
        return
    for i in range(4):
        pointer = rom[offset + 2 + 2 * i] | (rom[offset + 3 + 2 * i] << 8)
        if pointer != 0:
            page = (pointer >> 14) - (offset >> 14)
            if 0 <= page <= 2:
                pages[page] += 1


def guess_plain_rom_base(rom: bytes) -> int:
    """Where a "Normal" (plain, unmirrored) ROM starts, guessed as openMSX
    RomPlain::guessLocation does: count the header pointers at ROM offset
    0x0000 and, for a ROM of at least 0x4010 bytes, 0x4000 (each counted by
    the page it points into relative to its header), then prefer 0x4000,
    then 0x0000, then 0x8000. With no count the ROM starts at 0x0000."""
    pages = [0, 0, 0]
    if len(rom) >= 0x0010:
        _count_header_pointers(rom, 0x0000, pages)
    if len(rom) >= 0x4010:
        _count_header_pointers(rom, 0x4000, pages)
    if pages[1] and pages[1] >= pages[0] and pages[1] >= pages[2]:
        return 0x4000
    if pages[0] and pages[0] >= pages[2]:
        return 0x0000
    if pages[2]:
        return 0x8000
    return 0x0000


class _WindowedRomMapperMixin:
    """Shared page-resolution behaviour for a bank-switching ROM mapper with N
    fixed-size windows and a raw `_banks: list[int]` register per window.

    Holds the one copy of
    `_num_pages`/`_select_page`/`_sync_window`/`debug_bank` on
    Ascii8Mapper and Ascii16Mapper -- differing only by `_MAPPER_PAGE_SIZE`
    -- so the openMSX `RomBlocks::setRom` two-tier resolution rationale in
    `_select_page` (see its own comment) is stated once, not restated
    per-class where a future fix could land in one copy and not the other.

    A plain (non-dataclass) mixin: it declares no dataclass fields itself,
    only methods, so it can sit in a concrete mapper's MRO ahead of
    BankTracingMapper without affecting `@dataclass` field synthesis. Each
    concrete subclass still declares its own `rom`/`_banks`/`_flat` dataclass
    fields (the mixin only reads them via `self`) and its own `_MAPPER_PAGE_SIZE`.

    Not used by KonamiMapper (fixed 5-bit mask, not ROM-size-derived) or
    RTypeMapper (two fixed hardware masks) -- both use a different page-select
    shape by design; KonamiSCCMapper's own `_select_page` happens to match this
    same two-tier shape but was left as its own copy rather than folded in
    here, since its window/write semantics differ enough (4 independently
    switchable windows via per-window register zones, not ASCII8/16's shared
    zone) that sharing only the 3-method trio was judged not worth the added
    MRO indirection for a class outside this review's actual scope.

    PORT-NOTE: this mixin, `Ascii8Mapper`/`Ascii16Mapper` (which combine it
      with `BankTracingMapper` via multiple inheritance), and their
      `*Sram2`/`*Sram8`/`KoeiSRAM32Mapper` subclasses (which override
      `_sync_window` and call `super()._sync_window(window)` for the
      non-SRAM-bank case, e.g. `Ascii8Sram2Mapper._sync_window`) rely on
      Python multiple inheritance and `super()`, neither of which Rust or
      C++ has a direct equivalent for. Everything here resolves statically
      (no call site ever needs runtime polymorphic dispatch across these
      types), so nothing is functionally hard to port -- only the
      inheritance *shape* has no 1:1 target. Two options at port time:
      (a) composition -- a plain data struct (`rom`/`banks`/`flat`) plus
      free functions `windowed_num_pages(&self)`, `windowed_select_page`,
      `windowed_sync_window(&mut self, window)`, called explicitly by each
      concrete mapper's own `read`/`write` (no trait, no override; an SRAM
      variant's `_sync_window` becomes "check the SRAM-bank case first,
      else call `windowed_sync_window` directly" in one function body,
      replacing the override-then-`super()` idiom); or (b) a Rust trait
      with default methods (the closer structural analogue to this mixin),
      keeping in mind Rust's trait defaults cannot be called from an
      overriding impl the way `super()` can -- an SRAM variant's override
      would need its own full re-implementation, or the shared logic
      factored into a plain function the default method AND the override
      both call. Every other structural decision in this file (see the
      save-state tagged-union note near `Mapper.snapshot`) already states
      its intended Rust/C++ target; this note gives this one the same
      treatment.
    """

    _MAPPER_PAGE_SIZE: ClassVar[int]

    rom: bytes
    _banks: list[int]
    _flat: bytearray

    def _num_pages(self) -> int:
        return max(1, len(self.rom) // self._MAPPER_PAGE_SIZE)

    def _select_page(self, value: int) -> int:
        # Neither RomAscii8kB nor RomAscii16kB installs a setBlockMask
        # override, so openMSX uses the default mask (_resolve_block),
        # matching KonamiSCCMapper's own _select_page -- not KonamiMapper's
        # fixed 5-bit mask.
        return _resolve_block(value, self._num_pages())

    def _sync_window(self, window: int) -> None:
        page_size = self._MAPPER_PAGE_SIZE
        page = self._select_page(self._banks[window])
        src = self.rom[page * page_size : (page + 1) * page_size]
        dst = window * page_size
        self._flat[dst : dst + len(src)] = src
        if len(src) < page_size:
            # Page runs past the end of a short/truncated ROM: open bus.
            self._flat[dst + len(src) : dst + page_size] = b"\xff" * (page_size - len(src))

    def debug_bank(self, page: int) -> BankView:
        return _bank_view(self._debug_windows(), page)

    def _debug_windows(self) -> list[Window]:
        """Each window as _bank_view takes it: the page _sync_window maps.
        The SRAM variants override it for a window that maps SRAM."""
        windows: list[Window] = []
        for bank in self._banks:
            windows.append(
                _rom_window(self._select_page(bank), self._MAPPER_PAGE_SIZE, self.rom)
            )
        return windows

    def reset(self) -> None:
        """Restore every bank register to its power-on value (0) and resync
        the flat read-path mirror. Shared by Ascii8Mapper/Ascii16Mapper and
        every SRAM-carrying subclass — none of them overrides this method,
        so `self._sync_window` dispatches to each subclass's own override
        (e.g. Ascii8Sram2Mapper's SRAM-aware one) unchanged; SRAM contents
        are never touched here, only bank registers."""
        self._banks[:] = [0] * len(self._banks)
        for window in range(len(self._banks)):
            self._sync_window(window)


class Ascii8MapperState(TypedDict):
    """Save-state schema for Ascii8Mapper.snapshot()/restore()."""

    banks: list[int]


_ASCII8_KEYS: frozenset[str] = frozenset(Ascii8MapperState.__annotations__)


@dataclass
class Ascii8Mapper(_WindowedRomMapperMixin, BankTracingMapper):
    """ASCII8 mapper: four 8 KB windows at 0x4000/0x6000/0x8000/0xA000.

    Control registers written to 0x6000–0x7FFF select which ROM page each
    window shows.  The 2 KB sub-ranges (determined by bits 12:11 of the write
    address) map to windows 0–3 respectively.

    Power-on state: all four windows select bank 0 (matches real ASCII8 hardware
    and openMSX, which reset all segment registers to 0; the MSX Wiki
    "MegaROM Mappers" page in references/docs/ lists initial segment 0 for
    every ASCII8 page). Same rationale as
    Ascii16Mapper: a cartridge INIT may rely on the upper windows mirroring
    bank 0 before it switches banks itself.

    No mirroring outside 0x4000-0xBFFF: unlike the Konami-family mappers,
    real ASCII8 cartridges do not mirror their windows into 0x0000-0x3FFF or
    0xC000-0xFFFF (openMSX RomAscii8kB.cc reset() wires those pages
    permanently to unmapped/open bus; in openMSX/openMSX issue #1213,
    testers of original ASCII-mapper cartridges reported no mirroring in
    pages 0 and 3 -- the mapper chip returns nothing outside its own
    windows, unlike the 32 KB-ROM-specific /CS12 mirror -- and the issue
    was closed as a duplicate of #1149).
    """

    kind: ClassVar[MapperKind] = MapperKind.ASCII8
    _MAPPER_PAGE_SIZE: ClassVar[int] = _PAGE_8K
    rom: bytes
    # Fixed-length (4) for this class's whole lifetime -- see GameMaster2Mapper's
    # _banks PORT-NOTE.
    _banks: list[int] = field(default_factory=lambda: [0, 0, 0, 0], repr=False)
    # Flat mirror of the four banked windows (0x4000-0xBFFF), rebuilt only on
    # bank switch: reads are hot (millions/frame), switches are rare, so
    # resolving the window on every read is wasted work.
    _flat: bytearray = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._flat = bytearray(4 * _PAGE_8K)
        for window in range(4):
            self._sync_window(window)

    def read(self, addr: int) -> int:
        idx = addr - 0x4000
        if 0 <= idx < _WINDOW_BYTES:
            return self._flat[idx]
        # Outside the four windows: open bus, not a mirror (see the
        # class docstring's "No mirroring" note).
        return 0xFF

    def write(self, addr: int, value: int) -> None:
        if 0x6000 <= addr <= 0x7FFF:
            # Bits 12:11 of address select register 0–3
            reg = (addr >> 11) & 0x03
            old = self._banks[reg]
            # Stored raw (unresolved) -- _sync_window applies _select_page
            # when it resolves this into an actual ROM offset, so the same
            # resolution covers Ascii8Sram2Mapper's inherited ROM path too
            # (that subclass's write() stores the raw value directly, for
            # its own SRAM-select bit test -- see that class's docstring).
            self._banks[reg] = value
            if value != old:
                self._sync_window(reg)
            _trace_bank(self, reg, old, value, addr)

    def snapshot(self) -> Ascii8MapperState:
        return {"banks": list(self._banks)}

    def parse_state(self, obj: object, label: str) -> Ascii8MapperState:
        state = check_object(obj, label, _ASCII8_KEYS)
        return {"banks": _parse_banks(state, label, 4)}

    def apply_state(self, state: Mapping[str, object]) -> None:
        st = cast(Ascii8MapperState, state)
        self._banks[:] = st["banks"]
        for window in range(4):
            self._sync_window(window)


class Ascii16MapperState(TypedDict):
    """Save-state schema for Ascii16Mapper.snapshot()/restore()."""

    banks: list[int]


_ASCII16_KEYS: frozenset[str] = frozenset(Ascii16MapperState.__annotations__)


@dataclass
class Ascii16Mapper(_WindowedRomMapperMixin, BankTracingMapper):
    """ASCII16 mapper: two 16 KB windows at 0x4000 and 0x8000.

    Control registers: window 0 at 0x6000–0x67FF, window 1 at 0x7000–0x77FF
    -- the low half of each 4 KB zone only (openMSX RomAscii16kB::writeMem
    accepts 0x6000-0x77FF only with address bit 11 clear;
    confirmed against references/docs/"MegaROM Mappers - MSX Wiki.md" and
    "Megabit ROM Cartridges.md", both of which give the same narrower
    range). The high half of each zone (0x6800–0x6FFF, 0x7800–0x7FFF) does
    not switch any bank.

    Power-on state: both windows select bank 0 (matches real ASCII16 hardware
    and openMSX, which reset all segment registers to 0; the MSX Wiki
    "MegaROM Mappers" page in references/docs/ lists initial segment 0 for
    both ASCII16 pages). Some games rely on the
    0x8000 window mirroring bank 0 at startup — e.g. their cartridge INIT does
    `JP 8031h` into bank-0 code visible through the second window.
    """

    kind: ClassVar[MapperKind] = MapperKind.ASCII16
    _MAPPER_PAGE_SIZE: ClassVar[int] = _PAGE_16K
    rom: bytes
    # Fixed-length (2) for this class's whole lifetime -- see GameMaster2Mapper's
    # _banks PORT-NOTE.
    _banks: list[int] = field(default_factory=lambda: [0, 0], repr=False)
    # Flat mirror of the two banked windows (0x4000-0xBFFF), rebuilt only on
    # bank switch: reads are hot (millions/frame), switches are rare, so
    # resolving the window on every read is wasted work.
    _flat: bytearray = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._flat = bytearray(2 * _PAGE_16K)
        for window in range(2):
            self._sync_window(window)

    def read(self, addr: int) -> int:
        idx = addr - 0x4000
        if 0 <= idx < _WINDOW_BYTES:
            return self._flat[idx]
        return self._read_out_of_window(addr)

    def _read_out_of_window(self, addr: int) -> int:
        # Outside the two 16 KB windows (addr < 0x4000 or addr >= 0xC000):
        # open bus, not a mirror of either bank -- matching Ascii8Mapper's
        # "no mirroring" contract (openMSX's RomAscii16kB::reset sets pages
        # 0 and 3 unmapped, and its SRAM sibling RomAscii16_2::reset calls
        # it, so neither routes those pages through a bank register).
        # Real-hardware verification is
        # limited to this openMSX-source agreement -- no ASCII16-specific
        # cartridge dump or real-machine trace has confirmed it directly.
        return 0xFF

    def write(self, addr: int, value: int) -> None:
        if (0x6000 <= addr < 0x6800) or (0x7000 <= addr < 0x7800):
            window = 0 if addr < 0x7000 else 1
            old = self._banks[window]
            self._banks[window] = value
            if value != old:
                self._sync_window(window)
            _trace_bank(self, window, old, value, addr)

    def snapshot(self) -> Ascii16MapperState:
        return {"banks": list(self._banks)}

    def parse_state(self, obj: object, label: str) -> Ascii16MapperState:
        state = check_object(obj, label, _ASCII16_KEYS)
        return {"banks": _parse_banks(state, label, 2)}

    def apply_state(self, state: Mapping[str, object]) -> None:
        st = cast(Ascii16MapperState, state)
        self._banks[:] = st["banks"]
        for window in range(2):
            self._sync_window(window)


class Ascii8Sram2MapperState(Ascii8MapperState):
    sram: bytearray


_ASCII8_SRAM2_KEYS: frozenset[str] = frozenset(Ascii8Sram2MapperState.__annotations__)


@dataclass
class Ascii8Sram2Mapper(Ascii8Mapper):
    """ASCII8 mapper + 2 KB battery-backed SRAM (generic ASCII8-SRAM).

    Following openMSX RomAscii8_8: a window maps SRAM when its bank register
    value has the SRAM-enable bit set, where the enable bit equals the ROM's
    8 KB page count (rom_size // 8192). Any window can map SRAM, but only
    windows in _SRAM_PAGES (default 0x8000 and 0xA000; the region bit for
    window w is 1 << (w + 2)) take SRAM writes; elsewhere the SRAM is
    read-only. The SRAM-page-select bits are masked with
    round_up(sram_size / 8192) - 1. Writes to 0x6000–0x7FFF always update bank
    registers (raw value, never SRAM).

    The KOEI variant (different enable bit / SRAM windows) is
    KoeiSRAM32Mapper below. The Wizardry variant is out of scope.

    No mirroring outside 0x4000-0xBFFF: same as Ascii8Mapper (see that
    class's own docstring note); ROM or SRAM content outside the four
    windows is open bus, not mirrored, for both reads and writes -- a
    write outside 0x4000-0xBFFF reaches no real chip on real hardware and
    is silently dropped, even while a window is SRAM-mapped.
    """

    kind: ClassVar[MapperKind] = MapperKind.ASCII8_SRAM2
    _SRAM_SIZE: ClassVar[int] = ASCII8_SRAM2_SIZE
    _SRAM_MASK: ClassVar[int] = 0x7FF
    # Region bitmask of windows that may map SRAM: 0x8000 (1<<4) and 0xA000 (1<<5).
    _SRAM_PAGES: ClassVar[int] = 0x30

    # `sram` is the initial image only (a loaded save, or omitted for a
    # zero-filled one); __post_init__ copies it into sram_image, starting
    # blank when it is not exactly `_SRAM_SIZE` bytes.
    sram: InitVar[bytes | bytearray | None] = None
    sram_image: SramImage = field(init=False, repr=False)
    # Per-window flag: True while that window currently maps SRAM. Read()
    # routes SRAM-mapped windows straight to sram_image and ROM-mapped windows
    # to the inherited flat mirror -- no window is ever both at once, so no
    # write-through between the two is needed.
    #
    # PORT-NOTE: length is fixed at 4 for this class and never resized after
    #   construction.
    # Rust equivalent: [bool; 4] (or a bitmask), not a growable Vec<bool>.
    # C++ equivalent: std::array<bool, 4>, not a growable vector.
    # Kept as-is here because: a fixed-length list costs nothing extra over
    #   a hypothetical fixed-array wrapper in Python.
    _window_is_sram: list[bool] = field(
        default_factory=lambda: [False, False, False, False], init=False, repr=False,
    )

    def __post_init__(self, sram: bytes | bytearray | None) -> None:
        self.sram_image = SramImage.of(self._SRAM_SIZE, sram)
        self._flat = bytearray(4 * _PAGE_8K)
        for window in range(4):
            self._sync_window(window)

    def _sram_enable_bit(self) -> int:
        return self._num_pages()

    def _sram_block_mask(self) -> int:
        blocks = max(1, (self._SRAM_SIZE + _PAGE_8K - 1) // _PAGE_8K)
        return blocks - 1

    def _is_sram_bank(self, window: int) -> bool:
        # Any window maps SRAM for reading when its bank has the enable bit
        # (openMSX RomAscii8_8::writeMem calls setBank for every region);
        # only _SRAM_PAGES windows also take writes (_is_sram_writable).
        return bool(self._banks[window] & self._sram_enable_bit())

    def _is_sram_writable(self, window: int) -> bool:
        return bool(self._SRAM_PAGES & (1 << (window + 2))) and self._is_sram_bank(window)

    def _sram_offset(self, window: int, addr: int, base: int) -> int:
        block = self._banks[window] & self._sram_block_mask()
        return (block * _PAGE_8K + (addr - base)) & self._SRAM_MASK

    def _debug_windows(self) -> list[Window]:
        windows = super()._debug_windows()
        for window in range(4):
            if self._window_is_sram[window]:
                windows[window] = _sram_window(self._sram_offset(window, 0, 0))
        return windows

    def _sync_window(self, window: int) -> None:
        if self._is_sram_bank(window):
            # SRAM-mapped: read() routes this window to sram_image directly,
            # so _flat is left untouched (stale but unread) for this window.
            self._window_is_sram[window] = True
            return
        self._window_is_sram[window] = False
        super()._sync_window(window)

    def read(self, addr: int) -> int:
        idx = addr - 0x4000
        if 0 <= idx < _WINDOW_BYTES:
            window = idx >> 13  # idx // _PAGE_8K, as a shift
            if self._window_is_sram[window]:
                base = 0x4000 + window * _PAGE_8K
                return self.sram_image.read(self._sram_offset(window, addr, base))
            return self._flat[idx]
        # Outside the four windows: open bus, not a mirror (see the
        # class docstring's "No mirroring" note).
        return 0xFF

    def write(self, addr: int, value: int) -> None:
        if 0x6000 <= addr <= 0x7FFF:
            reg = (addr >> 11) & 0x03
            old = self._banks[reg]
            # Stored raw (unmasked) -- see GameMaster2Mapper's _banks PORT-NOTE
            # above for the shared explanation of this idiom.
            self._banks[reg] = value
            if value != old:
                self._sync_window(reg)
            _trace_bank(self, reg, old, value, addr)
            return
        if not (0x4000 <= addr < 0xC000):
            # Outside the four windows: open bus, not a mirror -- same fix
            # as the read side (see the class docstring's "No mirroring"
            # note); a write here reaches no real chip on real hardware.
            return
        if addr < 0x6000:
            window, base = 0, 0x4000
        elif addr < 0xA000:
            window, base = 2, 0x8000
        else:
            window, base = 3, 0xA000
        if self._is_sram_writable(window):
            self.sram_image.write(self._sram_offset(window, addr, base), value & 0xFF)

    def sram_medium(self) -> SramImage | None:
        return self.sram_image

    def snapshot(self) -> Ascii8Sram2MapperState:
        return {**super().snapshot(), "sram": bytearray(self.sram_image.data())}

    def parse_state(self, obj: object, label: str) -> Ascii8Sram2MapperState:
        state = check_object(obj, label, _ASCII8_SRAM2_KEYS)
        return {
            "banks": _parse_banks(state, label, 4),
            "sram": check_bytes(state["sram"], f"{label}.sram", self._SRAM_SIZE),
        }

    def apply_state(self, state: Mapping[str, object]) -> None:
        st = cast(Ascii8Sram2MapperState, state)
        super().apply_state(st)
        self.sram_image.restore(st["sram"])


@dataclass
class Ascii8Sram8Mapper(Ascii8Sram2Mapper):
    """ASCII8 mapper + 8 KB battery-backed SRAM."""

    kind: ClassVar[MapperKind] = MapperKind.ASCII8_SRAM8
    _SRAM_SIZE: ClassVar[int] = ASCII8_SRAM8_SIZE
    _SRAM_MASK: ClassVar[int] = 0x1FFF


@dataclass
class KoeiSRAM32Mapper(Ascii8Sram2Mapper):
    """ASCII8 mapper + 32 KB battery-backed SRAM (openMSX RomAscii8_8, KOEI_32).

    Extends the SRAM-selectable window set to include 0x4000 (mask 0x34, vs.
    the standard ASCII8-SRAM 0x30) to match KOEI cartridges.
    """

    kind: ClassVar[MapperKind] = MapperKind.KOEI_SRAM32
    _SRAM_SIZE: ClassVar[int] = KOEI_SRAM32_SIZE
    _SRAM_MASK: ClassVar[int] = 0x7FFF
    _SRAM_PAGES: ClassVar[int] = 0x34


class GameMaster2MapperState(TypedDict):
    banks: list[int]
    sram_half: int
    window_sram_half: list[int]
    sram_enabled: bool
    sram: bytearray


_GM2_KEYS: frozenset[str] = frozenset(GameMaster2MapperState.__annotations__)


@dataclass
class GameMaster2Mapper(BankTracingMapper):
    """Konami Game Master 2 mapper: 128 KB ROM + 8 KB battery-backed SRAM.

    Follows openMSX RomGameMaster2.cc, cross-checked against the Game Master 2
    section of the MSX Wiki "MegaROM Mappers" page in references/docs/ (fixed
    page 0 at 0x4000, segment-number bits 0-3, bit 4 = SRAM select, bit 5 =
    4 KB SRAM half, SRAM writable only at 0xB000-0xBFFF). Four 8 KB windows
    at 0x4000-0x5FFF (window 0, fixed to ROM page 0, not switchable),
    0x6000-0x7FFF (window 1), 0x8000-0x9FFF (window 2), 0xA000-0xBFFF
    (window 3).

    Windows 1-3 switch only on a write to the *low 4 KB* of their region
    (0x6000-0x6FFF, 0x8000-0x8FFF, 0xA000-0xAFFF); a write to the high 4 KB
    does nothing. Each bank-register value is decoded as:

        bits 0-3           ROM page (0-15) when bit 4 clear
        bit 4 (_SRAM_BIT)  1 = SRAM, 0 = ROM
        bit 5 (_SRAM_HALF_BIT)  which 4 KB half of the 8 KB SRAM when bit 4 set

    When a window maps SRAM, both 4 KB halves of the 8 KB window read the same
    4 KB SRAM block (mirror). Each window remembers the SRAM half captured at
    its switch time (openMSX captures the pointer), so two windows may map
    different halves simultaneously. SRAM is writable only through
    0xB000-0xBFFF, and only while window 3's last write enabled SRAM
    (`_sram_enabled`); the write uses the most recently selected half
    (`_sram_half`).
    """

    kind: ClassVar[MapperKind] = MapperKind.GAME_MASTER2
    # Bank-register bit fields and the 4 KB SRAM-half geometry, named to match
    # the decode table in the class docstring.
    _SRAM_BIT: ClassVar[int] = 0x10        # bit 4: 1 = SRAM, 0 = ROM
    _SRAM_HALF_BIT: ClassVar[int] = 0x20   # bit 5: which 4 KB SRAM half
    _ROM_PAGE_MASK: ClassVar[int] = 0x0F   # bits 0-3: ROM page selector
    _HALF_SIZE: ClassVar[int] = 0x1000     # 4 KB SRAM half
    _HALF_MASK: ClassVar[int] = 0x0FFF     # offset within a 4 KB half

    rom: bytes
    # `sram` is the initial image only (a loaded save, or omitted for a
    # zero-filled one); __post_init__ copies it into sram_image, starting
    # blank when it is not exactly `_SRAM_SIZE` bytes.
    sram: InitVar[bytes | bytearray | None] = None
    sram_image: SramImage = field(init=False, repr=False)
    _SRAM_SIZE: ClassVar[int] = GAME_MASTER2_SRAM_SIZE

    # PORT-NOTE: `_banks`, `_window_is_sram` and `_window_sram_half` are all
    #   fixed length 4 (indexed by window 0-3) and never resized. `_banks`
    #   stores raw register bytes (unmasked) -- harmless under Python's
    #   arbitrary-precision int, since downstream `& _SRAM_BIT` etc. checks
    #   stay correct without masking. Also applies to the other banked
    #   mappers' equivalent `_banks[reg] = value` sites in this file (their
    #   own comments point back here rather than repeating this note).
    # Rust equivalent: `[u8; 4]` / `[bool; 4]` / `[u16; 4]` (or a bitmask for
    #   the flags) rather than a growable Vec; `_banks` is `init=True`, so a
    #   port's constructor must seed it with `[0, 1, 2, 3]`; mask
    #   `value & 0xFF` at the store since `[u8; 4]` can't hold an unmasked
    #   value the way Python's int can.
    # C++ equivalent: `std::array<uint8_t,4>` / `std::array<bool,4>` /
    #   `std::array<uint16_t,4>`; same masking requirement at the store.
    # Kept as-is here because: fixed-length lists here cost nothing extra
    #   over a hypothetical fixed-array wrapper in Python, and the unmasked
    #   raw-byte storage is harmless under Python's int semantics -- both are
    #   semantic-necessity notes for the port, not performance work needed now.
    _banks: list[int] = field(default_factory=lambda: [0, 1, 2, 3], repr=False)
    _flat: bytearray = field(init=False, repr=False)
    # Per-window flag: True while that window currently maps SRAM.
    _window_is_sram: list[bool] = field(
        default_factory=lambda: [False, False, False, False], init=False, repr=False,
    )
    # Per-window SRAM half base (0x0000 or 0x1000) captured at the window's
    # switch; used by read() so windows switched to different halves stay
    # independent.
    _window_sram_half: list[int] = field(
        default_factory=lambda: [0, 0, 0, 0], init=False, repr=False,
    )
    # Most recently selected SRAM half base (any window); used by the 0xB000 write.
    _sram_half: int = field(default=0, init=False, repr=False)
    # SRAM writability latch, updated only on window-3 (0xA000) writes.
    _sram_enabled: bool = field(default=False, init=False, repr=False)
    _num_pages: int = field(init=False, repr=False)

    def __post_init__(self, sram: bytes | bytearray | None) -> None:
        self.sram_image = SramImage.of(self._SRAM_SIZE, sram)
        self._num_pages = max(1, len(self.rom) // _PAGE_8K)
        self._flat = bytearray(4 * _PAGE_8K)
        for window in range(4):
            self._sync_window(window)

    def _sync_window(self, window: int) -> None:
        """Refresh derived state for a window from its raw register value."""
        value = self._banks[window]
        # `window != 0` is defensive: window 0 has no switch address and its
        # register stays 0, so its SRAM bit is never set in practice -- the
        # guard just makes window 0 immune to a corrupt restore payload.
        if window != 0 and (value & self._SRAM_BIT):
            # SRAM-mapped: read() routes this window to sram_image directly, so
            # _flat is left untouched (stale but unread) for this window.
            self._window_is_sram[window] = True
            return
        self._window_is_sram[window] = False
        page = (value & self._ROM_PAGE_MASK) % self._num_pages
        src = self.rom[page * _PAGE_8K:(page + 1) * _PAGE_8K]
        dst = window * _PAGE_8K
        self._flat[dst:dst + len(src)] = src
        if len(src) < _PAGE_8K:
            # Page runs past the end of a short/truncated ROM: open bus.
            self._flat[dst + len(src):dst + _PAGE_8K] = b"\xff" * (_PAGE_8K - len(src))

    def read(self, addr: int) -> int:
        # `idx` relies on the signed-subtraction idiom noted at the top of this
        # module (a Rust/C++ port must guard `addr >= 0x4000` before subtracting).
        idx = addr - 0x4000
        if 0 <= idx < _WINDOW_BYTES:
            window = idx >> 13  # idx // _PAGE_8K
            if self._window_is_sram[window]:
                offset = self._window_sram_half[window] | (addr & self._HALF_MASK)
                return self.sram_image.read(offset)
            return self._flat[idx]
        return 0xFF  # outside 0x4000-0xBFFF: open bus

    def write(self, addr: int, value: int) -> None:
        if 0x6000 <= addr < 0xB000:
            if addr & 0x1000:
                # High 4 KB of a region: not a bank-switch address.
                return
            if addr < 0x8000:
                window = 1
            elif addr < 0xA000:
                window = 2
            else:
                window = 3
            if window == 3:
                # Only window 3 (0xA000) toggles the SRAM writability latch.
                self._sram_enabled = (value & self._SRAM_BIT) != 0
            old = self._banks[window]
            self._banks[window] = value
            if value & self._SRAM_BIT:
                self._sram_half = self._HALF_SIZE if (value & self._SRAM_HALF_BIT) else 0x0000
                self._window_sram_half[window] = self._sram_half
            # _sync_window derives _window_is_sram / _flat from the raw register
            # value just stored, for both the ROM and SRAM cases.
            self._sync_window(window)
            _trace_bank(self, window, old, value, addr)
        elif 0xB000 <= addr < 0xC000:
            if self._sram_enabled:
                offset = self._sram_half | (addr & self._HALF_MASK)
                self.sram_image.write(offset, value & 0xFF)

    # PORT-NOTE: snapshot/restore round-trips a heterogeneous `dict[str,
    #   object]` (list[int], int, bool, bytes) with runtime casts, like every
    #   other mapper's snapshot()/restore() in this module (see the `Mapper`
    #   Protocol above) and msx/state.py/msx/machine_loader.py's consumption
    #   of it. No runtime validation on restore -- a malformed dict fails via
    #   a bare KeyError/TypeError deep inside restore(), not a clean error.
    # Rust equivalent: a tagged-union `MapperState` enum with an explicit
    #   `kind` discriminant, matched exhaustively at load (e.g.
    #   `enum MapperState { Ascii8 {...}, GameMaster2 {...}, ... }`), instead
    #   of an untyped string-keyed map with runtime coercion.
    # C++ equivalent: a `std::variant<Ascii8State, GameMaster2State, ...>`
    #   with an explicit tag, matched via std::visit at load.
    # Kept as-is here because: port target/shape not decided yet, and this
    #   redesign spans ~13 mapper classes plus msx/state.py and
    #   msx/machine_loader.py -- large-scope item, tracked for a separate
    #   OpenSpec proposal rather than a mechanical refactor here.
    def sram_medium(self) -> SramImage | None:
        return self.sram_image

    def snapshot(self) -> GameMaster2MapperState:
        return {
            "banks": list(self._banks),
            "sram_half": self._sram_half,
            "window_sram_half": list(self._window_sram_half),
            "sram_enabled": self._sram_enabled,
            "sram": bytearray(self.sram_image.data()),
        }

    def parse_state(self, obj: object, label: str) -> GameMaster2MapperState:
        state = check_object(obj, label, _GM2_KEYS)
        window_sram_half = check_list(
            state["window_sram_half"], f"{label}.window_sram_half", 4
        )
        halves: list[int] = []
        for i in range(4):
            halves.append(
                check_choice(
                    window_sram_half[i], f"{label}.window_sram_half[{i}]", _GM2_SRAM_HALVES
                )
            )
        return {
            "banks": _parse_banks(state, label, 4),
            "sram_half": check_choice(state["sram_half"], f"{label}.sram_half", _GM2_SRAM_HALVES),
            "window_sram_half": halves,
            "sram_enabled": check_bool(state["sram_enabled"], f"{label}.sram_enabled"),
            "sram": check_bytes(state["sram"], f"{label}.sram", self._SRAM_SIZE),
        }

    def apply_state(self, state: Mapping[str, object]) -> None:
        st = cast(GameMaster2MapperState, state)
        self._banks[:] = st["banks"]
        self._sram_half = st["sram_half"]
        self._window_sram_half[:] = st["window_sram_half"]
        self._sram_enabled = st["sram_enabled"]
        self.sram_image.restore(st["sram"])
        for window in range(4):
            self._sync_window(window)

    def debug_bank(self, page: int) -> BankView:
        windows: list[Window] = []
        for window in range(4):
            if self._window_is_sram[window]:
                windows.append(_sram_window(self._window_sram_half[window]))
            else:
                page_no = (self._banks[window] & self._ROM_PAGE_MASK) % self._num_pages
                windows.append(_rom_window(page_no, _PAGE_8K, self.rom))
        return _bank_view(windows, page)

    def reset(self) -> None:
        """Restore all four bank registers to their power-on pages
        (0, 1, 2, 3), the SRAM-enable/half tracking to construction
        defaults, and resync the flat read-path mirror + per-window SRAM
        flags. sram_image's bytes are never touched."""
        self._banks[:] = [0, 1, 2, 3]
        self._window_sram_half[:] = [0, 0, 0, 0]
        self._sram_half = 0
        self._sram_enabled = False
        for window in range(4):
            self._sync_window(window)


class Ascii16Sram2MapperState(Ascii16MapperState):
    sram: bytearray


_ASCII16_SRAM2_KEYS: frozenset[str] = frozenset(Ascii16Sram2MapperState.__annotations__)


@dataclass
class Ascii16Sram2Mapper(Ascii16Mapper):
    """ASCII16 mapper + 2 KB battery-backed SRAM (openMSX RomAscii16_2).

    Either window can be SRAM-mapped: a window's SRAM is selected when its
    own bank register value equals exactly 0x10 (strict equality; any other
    value selects a ROM page). Writes to the register zone (see
    Ascii16Mapper's own docstring for the exact 0x6000–0x67FF/0x7000–0x77FF
    ranges) always update bank registers (raw value).

    SRAM is writable only through window 1's body (0x8000–0xBFFF); window 0
    (0x4000–0x7FFF) has no write path to SRAM (or to ROM -- it is never a
    bank-select target either) at all, so a window-0 SRAM selection is
    effectively read-only (openMSX RomAscii16_2.cc's own header comment:
    "SRAM in page 1 => read-only, SRAM in page 2 => read-write").
    """

    kind: ClassVar[MapperKind] = MapperKind.ASCII16_SRAM2
    _SRAM_SIZE: ClassVar[int] = ASCII16_SRAM2_SIZE
    _SRAM_MASK: ClassVar[int] = 0x7FF
    _SRAM_SELECT: ClassVar[int] = 0x10

    # `sram` is the initial image only (a loaded save, or omitted for a
    # zero-filled one); __post_init__ copies it into sram_image, starting
    # blank when it is not exactly `_SRAM_SIZE` bytes.
    sram: InitVar[bytes | bytearray | None] = None
    sram_image: SramImage = field(init=False, repr=False)
    # Per-window flag: True while that window currently maps SRAM (either
    # window, independently). Read() routes an SRAM-mapped window straight
    # to sram_image and a ROM-mapped window to the inherited flat mirror --
    # no window is ever both at once, so no write-through between the two
    # is needed.
    #
    # PORT-NOTE: length is fixed at 2 for this class and never resized after
    #   construction.
    # Rust equivalent: [bool; 2] (or a bitmask), not a growable Vec<bool>.
    # C++ equivalent: std::array<bool, 2>, not a growable vector.
    # Kept as-is here because: a fixed-length list costs nothing extra over
    #   a hypothetical fixed-array wrapper in Python.
    _window_is_sram: list[bool] = field(
        default_factory=lambda: [False, False], init=False, repr=False,
    )

    def __post_init__(self, sram: bytes | bytearray | None) -> None:
        self.sram_image = SramImage.of(self._SRAM_SIZE, sram)
        self._flat = bytearray(2 * _PAGE_16K)
        for window in range(2):
            self._sync_window(window)

    def _is_sram_bank(self, window: int) -> bool:
        # Either window may independently hold the SRAM-select code
        # (openMSX RomAscii16_2.cc readMem/writeMem check both regions'
        # bank registers the same way). Only window 1's *body* is ever
        # writable (see write()), which is what makes a window-0 SRAM
        # selection read-only in practice, not a restriction here.
        return self._banks[window] == self._SRAM_SELECT

    def _debug_windows(self) -> list[Window]:
        windows = super()._debug_windows()
        for window in range(2):
            if self._window_is_sram[window]:
                windows[window] = _sram_window(0)
        return windows

    def _sync_window(self, window: int) -> None:
        if self._is_sram_bank(window):
            # SRAM-mapped: read() routes this window to sram_image directly,
            # so _flat is left untouched (stale but unread) for this window.
            self._window_is_sram[window] = True
            return
        self._window_is_sram[window] = False
        super()._sync_window(window)

    def read(self, addr: int) -> int:
        idx = addr - 0x4000
        if 0 <= idx < _WINDOW_BYTES:
            window = idx >> 14  # idx // _PAGE_16K, as a shift
            if self._window_is_sram[window]:
                base = 0x4000 + window * _PAGE_16K
                return self.sram_image.read((addr - base) & self._SRAM_MASK)
            return self._flat[idx]
        return self._read_out_of_window(addr)

    def _read_out_of_window(self, addr: int) -> int:
        # Outside the two 16 KB windows: open bus, regardless of whether
        # either window is currently SRAM-selected -- see the base
        # Ascii16Mapper._read_out_of_window for the full rationale
        # (openMSX's RomAscii16_2::reset calls RomAscii16kB::reset, which
        # sets pages 0 and 3 unmapped, so the SRAM variant gets no
        # special-cased behaviour there over the plain ROM variant).
        return 0xFF

    def write(self, addr: int, value: int) -> None:
        if (0x6000 <= addr < 0x6800) or (0x7000 <= addr < 0x7800):
            window = 0 if addr < 0x7000 else 1
            old = self._banks[window]
            # Stored raw (unmasked) -- see GameMaster2Mapper's _banks PORT-NOTE
            # above for the shared explanation of this idiom.
            self._banks[window] = value
            if value != old:
                self._sync_window(window)
            _trace_bank(self, window, old, value, addr)
        elif 0x8000 <= addr < 0xC000:
            # Window 1's body only -- window 0 has no write path to SRAM at
            # all (see the class docstring), so this stays hardcoded to
            # window 1 even though _is_sram_bank() itself now checks either
            # window. Upper-bounded at 0xC000 for the same reason as
            # Ascii8Sram2Mapper.write()'s range guard: outside the two
            # windows is open bus, not a mirror, so a write there reaches
            # no real chip and must not fall through into SRAM.
            if self._is_sram_bank(1):
                self.sram_image.write((addr - 0x8000) & self._SRAM_MASK, value & 0xFF)

    def sram_medium(self) -> SramImage | None:
        return self.sram_image

    def snapshot(self) -> Ascii16Sram2MapperState:
        return {**super().snapshot(), "sram": bytearray(self.sram_image.data())}

    def parse_state(self, obj: object, label: str) -> Ascii16Sram2MapperState:
        state = check_object(obj, label, _ASCII16_SRAM2_KEYS)
        return {
            "banks": _parse_banks(state, label, 2),
            "sram": check_bytes(state["sram"], f"{label}.sram", self._SRAM_SIZE),
        }

    def apply_state(self, state: Mapping[str, object]) -> None:
        st = cast(Ascii16Sram2MapperState, state)
        super().apply_state(st)
        self.sram_image.restore(st["sram"])


@dataclass
class Ascii16Sram8Mapper(Ascii16Sram2Mapper):
    """ASCII16 mapper + 8 KB battery-backed SRAM."""

    kind: ClassVar[MapperKind] = MapperKind.ASCII16_SRAM8
    _SRAM_SIZE: ClassVar[int] = ASCII16_SRAM8_SIZE
    _SRAM_MASK: ClassVar[int] = 0x1FFF


class RTypeMapperState(TypedDict):
    """Save-state schema for RTypeMapper.snapshot()/restore()."""

    bank: int


_RTYPE_KEYS: frozenset[str] = frozenset(RTypeMapperState.__annotations__)


@dataclass
class RTypeMapper(BankTracingMapper):
    """R-Type (Irem) mapper: 16 KB fixed at 0x4000, 16 KB switchable at 0x8000.

    The fixed window at 0x4000–0x7FFF always shows ROM block
    _RTYPE_FIXED_BLOCK (0x17) -- a hardcoded block, not the ROM's size-
    derived last page (openMSX RomRType.cc reset(): setRom(1, 0x17); the
    real cartridge wires two physical ROM chips, and 0x17 is one of two
    content-identical "last page" blocks the hardware always shows here,
    per references/docs/"R-Type and Mega Flash ROM _ MSX Resource
    Center.md": "Bank 1: Fixed at 0Fh or 17h").
    The switchable window at 0x8000–0xBFFF starts at page 0.
    Bank register: write anywhere to 0x4000–0x7FFF.
    Bank mask: value & _RTYPE_MASK_HI when bit 4 set, else value & _RTYPE_MASK
    (openMSX RomRType).

    Note on generality: this mirrors openMSX RomBlocks::setRom's own
    two-tier block resolution (direct index if below the ROM's page count,
    else masked with page_count - 1; see _resolve_block) for
    _RTYPE_FIXED_BLOCK and for the switchable bank. A page that runs past
    the end of a short ROM reads open bus there (_sync_window). This has
    only been verified against the one 384 KB (24-page) cartridge image
    the primary reference and openMSX both describe, where 0x17 is directly selectable (23 < 24
    pages). Behaviour on any other ROM size (tests/test_rtype_mapper.py
    covers the masked fallback with 4- and 8-page fixtures) follows openMSX
    only and is unconfirmed against real hardware.
    """

    kind: ClassVar[MapperKind] = MapperKind.R_TYPE
    rom: bytes
    _bank: int = field(default=0, repr=False)
    # Fixed window's resolved ROM page (see __post_init__). ROM size never
    # changes post-construction, so the two-tier resolution the class
    # docstring describes runs once here rather than on every read.
    _fixed_block: int = field(init=False, repr=False)
    # Flat mirror of the two 16 KB windows (0x4000-0xBFFF), rebuilt only on
    # bank switch: reads are hot (millions/frame), switches are rare, so
    # resolving the window on every read is wasted work -- same rationale as
    # every other bank-switching mapper in this module.
    _flat: bytearray = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # Two-tier resolution (see class docstring).
        self._fixed_block = _resolve_block(_RTYPE_FIXED_BLOCK, self._num_pages())
        self._flat = bytearray(2 * _PAGE_16K)
        self._sync_window(0)
        self._sync_window(1)

    def _num_pages(self) -> int:
        return max(1, len(self.rom) // _PAGE_16K)

    def _sync_window(self, window: int) -> None:
        if window == 0:
            page = self._fixed_block
        else:
            page = _resolve_block(self._bank, self._num_pages())
        src = self.rom[page * _PAGE_16K : (page + 1) * _PAGE_16K]
        dst = window * _PAGE_16K
        self._flat[dst : dst + len(src)] = src
        if len(src) < _PAGE_16K:
            # Page runs past the end of a short/truncated ROM: open bus.
            self._flat[dst + len(src) : dst + _PAGE_16K] = b"\xff" * (_PAGE_16K - len(src))

    def read(self, addr: int) -> int:
        idx = addr - 0x4000
        if 0 <= idx < 2 * _PAGE_16K:
            return self._flat[idx]
        return 0xFF

    def write(self, addr: int, value: int) -> None:
        if 0x4000 <= addr < 0x8000:
            if value & _RTYPE_HI_BIT:
                value = value & _RTYPE_MASK_HI
            else:
                value = value & _RTYPE_MASK
            old = self._bank
            self._bank = value
            if value != old:
                self._sync_window(1)
            _trace_bank(self, 1, old, self._bank, addr)

    def snapshot(self) -> RTypeMapperState:
        return {"bank": self._bank}

    def parse_state(self, obj: object, label: str) -> RTypeMapperState:
        state = check_object(obj, label, _RTYPE_KEYS)
        # write() stores 0x00-0x0F (bit 4 clear) or 0x10-0x17 (bit 4 set).
        return {"bank": check_int(state["bank"], f"{label}.bank", 0, _RTYPE_MASK_HI)}

    def apply_state(self, state: Mapping[str, object]) -> None:
        st = cast(RTypeMapperState, state)
        self._bank = st["bank"]
        self._sync_window(1)

    def debug_bank(self, page: int) -> BankView:
        windows: list[Window] = [
            _rom_window(self._fixed_block, _PAGE_16K, self.rom),
            _rom_window(self._bank, _PAGE_16K, self.rom),
        ]
        return _bank_view(windows, page)

    def reset(self) -> None:
        """Restore the switchable window's bank register to its power-on
        value (0) and resync it. The fixed window (_fixed_block) is
        resolved once from ROM size at construction and never changes."""
        self._bank = 0
        self._sync_window(1)


class KonamiMapperState(TypedDict):
    """Save-state schema for KonamiMapper.snapshot()/restore()."""

    banks: list[int]


_KONAMI_KEYS: frozenset[str] = frozenset(KonamiMapperState.__annotations__)


@dataclass
class KonamiMapper(BankTracingMapper):
    """Konami (Konami4) mapper: four 8 KB windows.

    Window 0 (0x4000–0x5FFF) is permanently fixed to page 0.
    Windows 1–3 are switched by writing the page index to an address
    within the window itself (0x6000–0x7FFF, 0x8000–0x9FFF, 0xA000–0xBFFF).
    """

    kind: ClassVar[MapperKind] = MapperKind.KONAMI
    rom: bytes
    # Fixed-length (4) for this class's whole lifetime -- see GameMaster2Mapper's
    # _banks PORT-NOTE.
    _banks: list[int] = field(default_factory=lambda: [0, 1, 2, 3], repr=False)
    # Flat mirror of the four banked windows (0x4000-0xBFFF), rebuilt only on
    # bank switch: reads are hot (millions/frame), switches are rare, so
    # resolving the window on every read is wasted work. Window 0 is fixed
    # to page 0 and is populated once in __post_init__ but never re-synced
    # by write() (writes to 0x4000-0x5FFF are ignored).
    _flat: bytearray = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._flat = bytearray(4 * _PAGE_8K)
        for window in range(4):
            self._sync_window(window)

    def _bank_mask(self) -> int:
        # Konami4 hardware: 5-bit bank register, fixed regardless of the
        # ROM's actual page count (openMSX RomKonami::setBlockMask(31)).
        # Not a cap on the page count itself -- see _select_page.
        return 31

    def _num_pages(self) -> int:
        return max(1, len(self.rom) // _PAGE_8K)

    def _select_page(self, value: int) -> int:
        # openMSX RomBlocks::setRom's two-tier resolution: a raw value
        # already below the ROM's real (uncapped) page count selects that
        # page directly; only a value at or above it is folded through the
        # fixed 5-bit mask, and even then _sync_window's own bounds check
        # resolves it to open bus if it is still out of range. Same shape
        # as KonamiSCCMapper._select_page -- the mask differs (fixed here,
        # derived from the ROM's own page count there), not the two-tier
        # structure.
        pages = self._num_pages()
        if value < pages:
            return value
        return value & self._bank_mask()

    def _sync_window(self, window: int) -> None:
        page = self._banks[window]
        src = self.rom[page * _PAGE_8K : (page + 1) * _PAGE_8K]
        dst = window * _PAGE_8K
        self._flat[dst : dst + len(src)] = src
        if len(src) < _PAGE_8K:
            # Page runs past the end of a short/truncated ROM: open bus.
            self._flat[dst + len(src) : dst + _PAGE_8K] = b"\xff" * (_PAGE_8K - len(src))

    def read(self, addr: int) -> int:
        idx = addr - 0x4000
        if 0 <= idx < _WINDOW_BYTES:
            return self._flat[idx]
        # Outside the four windows: real hardware mirrors windows 0/1 into
        # 0x0000-0x3FFF and windows 2/3 into 0xC000-0xFFFF (openMSX
        # RomKonami::bankSwitch; the real-hardware reports in openMSX issue
        # #1213, saved under references/docs/: "Konami: 0000-3FFF is always
        # the same as page 1, C000-FFFF is always the same as page 2"). The MSX
        # Wiki MegaROM page's table gives the SCC direction for this mapper
        # too; it is not followed. Both ranges land inside _flat directly,
        # with no separate bank/bounds arithmetic needed: idx = addr for
        # the low mirror (no shift), idx = addr - 0x8000 for the high one.
        if addr < 0x4000:
            return self._flat[addr]
        return self._flat[addr - 0x8000]

    def write(self, addr: int, value: int) -> None:
        if 0x6000 <= addr < 0x8000:
            window = 1
        elif 0x8000 <= addr < 0xA000:
            window = 2
        elif 0xA000 <= addr < 0xC000:
            window = 3
        else:
            # Writes to 0x4000–0x5FFF are ignored; window 0 is fixed to page 0.
            return
        new = self._select_page(value)
        old = self._banks[window]
        self._banks[window] = new
        if new != old:
            self._sync_window(window)
        _trace_bank(self, window, old, new, addr)

    def snapshot(self) -> KonamiMapperState:
        return {"banks": list(self._banks)}

    def parse_state(self, obj: object, label: str) -> KonamiMapperState:
        state = check_object(obj, label, _KONAMI_KEYS)
        return {"banks": _parse_banks(state, label, 4)}

    def apply_state(self, state: Mapping[str, object]) -> None:
        st = cast(KonamiMapperState, state)
        self._banks[:] = st["banks"]
        for window in range(4):
            self._sync_window(window)

    def debug_bank(self, page: int) -> BankView:
        windows: list[Window] = []
        for bank in self._banks:
            windows.append(_rom_window(bank, _PAGE_8K, self.rom))
        return _bank_view(windows, page)

    def reset(self) -> None:
        """Restore all four bank registers to their power-on pages
        (0, 1, 2, 3) and resync the flat read-path mirror.
        MajutsushiMapper.reset() calls this and then also silences its
        DAC."""
        self._banks[:] = [0, 1, 2, 3]
        for window in range(4):
            self._sync_window(window)


def _dac_level(value: int) -> int:
    """8-bit unsigned DAC byte to a signed level: openMSX DACSound8U at half
    scale, so every source leaves the mix 6 dB of headroom (audio-mixer)."""
    return (value - 0x80) * 128


class MajutsushiMapperState(KonamiMapperState):
    last_dac: int


_MAJUTSUSHI_KEYS: frozenset[str] = frozenset(MajutsushiMapperState.__annotations__)


@dataclass
class MajutsushiMapper(KonamiMapper):
    """Konami mapper + DAC (the Majutsushi mapper).

    Writes to 0x5000–0x5FFF are routed to the DAC (8-bit unsigned PCM; MSX
    Wiki "MegaROM Mappers", "Konami MegaROMs without SCC" notes);
    all other behaviour -- bank switching (write()) and reads, mirror
    included -- is inherited from KonamiMapper unchanged. This matches
    openMSX's RomMajutsushi exactly: it subclasses RomKonami and overrides
    only reset(), writeMem() (the same DAC intercept) and
    getWriteCacheLine() -- no readMem/peekMem override, and RomKonami's
    own bankSwitch() is not virtual, so nothing about bank selection or
    the read-side mirror can differ between the two classes on real
    hardware either.

    DAC writes are timestamped with the clock record's cycle count and fed
    to an EventDac (msx/dac.py), which places them at their sub-frame
    sample positions (same role as openMSX's BlipBuffer delta).
    """

    kind: ClassVar[MapperKind] = MapperKind.MAJUTSUSHI
    _DAC_SILENCE: ClassVar[int] = 0x80
    # Last byte written to the DAC: the save-state value.
    _last_dac: int = field(default=_DAC_SILENCE, init=False, repr=False)
    pcm: EventDac = field(default_factory=EventDac, init=False, repr=False)
    # The emulated time (msx/clock.py) that timestamps DAC writes;
    # msx/machine_loader.py gives the machine's record.
    _clock: CoreClock = field(default_factory=CoreClock, init=False, repr=False)

    def reset(self) -> None:
        """super().reset() restores the bank registers (see
        KonamiMapper.reset()); this also silences the DAC and drops any
        DAC events queued but not yet consumed by generate_samples(),
        matching openMSX's RomMajutsushi::reset() -> dac.reset()."""
        super().reset()
        self._last_dac = self._DAC_SILENCE
        self.pcm.reset(0)

    def write(self, addr: int, value: int) -> None:
        if 0x5000 <= addr < 0x6000:
            value = value & 0xFF
            self._last_dac = value
            self.pcm.write(self._clock.cycle, _dac_level(value))
        else:
            super().write(addr, value)

    def generate_samples(
        self, n: int, frame_start: int = 0, frame_end: int = 0
    ) -> bytearray | None:
        """Return this frame's DAC PCM, or None when silent (see EventDac)."""
        return self.pcm.generate_samples(n, frame_start, frame_end)

    def snapshot(self) -> MajutsushiMapperState:
        return {**super().snapshot(), "last_dac": self._last_dac}

    def parse_state(self, obj: object, label: str) -> MajutsushiMapperState:
        state = check_object(obj, label, _MAJUTSUSHI_KEYS)
        return {
            "banks": _parse_banks(state, label, 4),
            "last_dac": check_int(state["last_dac"], f"{label}.last_dac", 0, 0xFF),
        }

    def apply_state(self, state: Mapping[str, object]) -> None:
        st = cast(MajutsushiMapperState, state)
        super().apply_state(st)
        self._last_dac = st["last_dac"]
        self.pcm.reset(_dac_level(self._last_dac))


class KonamiSCCMapperState(TypedDict):
    banks: list[int]
    scc_mode: bool


_KONAMI_SCC_KEYS: frozenset[str] = frozenset(KonamiSCCMapperState.__annotations__)


@dataclass
class KonamiSCCMapper(BankTracingMapper):
    """Konami SCC mapper: 8 KB bank switching in the same style as
    KonamiMapper, extended with SCC mode. Same two-tier page-select
    resolution (see _select_page), but a different mask -- derived from
    this ROM's own page count rather than KonamiMapper's fixed 5 bits --
    and windows mirror outside 0x4000-0xBFFF in the opposite direction
    (see read()).

    When the window-2 bank register value has its low 6 bits all set
    ((value & 0x3F) == 0x3F), the address range 0x9800–0x9FFF is redirected to
    SCC registers instead of ROM. This does not suppress the bank update:
    window 2's bank register is selected from the same written value on
    every write to its zone, enable code included (openMSX RomKonamiSCC's
    writeMem tests the two independently, not as an if/else).

    All four windows are switchable. Each bank register occupies only the
    low 2 KB of its window's register zone:
        bank 0 (0x4000): 0x5000–0x57FF
        bank 1 (0x6000): 0x7000–0x77FF
        bank 2 (0x8000): 0x9000–0x97FF  (0x3F also enables SCC)
        bank 3 (0xA000): 0xB000–0xB7FF
    Decoding the whole window would wrongly treat ordinary writes (e.g. a
    BIOS RAM test hitting 0xBF00) as bank switches.
    """

    kind: ClassVar[MapperKind] = MapperKind.KONAMI_SCC
    rom: bytes
    scc: "SCC"
    # Fixed-length (4) for this class's whole lifetime -- see GameMaster2Mapper's
    # _banks PORT-NOTE.
    _banks: list[int] = field(default_factory=lambda: [0, 1, 2, 3], repr=False)
    _scc_mode: bool = field(default=False, init=False, repr=False)
    # Flat mirror of the four banked windows (0x4000-0xBFFF), rebuilt only on
    # bank switch. Reads are hot (millions/frame) and switches are rare, so
    # trading the per-read window-resolution branch + bounds check for a
    # per-switch 8 KB copy is a straight win.
    _flat: bytearray = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._flat = bytearray(4 * _PAGE_8K)
        for window in range(4):
            self._sync_window(window)

    def _num_pages(self) -> int:
        return max(1, len(self.rom) // _PAGE_8K)

    def _select_page(self, value: int) -> int:
        # RomKonamiSCC installs no setBlockMask override, so openMSX uses
        # the default mask derived from this ROM's own page count
        # (_resolve_block) -- unlike KonamiMapper's fixed 5-bit mask.
        return _resolve_block(value, self._num_pages())

    def _sync_window(self, window: int) -> None:
        page = self._banks[window]
        src = self.rom[page * _PAGE_8K : (page + 1) * _PAGE_8K]
        dst = window * _PAGE_8K
        self._flat[dst : dst + len(src)] = src
        if len(src) < _PAGE_8K:
            # Page runs past the end of a short/truncated ROM: open bus.
            self._flat[dst + len(src) : dst + _PAGE_8K] = b"\xff" * (_PAGE_8K - len(src))

    def read(self, addr: int) -> int:
        if self._scc_mode and 0x9800 <= addr <= 0x9FFF:
            return self.scc.read(addr - 0x9800)
        idx = addr - 0x4000
        if 0 <= idx < _WINDOW_BYTES:
            return self._flat[idx]
        # Outside the four windows: real hardware mirrors windows 0/1 into
        # 0xC000-0xFFFF and windows 2/3 into 0x0000-0x3FFF (openMSX
        # RomKonamiSCC::bankSwitch; confirmed on an original Konami SCC
        # cartridge in openMSX issue #1213, saved under references/docs/) --
        # the opposite direction from plain KonamiMapper. Both ranges land
        # inside _flat directly, with no separate bank/bounds arithmetic
        # needed: idx = addr + 0x4000 for the low mirror, idx = addr -
        # 0xC000 for the high one. The mirror is checked here (i.e. only
        # once the SCC zone check above has already missed) because it is
        # pure ROM and never SCC-routed, whatever scc_mode holds -- openMSX's own
        # SCC-visibility check only ever tests the raw address against
        # 0x9800-0x9FFF, never a mirrored one.
        if addr < 0x4000:
            return self._flat[addr + 0x4000]
        return self._flat[addr - 0xC000]

    def _switch_bank(self, window: int, value: int, addr: int) -> None:
        new = self._select_page(value)
        old = self._banks[window]
        self._banks[window] = new
        if new != old:
            self._sync_window(window)
        _trace_bank(self, window, old, new, addr)

    def write(self, addr: int, value: int) -> None:
        # SCC register writes take priority over bank-register writes.
        if self._scc_mode and 0x9800 <= addr <= 0x9FFF:
            self.scc.write(addr - 0x9800, value)
            return
        if 0x5000 <= addr < 0x5800:
            self._switch_bank(0, value, addr)
        elif 0x7000 <= addr < 0x7800:
            self._switch_bank(1, value, addr)
        elif 0x9000 <= addr < 0x9800:
            # Window 2 bank register: low 6 bits all set enables SCC mode
            # (upper 2 bits are don't-care); any other value disables it.
            # openMSX's writeMem tests this and the page-selection zone as
            # two independent conditions, not if/else, so the bank update
            # below runs unconditionally -- including on the enable-code
            # write, which also updates window 2's bank register on real
            # hardware (it does not leave it untouched).
            self._scc_mode = (value & 0x3F) == 0x3F
            self._switch_bank(2, value, addr)
        elif 0xB000 <= addr < 0xB800:
            self._switch_bank(3, value, addr)
        # Writes outside the four register zones are ignored.

    def snapshot(self) -> KonamiSCCMapperState:
        # SCC chip state is snapshotted separately by the state module.
        return {"banks": list(self._banks), "scc_mode": self._scc_mode}

    def parse_state(self, obj: object, label: str) -> KonamiSCCMapperState:
        state = check_object(obj, label, _KONAMI_SCC_KEYS)
        return {
            "banks": _parse_banks(state, label, 4),
            "scc_mode": check_bool(state["scc_mode"], f"{label}.scc_mode"),
        }

    def apply_state(self, state: Mapping[str, object]) -> None:
        st = cast(KonamiSCCMapperState, state)
        self._banks[:] = st["banks"]
        self._scc_mode = st["scc_mode"]
        for window in range(4):
            self._sync_window(window)

    def debug_bank(self, page: int) -> BankView:
        windows: list[Window] = []
        for bank in self._banks:
            windows.append(_rom_window(bank, _PAGE_8K, self.rom))
        return _bank_view(windows, page)

    def reset(self) -> None:
        """Restore all four bank registers to their power-on pages
        (0, 1, 2, 3), disable SCC mode, and resync the flat read-path
        mirror."""
        self._banks[:] = [0, 1, 2, 3]
        self._scc_mode = False
        for window in range(4):
            self._sync_window(window)


_SCCI_RAM_BLOCKS = 8
# Real SCC-I cartridges (Konami 052539) have a 128 KB (16 x 8 KB block)
# address space but only 64 KB of physical RAM. One factory variant has the
# RAM at blocks 0-7 and reads 0xFF at 8-15, the other the reverse (see
# references/docs/Konami's Sound Cartridge (SCC+) for the MSX.md,
# "Hardware Properties"/"Programming" sections). SCCRAM.BAS on a real
# HB-F1XD with the author's cartridge (2026-12-14) confirmed the first
# variant: blocks 0-7 hold RAM, blocks 8-15 read 0xFF and drop writes, and
# bank bits 7-4 are ignored.
#
# Two layouts (openspec cart-scc-i "SCC-I RAM layout"):
# - "mirror" (the default, extension scc_plus): block = bank & 0x07, so block
#   N and N+8 alias the same 8 KB. This is the "connect the two 64 KB banks"
#   modification the same reference documents; software written for either
#   factory variant works.
# - "lower" (extension scc_plus_lower): block = bank & 0x0F, blocks 8-15 are
#   unmapped, as on the measured cartridge.
SCCI_LAYOUT_MIRROR = "mirror"
SCCI_LAYOUT_LOWER = "lower"
_SCCI_BANK_MASK = 0x07        # mirror layout
_SCCI_LOWER_BANK_MASK = 0x0F  # lower layout; blocks >= _SCCI_RAM_BLOCKS are unmapped
_SCCI_RAM_SIZE = _SCCI_RAM_BLOCKS * _PAGE_8K  # 64 KB
_SCCI_SCC_WINDOW_LEN = 0x800  # 0x9800-0x9FFF or 0xB800-0xBFFF
_SCCI_NO_WINDOW = 0x10000  # above every CPU address, so no access matches


class SCCICartState(TypedDict):
    ram: bytearray
    banks: list[int]
    mode_register: int


_SCCI_KEYS: frozenset[str] = frozenset(SCCICartState.__annotations__)


@dataclass
class SCCICart(BankTracingMapper):
    """SCC-I cartridge (community/openMSX docs: "SCC+"): 64 KB of physical
    bank-switched RAM, addressed as if it were 128 KB (in the default
    "mirror" layout block N mirrors block N+8; in the "lower" layout blocks
    8-15 read 0xFF -- see `SCCI_LAYOUT_MIRROR`) in four 8 KB windows at
    0x4000-0xBFFF -- no ROM is ever loaded, RAM starts blank -- plus an
    `SCC` chip reachable at 0x9800-0x9FFF (classic/Compatible mode) or
    0xB800-0xBFFF (Plus mode), selected by a mode register at 0xBFFE/
    0xBFFF. Ground truth: openMSX `MSXSCCPlusCart`; the mode register, the
    0x3F SCC-enable value and the Compatible/Plus register maps agree with
    references/docs/"Konami's Sound Cartridge (SCC+) for the MSX.md".

    Same four bank-register zones as `KonamiSCCMapper` (0x5000-0x57FF,
    0x7000-0x77FF, 0x9000-0x97FF, 0xB000-0xB7FF), but each window's register
    selects a block by the layout's mask (see `ram_layout`) and a
    RAM-write-region bit (from the mode register) can turn a
    whole window into a plain RAM window, overriding both the bank-register
    zone and the SCC register window for that window -- see write().
    """

    kind: ClassVar[MapperKind] = MapperKind.SCC_I_CART
    scc: "SCC"
    # SCCI_LAYOUT_MIRROR (default) or SCCI_LAYOUT_LOWER; fixed for the
    # cartridge's lifetime, taken from the extension (not saved in a state).
    ram_layout: str = SCCI_LAYOUT_MIRROR
    ram: bytearray = field(
        default_factory=lambda: bytearray(_SCCI_RAM_SIZE), init=False, repr=False
    )
    _banks: list[int] = field(default_factory=lambda: [0, 1, 2, 3], repr=False)
    _mode_register: int = field(default=0, init=False, repr=False)
    # PORT-NOTE: fixed-length (4), one flag per window, allocated once at
    #   construction and never resized -- same convention as the other
    #   bank-switching mappers' _window_is_sram fields in this file (e.g.
    #   Ascii8Sram2Mapper, GameMaster2Mapper, Ascii16Sram2Mapper).
    # Rust equivalent: [bool; 4] (or a bitmask), not a growable Vec<bool>.
    # C++ equivalent: std::array<bool, 4>, not a growable vector.
    # Kept as-is here because: a fixed-length list costs nothing extra over
    #   a hypothetical fixed-array wrapper in Python.
    _is_ram_segment: list[bool] = field(
        default_factory=lambda: [False, False, False, False], init=False, repr=False
    )
    # True for a window on an unmapped block (lower layout, blocks 8-15):
    # reads give 0xFF and RAM writes are dropped. Always False in mirror.
    _window_unmapped: list[bool] = field(
        default_factory=lambda: [False, False, False, False], init=False, repr=False
    )
    # Cached `block * _PAGE_8K` per window (block from `_block`) -- recomputed
    # only on bank switch (_sync_window_base), not on every read/write, the
    # same hot-path trade-off KonamiSCCMapper's own _flat mirror documents
    # ("reads are hot (millions/frame) and switches are rare").
    _window_base: list[int] = field(
        default_factory=lambda: [0, 0, 0, 0], init=False, repr=False
    )
    # The SCC register window's base address (0x9800 classic, 0xB800 Plus), or
    # _SCCI_NO_WINDOW when it is inactive.
    _scc_window_base: int = field(default=_SCCI_NO_WINDOW, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.ram_layout not in (SCCI_LAYOUT_MIRROR, SCCI_LAYOUT_LOWER):
            raise ValueError(f"SCCICart: unknown ram_layout {self.ram_layout!r}")
        for window in range(4):
            self._sync_window_base(window)
        self._set_mode_register(0)

    def _block(self, bank: int) -> int:
        """The 8 KB block a bank register value selects in this layout."""
        if self.ram_layout == SCCI_LAYOUT_LOWER:
            return bank & _SCCI_LOWER_BANK_MASK
        return bank & _SCCI_BANK_MASK

    def _sync_window_base(self, window: int) -> None:
        block = self._block(self._banks[window])
        unmapped = block >= _SCCI_RAM_BLOCKS
        self._window_unmapped[window] = unmapped
        self._window_base[window] = 0 if unmapped else block * _PAGE_8K

    def read(self, addr: int) -> int:
        base = self._scc_window_base
        if base <= addr < base + _SCCI_SCC_WINDOW_LEN:
            return self.scc.read(addr - base)
        if 0x4000 <= addr < 0xC000:
            window = (addr >> 13) - 2
            if self._window_unmapped[window]:
                return 0xFF
            return self.ram[self._window_base[window] + (addr & 0x1FFF)]
        return 0xFF

    def write(self, addr: int, value: int) -> None:
        if addr < 0x4000 or addr >= 0xC000:
            return
        # Mode register is mapped at both 0xBFFE and 0xBFFF -- OR-ing in bit
        # 0 collapses either address to 0xBFFF, so one comparison covers both.
        if (addr | 0x0001) == 0xBFFF:
            self._set_mode_register(value)
            return
        window = (addr >> 13) - 2
        if self._is_ram_segment[window]:
            # A RAM-write region takes priority over both the bank-register
            # zone and the SCC register window for this window (matches
            # openMSX MSXSCCPlusCart::writeMem's check order). A window on an
            # unmapped block (lower layout) drops the write.
            if not self._window_unmapped[window]:
                self.ram[self._window_base[window] + (addr & 0x1FFF)] = value
            return
        if (addr & 0x1800) == 0x1000:
            old = self._banks[window]
            new = value & 0xFF
            self._banks[window] = new
            self._sync_window_base(window)
            self._sync_scc_window()
            _trace_bank(self, window, old, new, addr)
            return
        base = self._scc_window_base
        if base <= addr < base + _SCCI_SCC_WINDOW_LEN:
            self.scc.write(addr - base, value)
        # Writes outside all of the above zones are ignored.

    def _set_mode_register(self, value: int) -> None:
        self._mode_register = value & 0xFF
        self.scc.set_mode(bool(self._mode_register & 0x20))
        if self._mode_register & 0x10:
            self._is_ram_segment[:] = [True, True, True, True]
        else:
            self._is_ram_segment[0] = bool(self._mode_register & 0x01)
            self._is_ram_segment[1] = bool(self._mode_register & 0x02)
            # Window 2's RAM-write bit additionally requires Plus mode.
            self._is_ram_segment[2] = (self._mode_register & 0x24) == 0x24
            self._is_ram_segment[3] = False
        self._sync_scc_window()

    def _sync_scc_window(self) -> None:
        """Recompute which SCC register window, if any, is currently active.

        Plus mode: window 3's bank register bit 7 gates the SCC+ window at
        0xB800. Compatible mode: window 2's low 6 bits all set (same
        enable code as KonamiSCCMapper) gates the classic window at 0x9800.
        """
        if (self._mode_register & 0x20) and (self._banks[3] & 0x80):
            self._scc_window_base = 0xB800
        elif not (self._mode_register & 0x20) and ((self._banks[2] & 0x3F) == 0x3F):
            self._scc_window_base = 0x9800
        else:
            self._scc_window_base = _SCCI_NO_WINDOW

    def reset(self) -> None:
        """Restore the four bank registers and the mode register to their
        power-on values (0, 1, 2, 3 and 0x00 respectively). `self.ram` is
        never touched. Mirrors __post_init__'s own shape: resync every
        window base from the freshly-reset banks, then push mode register
        0 through _set_mode_register -- which itself re-derives Compatible
        mode/the inactive SCC window and pushes scc.set_mode(False), so no
        separate re-sync step is needed."""
        self._banks[:] = [0, 1, 2, 3]
        for window in range(4):
            self._sync_window_base(window)
        self._set_mode_register(0)

    def snapshot(self) -> SCCICartState:
        # SCC chip state is snapshotted separately by the state module.
        return {
            "ram": bytearray(self.ram),
            "banks": list(self._banks),
            "mode_register": self._mode_register,
        }

    def parse_state(self, obj: object, label: str) -> SCCICartState:
        state = check_object(obj, label, _SCCI_KEYS)
        return {
            "ram": check_bytes(state["ram"], f"{label}.ram", _SCCI_RAM_SIZE),
            "banks": _parse_banks(state, label, 4),
            "mode_register": check_int(state["mode_register"], f"{label}.mode_register", 0, 0xFF),
        }

    def apply_state(self, state: Mapping[str, object]) -> None:
        st = cast(SCCICartState, state)
        self.ram[:] = st["ram"]
        self._banks[:] = st["banks"]
        for window in range(4):
            self._sync_window_base(window)
        self._set_mode_register(st["mode_register"])

    def debug_bank(self, page: int) -> BankView:
        # RAM, not ROM: each window maps the block `_block` gives
        # (_sync_window_base), so the page is a RAM block (8-15 in the lower
        # layout are unmapped and read 0xFF).
        windows: list[Window] = []
        for bank in self._banks:
            windows.append((WINDOW_PAGE, self._block(bank)))
        return _bank_view(windows, page)


_HALNOTE_ROM_SIZE = 1048576   # 1 MB, 128 x 8 KB banks
_HALNOTE_SUBBANK_SIZE = 2048  # 2 KB JIS2 dictionary sub-mapper block
_HALNOTE_SUBMAPPER_ROM_BASE = 524288  # 0x80000: upper half of the 1 MB ROM
_HALNOTE_SRAM_ENABLE_BIT = 0x80    # bank-0 register bit 7
_HALNOTE_SUBMAPPER_ENABLE_BIT = 0x80  # bank-1 register bit 7
_HALNOTE_PAGE_MASK = 0x7F  # 128 banks fit exactly in 7 bits -- no modulo needed


class HalnoteMapperState(TypedDict):
    banks: list[int]
    subbanks: list[int]
    sram: bytearray


_HALNOTE_KEYS: frozenset[str] = frozenset(HalnoteMapperState.__annotations__)


@dataclass
class HalnoteMapper(BankTracingMapper):
    """Sony HBI-J1's Halnote mapper (MSX-JE word-processor ROM): a 1 MB ROM
    as 128 x 8 KB banks, a JIS2 dictionary sub-mapper, and 16 KB SRAM.

    Ground truth: openMSX RomHalnote, cross-checked against "MegaROM Mappers
    - MSX Wiki.md"'s Halnote section (register addresses agree exactly).

    Four main 8 KB windows: 0x4000-0x5FFF (bank 0), 0x6000-0x7FFF (bank 1),
    0x8000-0x9FFF (bank 2), 0xA000-0xBFFF (bank 3). Each bank register is
    written at `(addr & 0x1FFF) == 0x0FFF` within its window (0x4FFF/0x6FFF/
    0x8FFF/0xAFFF); the low 7 bits select one of the 128 physical pages
    (128 = 2**7, so no page count exceeds this codebase's fixed-size ROM --
    no masking-vs-modulo ambiguity the way non-power-of-two ROMs elsewhere
    in this module have). Bank 0's top bit (0x80) additionally gates 16 KB
    of SRAM at 0x0000-0x3FFF (two flat, non-bank-switched 8 KB halves); bank
    1's top bit (0x80) additionally gates a sub-mapper that shadows
    0x7000-0x77FF/0x7800-0x7FFF (the upper half of window 1) with two
    independently-selected 2 KB blocks from the ROM's upper 512 KB, chosen
    by sub-bank registers at 0x77FF/0x7FFF (each holding one full byte, 256
    possible 2 KB blocks -- no masking needed, 256 x 2 KB exactly spans the
    512 KB region). 0xC000-0xFFFF is always unmapped (0xFF/ignored) -- this
    device never places content there.
    """

    kind: ClassVar[MapperKind] = MapperKind.HALNOTE

    rom: bytes
    # The initial image only; see Ascii8Sram2Mapper's `sram`.
    sram: InitVar[bytes | bytearray | None] = None
    sram_image: SramImage = field(init=False, repr=False)

    # Every window starts at ROM page 0 (openMSX RomHalnote::reset).
    _banks: list[int] = field(default_factory=lambda: [0, 0, 0, 0], repr=False)
    _subbanks: list[int] = field(default_factory=lambda: [0, 0], repr=False)
    _sram_enabled: bool = field(default=False, init=False, repr=False)
    _submapper_enabled: bool = field(default=False, init=False, repr=False)
    _flat: bytearray = field(init=False, repr=False)

    def __post_init__(self, sram: bytes | bytearray | None) -> None:
        if len(self.rom) != _HALNOTE_ROM_SIZE:
            raise ValueError(
                f"HalnoteMapper: expected a {_HALNOTE_ROM_SIZE}-byte ROM, "
                f"got {len(self.rom)}"
            )
        self.sram_image = SramImage.of(HALNOTE_SRAM_SIZE, sram)
        self._flat = bytearray(_WINDOW_BYTES)
        for window in range(4):
            self._sync_window(window)

    def _sync_window(self, window: int) -> None:
        page = self._banks[window] & _HALNOTE_PAGE_MASK
        src = self.rom[page * _PAGE_8K:(page + 1) * _PAGE_8K]
        dst = window * _PAGE_8K
        self._flat[dst:dst + _PAGE_8K] = src

    def reset(self) -> None:
        """Restore bank/sub-bank registers and both enable flags to their
        construction defaults, matching openMSX's RomHalnote::reset(). SRAM
        contents are left untouched -- only the enable flag resets."""
        self._banks[:] = [0, 0, 0, 0]
        self._subbanks[:] = [0, 0]
        self._sram_enabled = False
        self._submapper_enabled = False
        for window in range(4):
            self._sync_window(window)

    def read(self, addr: int) -> int:
        if addr < 0x4000:
            return self.sram_image.read(addr) if self._sram_enabled else 0xFF
        if addr < 0xC000:
            if self._submapper_enabled and 0x7000 <= addr < 0x8000:
                subbank = 0 if addr < 0x7800 else 1
                offset = (
                    _HALNOTE_SUBMAPPER_ROM_BASE
                    + self._subbanks[subbank] * _HALNOTE_SUBBANK_SIZE
                    + (addr & (_HALNOTE_SUBBANK_SIZE - 1))
                )
                return self.rom[offset]
            return self._flat[addr - 0x4000]
        return 0xFF  # 0xC000-0xFFFF: always unmapped

    def write(self, addr: int, value: int) -> None:
        if addr < 0x4000:
            if self._sram_enabled:
                self.sram_image.write(addr, value & 0xFF)
            return
        if addr >= 0xC000:
            return  # always unmapped
        if addr in (0x77FF, 0x7FFF):
            self._subbanks[0 if addr == 0x77FF else 1] = value & 0xFF
            return
        if (addr & 0x1FFF) == 0x0FFF:
            window = (addr - 0x4000) // _PAGE_8K
            old = self._banks[window]
            self._banks[window] = value
            if window == 0:
                self._sram_enabled = bool(value & _HALNOTE_SRAM_ENABLE_BIT)
            elif window == 1:
                self._submapper_enabled = bool(value & _HALNOTE_SUBMAPPER_ENABLE_BIT)
            self._sync_window(window)
            _trace_bank(self, window, old, value, addr)

    def sram_medium(self) -> SramImage | None:
        return self.sram_image

    def snapshot(self) -> HalnoteMapperState:
        # sram_enabled/submapper_enabled are not persisted here -- they are
        # fully determined by bank_0/bank_1's top bit (see apply_state(), which
        # re-derives rather than restores them) -- see machine-state's
        # "HBI-J1 MSX-JE SRAM state save and restore" Requirement.
        return {
            "banks": list(self._banks),
            "subbanks": list(self._subbanks),
            "sram": bytearray(self.sram_image.data()),
        }

    def parse_state(self, obj: object, label: str) -> HalnoteMapperState:
        state = check_object(obj, label, _HALNOTE_KEYS)
        return {
            "banks": _parse_banks(state, label, 4),
            "subbanks": check_int_list(state["subbanks"], f"{label}.subbanks", 2, 0, 0xFF),
            "sram": check_bytes(state["sram"], f"{label}.sram", HALNOTE_SRAM_SIZE),
        }

    def apply_state(self, state: Mapping[str, object]) -> None:
        st = cast(HalnoteMapperState, state)
        self._banks[:] = st["banks"]
        self._subbanks[:] = st["subbanks"]
        # sram_enabled/submapper_enabled are derived from bank_0/bank_1's top
        # bit (see write()), not part of HalnoteMapperState -- deriving them
        # here means apply_state() can't construct a state the top bit disagrees
        # with (e.g. a hand-edited or foreign-generated state file).
        self._sram_enabled = bool(self._banks[0] & _HALNOTE_SRAM_ENABLE_BIT)
        self._submapper_enabled = bool(self._banks[1] & _HALNOTE_SUBMAPPER_ENABLE_BIT)
        self.sram_image.restore(st["sram"])
        for window in range(4):
            self._sync_window(window)

    def debug_bank(self, page: int) -> BankView:
        if page == 0:
            # Page 0 is one 16 KB SRAM window.
            return BankView(BANK_SRAM_PAGE) if self._sram_enabled else NO_BANK
        windows: list[Window] = []
        for bank in self._banks:
            windows.append(_rom_window(bank & _HALNOTE_PAGE_MASK, _PAGE_8K, self.rom))
        view = _bank_view(windows, page)
        if page != 1 or not self._submapper_enabled:
            return view
        sub0, sub1 = self._subbanks
        return BankView(
            view.bank, view.window_kinds, view.window_values, 2, (sub0, sub1),
            (_HALNOTE_SUBMAPPER_ROM_BASE + sub0 * _HALNOTE_SUBBANK_SIZE,
             _HALNOTE_SUBMAPPER_ROM_BASE + sub1 * _HALNOTE_SUBBANK_SIZE),
        )
