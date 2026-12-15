"""YAML-based machine configuration loader (host side).

Two-pass loading: device registry first, then machine spec resolution.
Raises MachineLoadError with specific file and field names on any validation failure.

PORT-LIBRARY-NOTE: this file's `yaml.safe_load()` -> `dict[str, Any]` ->
  hand-rolled isinstance/.get() validation into typed dataclasses (MachineSpec
  et al.) used to be the largest source of `Any` in this codebase (same
  pattern, at smaller scale, still applies to host/app_config.py and
  host/romdb.py). RESOLVED for this file (machine-loader "YAML-to-dataclass
  boundary is statically typed"): every raw YAML mapping this
  file validates is now typed via `TypedDict` (`RomEntryYaml`,
  `DeviceEntryYaml`, `MachineEntryYaml`, etc.) with `TypeGuard`-returning
  `_is_<thing>_shape` narrowing functions, so a field read off an
  already-validated mapping is checked against a known shape, not `Any`.
  This is a Python-side approximation, not a schema-validation library --
  the `TypeGuard` functions still hand-write the same runtime checks this
  file always performed (see design.md Decision 3); only the point where
  static typing starts moved earlier. Remaining `Any` in this file is
  deliberate: `_DeviceDef.raw`/`overrides` (arbitrary per-device passthrough
  content), and `secondary`/`primary`/`slots` (raw YAML keys before
  `_int_keys()` coercion narrows their values per-item).
Rust crate candidates: serde + serde_yaml (or saphyr) deserializing directly
  into the equivalent MachineSpec/AppConfig structs, replacing this hand-
  written validation layer with derive-macro-generated checks -- would need
  custom Deserialize impls to reproduce the exact error messages this file
  emits. The TypedDict shapes
  this file now declares are a reasonable 1:1 map to the equivalent serde
  structs, should a Rust port be undertaken.
C++ library candidates: no single dominant equivalent -- yaml-cpp + manual
  validation (closest to today's Python shape), or a schema-validated
  approach via nlohmann/json-style patterns if the config format were
  migrated to JSON at port time.
"""
from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, TypedDict, TypeGuard, TypeVar, cast

if TYPE_CHECKING:
    from msx.core_api import CoreApi

import yaml

import host.romdb as romdb
from host.media import read_disk_medium
from msx.boundary import (
    ASCII8_SRAM2_SIZE,
    ASCII8_SRAM8_SIZE,
    ASCII16_SRAM2_SIZE,
    ASCII16_SRAM8_SIZE,
    FMPAC_SRAM_SIZE,
    GAME_MASTER2_SRAM_SIZE,
    HALNOTE_SRAM_SIZE,
    KOEI_SRAM32_SIZE,
    RTC_CMOS_SIZE,
    RTC_DEFAULT_START,
    S1985_RAM_SIZE,
    DiskMount,
    KeyboardLayout,
    MachineConfig,
    MediaId,
    MediaImage,
    RomImage,
    RtcTime,
    VideoStandard,
    slot_sram_id,
    subslot_sram_id,
)

# The closed vocabularies are defined once, in the core's document parser,
# which enforces them too; the YAML loader checks the authored files against
# the same sets.
from msx.machine_config import (
    EXTENSION_DEVICES,
    EXTENSION_DEVICES_REQUIRING_ROM,
    FDC_CONNECTION_STYLES,
    FDC_CONTROLLERS,
    FDC_PAIRS,
    IO_DEVICES,
    IO_DEVICES_REQUIRING_ROM,
    MAPPER_NAMES,
    SUBSLOT_DEVICES,
    SUBSLOT_DEVICES_REQUIRING_ROM,
    SUBSLOT_DEVICES_REQUIRING_SIZE,
    encode_machine_config,
    parse_machine_config,
)
from msx.machine_loader import create_machine
from msx.machine_spec import (
    AUDIO_LOWPASS_HZ_MAX,
    AUDIO_LOWPASS_HZ_MIN,
    CARTRIDGE_GAIN_DB_RANGE,
    CARTRIDGE_GAIN_UNITY,
    PSG_VOLUME_MAX,
    PSG_VOLUME_TABLE_AY8910,
    AnyExtensionOverlay,
    ExpandedExtensionOverlay,
    ExpandedSubslotDevice,
    ExtensionOverlay,
    FdcDef,
    MachineLoadError,
    MachineSpec,
    MapperPortForm,
    PpiControlRead,
    PrinterPortForm,
    PsgKeyboardLayout,
    PsgPin67Read,
    PsgReadBack,
    RomEntry,
    RtcReadBack,
    Slot0RamEntry,
)

# The SRAM size of each cartridge mapper with battery-backed SRAM: the host
# reads and writes the save file at this size.
_SRAM_SIZES: dict[str, int] = {
    "ASCII8SRAM2": ASCII8_SRAM2_SIZE,
    "ASCII8SRAM8": ASCII8_SRAM8_SIZE,
    "ASCII16SRAM2": ASCII16_SRAM2_SIZE,
    "ASCII16SRAM8": ASCII16_SRAM8_SIZE,
    "KoeiSRAM32": KOEI_SRAM32_SIZE,
    "GameMaster2": GAME_MASTER2_SRAM_SIZE,
}

# The MSX2 secondary slot register selects each page's sub-slot via a 2-bit
# field (bits 7:6/5:4/3:2/1:0 select the sub-slot for pages 3/2/1/0
# respectively; the slot 3 sub-slot dispatch extracts it as
# `(sub_slot_reg >> (page * 2)) & 0x03`, matching msx/memory.py's own
# `& 0x03` masks). A 2-bit field can only ever hold 0-3 -- this is not a
# bound the loader is free to pick independently of that register layout.
_MAX_SUB_SLOT_INDEX = 3


def _resolve_mapper_type(mapper: str, cartridge: bytes | None) -> str:
    """Resolve "auto" through the ROM database; any other name passes through."""
    if mapper != "auto":
        return mapper
    if cartridge is None:
        return "Mirrored"
    found = romdb.lookup(cartridge)
    if found is None:
        print("warning: cartridge not found in ROM database, using Mirrored mapper",
              file=sys.stderr)
        return "Mirrored"
    if found not in MAPPER_NAMES:
        print(f"warning: unsupported mapper type {found!r} from ROM database, "
              "using Mirrored mapper", file=sys.stderr)
        return "Mirrored"
    return found


@dataclass
class _DeviceDef:
    implemented: bool
    raw: dict[str, Any]


# RAM sizes a machine YAML may leave out.
_DEFAULT_MSX1_RAM_KB = 32
_DEFAULT_RAM_MAPPER_KB = 128
_DEFAULT_FLAT_RAM_KB = 64


@dataclass
class _Slot3Msx2:
    """Resolved MSX2 slot 3 layout (named to avoid a positional tuple)."""
    sub_rom: RomEntry | None = None
    sub_rom_subslot: int = 0
    has_ram_mapper: bool = False
    ram_mapper_size_kb: int = _DEFAULT_RAM_MAPPER_KB
    ram_mapper_subslot: int | None = None
    flat_ram_subslot: int | None = None
    flat_ram_size_kb: int = _DEFAULT_FLAT_RAM_KB
    fdc: FdcDef | None = None
    fdc_subslot: int = 0



class RomEntryYaml(TypedDict, total=False):
    file: str
    size_kb: int
    pages: list[int]
    sha1: str


def _is_rom_entry_shape(data: object) -> TypeGuard[RomEntryYaml]:
    """True if `data` is a dict (rom: block shape). `file`'s presence is
    still checked by `_parse_rom_entry` itself, not guaranteed here -- this
    file's parsers check each field inline where they read it."""
    return isinstance(data, dict)


class DeviceEntryYaml(TypedDict, total=False):
    id: str
    type: str
    implemented: bool


def _is_device_entry_shape(data: object) -> TypeGuard[DeviceEntryYaml]:
    """True if `data` is a dict (device YAML top-level shape). `id`/`type`
    presence are still checked by `load_device_registry` itself, not
    guaranteed here -- see design.md Decision 2."""
    return isinstance(data, dict)


class RamEntryYaml(TypedDict, total=False):
    size_kb: int
    pages: list[int]


def _is_ram_entry_shape(data: object) -> TypeGuard[RamEntryYaml]:
    """True if `data` is a dict (ram: block shape, slot 0 content-list item only)."""
    return isinstance(data, dict)


class ContentItemYaml(TypedDict, total=False):
    rom: RomEntryYaml
    ram: RamEntryYaml


def _is_content_item_shape(data: object) -> TypeGuard[ContentItemYaml]:
    """True if `data` is a dict (slot content-list item shape)."""
    return isinstance(data, dict)


class Slot0Yaml(TypedDict, total=False):
    content: list[ContentItemYaml]


def _is_slot0_shape(data: object) -> TypeGuard[Slot0Yaml]:
    """True if `data` is a dict (slot 0 block shape)."""
    return isinstance(data, dict)


class Slot3Msx1Yaml(TypedDict, total=False):
    size_kb: int


class FdcYaml(TypedDict, total=False):
    rom: RomEntryYaml
    controller: str
    connection_style: str
    drives: int


def _is_fdc_shape(data: object) -> TypeGuard[FdcYaml]:
    """True if `data` is a dict (fdc: block shape). `rom`'s presence is
    still checked by `_parse_fdc` itself, not guaranteed here."""
    return isinstance(data, dict)


class SubSlotYaml(TypedDict, total=False):
    content: list[ContentItemYaml]
    mapper: str
    type: str
    size_kb: int
    fdc: FdcYaml


def _is_sub_slot_shape(data: object) -> TypeGuard[SubSlotYaml]:
    """True if `data` is a dict (MSX2 slot 3 sub-slot block shape)."""
    return isinstance(data, dict)


class Slot3Msx2Yaml(TypedDict, total=False):
    expanded: bool
    mapper: str
    size_kb: int
    # Raw YAML keys (int-or-str) pre-_int_keys() coercion -- narrowed to
    # dict[int, SubSlotYaml] per-item after coercion (design.md Decision 4).
    secondary: dict[Any, Any]


class BuiltinDeviceEntryYaml(TypedDict, total=False):
    ref: str
    # Arbitrary per-device override content (e.g. {"keyboard_type": "jp"}) --
    # not a good TypedDict candidate, same reasoning as _DeviceDef.raw
    # (design.md Decision 5).
    overrides: dict[str, Any]


def _is_builtin_device_entry_shape(data: object) -> TypeGuard[BuiltinDeviceEntryYaml]:
    """True if `data` is a dict (builtin_devices list-item shape)."""
    return isinstance(data, dict)


class CpuBlockYaml(TypedDict, total=False):
    m1_wait_states: int


class SramYaml(TypedDict, total=False):
    save_file: str


def _is_sram_shape(data: object) -> TypeGuard[SramYaml]:
    """True if `data` is a dict (sram: block shape)."""
    return isinstance(data, dict)


class ExpandedDeviceYaml(TypedDict, total=False):
    """One `device`/`rom`/`sram` declaration -- the shape shared by an
    expanded extension overlay's per-sub-slot entry, its own `io_device`
    entry, and a machine YAML's own top-level `io_device` key (all three
    resolved through `_parse_expanded_device`, just against different
    known-device sets). Deliberately its own type, not folded into
    ExtensionOverlayYaml below: that type is the raw overlay *file*
    (schema_version/id/slot/rom_base/shape plus either this shape at its
    own top level, for a flat overlay, or `subslots`/`io_device` entries
    of this shape, for an expanded one) -- a sub-slot or io_device entry
    never legally carries schema_version/id/slot/shape itself."""
    device: str
    rom: RomEntryYaml
    sram: SramYaml
    size_kb: int


def _is_expanded_device_shape(data: object) -> TypeGuard[ExpandedDeviceYaml]:
    """True if `data` is a dict (a sub-slot or io_device entry's shape).
    `device`'s presence is still checked by `_parse_expanded_device`
    itself, not guaranteed here (design.md Decision 2)."""
    return isinstance(data, dict)


class MachineEntryYaml(TypedDict, total=False):
    schema_version: int
    id: str
    generation: str
    name: str
    rom_base: str
    video_standard: str
    cpu: CpuBlockYaml
    # Raw YAML keys (int-or-str) pre-_int_keys() coercion under
    # slots["primary"] -- narrowed per-item to Slot0Yaml/Slot3Msx1Yaml/
    # Slot3Msx2Yaml after coercion (design.md Decision 4).
    slots: dict[str, Any]
    builtin_devices: list[BuiltinDeviceEntryYaml]
    # Optional slot-independent global I/O device built into this machine
    # (e.g. a Kanji font ROM) -- same shape as an extension overlay's own
    # io_device entry, ExpandedDeviceYaml (defined above), reused rather
    # than duplicated.
    io_device: ExpandedDeviceYaml


def _is_machine_entry_shape(data: object) -> TypeGuard[MachineEntryYaml]:
    """True if `data` is a dict (machine YAML top-level shape). Individual
    required fields (schema_version/id/generation) are still checked by
    `load_machine_spec` itself, not guaranteed here (design.md Decision 2)."""
    return isinstance(data, dict)


class ExtensionOverlayYaml(TypedDict, total=False):
    """The raw top-level shape of config/extensions/<id>.yaml, before
    `shape` has been read to dispatch to the flat or expanded parse path
    -- so it carries both shapes' fields as optional (`device`/`rom`/
    `sram` for the flat case; `subslots`/`io_device` for the expanded
    one), rather than being two separate discriminated types. Each
    `subslots`/`io_device` entry is the narrower ExpandedDeviceYaml, not
    this type recursively -- a sub-slot or io_device entry can never
    itself carry schema_version/id/slot/shape or nest another level of
    subslots/io_device."""
    schema_version: int
    id: str
    device: str
    slot: int
    rom_base: str
    rom: RomEntryYaml
    sram: SramYaml
    # size_kb is a size-configured sub-slot device's (e.g. ram_mapper)
    # ExpandedDeviceYaml field, not a flat-overlay top-level one -- present
    # here only so the top-level dict stays structurally assignable where
    # _parse_expanded_device's ExpandedDeviceYaml parameter is expected (see
    # this type's own docstring: it carries both shapes' fields as optional).
    size_kb: int
    # Expanded-shape-only fields (see cart-extension-overlay's "Extension
    # overlay shape: flat vs expanded" Requirement). `shape` defaults to
    # "flat" when omitted, so every existing flat overlay YAML needs no
    # change. `subslots`' raw keys are pre-_int_keys()-coercion (same
    # convention this module's docstring documents for `secondary`/
    # `primary`/`slots`).
    shape: str
    subslots: dict[Any, ExpandedDeviceYaml]
    io_device: ExpandedDeviceYaml


def _is_extension_overlay_shape(data: object) -> TypeGuard[ExtensionOverlayYaml]:
    """True if `data` is a dict (config/extensions/<id>.yaml top-level shape).
    Individual required fields are still checked by `load_extension_overlay`
    itself, not guaranteed here (design.md Decision 2)."""
    return isinstance(data, dict)


# ---------------------------------------------------------------------------
# Pass 1: device registry
# ---------------------------------------------------------------------------

def load_device_registry(config_dir: Path) -> dict[str, _DeviceDef]:
    """Load all *.yaml files from config_dir/devices/ into a registry keyed by id.

    Args:
        config_dir: Path to the config/ directory (parent of devices/).

    Returns:
        Dict mapping device id to _DeviceDef.

    Raises:
        MachineLoadError: If any device file is missing required fields or
            has an id that does not match its filename stem.
    """
    devices_dir = config_dir / "devices"
    registry: dict[str, _DeviceDef] = {}
    if not devices_dir.exists():
        return registry
    for path in sorted(devices_dir.glob("*.yaml")):
        with path.open(encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
        if not _is_device_entry_shape(raw):
            raise MachineLoadError(f"{path}: expected a YAML mapping at top level")
        dev_id = raw.get("id")
        if not dev_id:
            raise MachineLoadError(f"{path}: missing required field 'id'")
        if dev_id != path.stem:
            raise MachineLoadError(
                f"{path}: 'id' field {dev_id!r} does not match filename stem {path.stem!r}"
            )
        dev_type = raw.get("type")
        if not dev_type:
            raise MachineLoadError(f"{path}: missing required field 'type'")
        implemented = bool(raw.get("implemented", True))
        # _DeviceDef.raw stays dict[str, Any] (arbitrary passthrough fields
        # beyond DeviceEntryYaml's known keys, e.g. keyboard_type/io_ports --
        # design.md Decision 5); TypedDict is a plain dict at runtime, so this
        # cast is a widening, not a type mismatch.
        registry[str(dev_id)] = _DeviceDef(implemented=implemented, raw=cast(dict[str, Any], raw))
    return registry


# ---------------------------------------------------------------------------
# Slot parsers
# ---------------------------------------------------------------------------

def _parse_rom_entry(entry: RomEntryYaml, context: str) -> RomEntry:
    """Parse a `rom: {file, size_kb, pages, sha1}` block into a RomEntry.

    This is the one shared slot-resident-device ROM schema in the loader: it
    parses every `rom:` block in the codebase, with the same shape and the
    same validation, regardless of where that ROM lives — slot 0 main/logo
    ROM and the MSX2 slot 3 sub ROM (_parse_slot0, _parse_slot3_msx2), the
    FDC's DISK ROM (_parse_fdc), and an extension overlay's ROM
    (load_extension_overlay). A new ROM-bearing device added to the loader
    should reuse this rather than hand-rolling another parser.
    """
    file = entry.get("file")
    if not file:
        raise MachineLoadError(f"{context}: ROM entry missing required field 'file'")
    size_kb = entry.get("size_kb", 0)
    pages_raw = entry.get("pages", [])
    pages: list[int] = [int(p) for p in pages_raw]
    sha1 = entry.get("sha1") or None
    return RomEntry(file=str(file), size_kb=size_kb, pages=pages, sha1=sha1)


def _coerce_int_key(key: Any) -> int | None:
    try:
        return int(key)
    except (TypeError, ValueError):
        return None


def _int_keys(slot_map: dict[Any, Any]) -> dict[int, Any]:
    """Coerce slot-map keys to int so string/JSON keys (e.g. "0") resolve via .get(0)."""
    out: dict[int, Any] = {}
    for key, value in slot_map.items():
        int_key = _coerce_int_key(key)
        if int_key is not None:
            out[int_key] = value
    return out


def _parse_slot0(
    slot0: Slot0Yaml, machine_id: str
) -> tuple[RomEntry | None, RomEntry | None, Slot0RamEntry | None]:
    """Extract main ROM (pages [0,1]), optional logo ROM (page [2]), and an
    optional flat RAM region (e.g. Sony HB-10's 16 KB page 3) from slot 0's
    content list. RAM coexists with the ROM entries."""
    main_rom: RomEntry | None = None
    logo_rom: RomEntry | None = None
    ram_entry: Slot0RamEntry | None = None
    context = f"machine '{machine_id}' slot 0"
    for item in slot0.get("content", []):
        if not _is_content_item_shape(item):
            continue
        rom_data = item.get("rom")
        if _is_rom_entry_shape(rom_data):
            entry = _parse_rom_entry(rom_data, context)
            if 0 in entry.pages or 1 in entry.pages:
                main_rom = entry
            elif 2 in entry.pages:
                logo_rom = entry
            continue
        ram_data = item.get("ram")
        if _is_ram_entry_shape(ram_data):
            if ram_entry is not None:
                raise MachineLoadError(f"{context}: at most one 'ram' content item is supported")
            pages = [int(p) for p in ram_data.get("pages", [])]
            if len(pages) != 1:
                raise MachineLoadError(
                    f"{context}: 'ram' content item must declare exactly one page, "
                    f"got {pages!r}"
                )
            if not 0 <= pages[0] <= 3:
                raise MachineLoadError(
                    f"{context}: 'ram' content item page must be 0-3, got {pages[0]}"
                )
            size_kb = int(ram_data.get("size_kb", 0))
            if size_kb != 16:
                raise MachineLoadError(
                    f"{context}: 'ram' content item must be 16 KB (one page), got {size_kb}"
                )
            ram_entry = Slot0RamEntry(size_kb=size_kb, page=pages[0])
    if ram_entry is not None and ram_entry.page == 2 and logo_rom is not None:
        raise MachineLoadError(f"{context}: page-2 'ram' conflicts with the page-2 ROM")
    return main_rom, logo_rom, ram_entry


def _parse_slot3_msx1(slot3: Slot3Msx1Yaml) -> int:
    """Return flat RAM size in KB for an MSX1 slot 3 declaration."""
    return int(slot3.get("size_kb", _DEFAULT_MSX1_RAM_KB))


def _parse_fdc(sub_val: SubSlotYaml, machine_id: str, sub_idx: int) -> FdcDef | None:
    """Resolve an optional `fdc:` block in the given MSX2 slot 3 sub-slot.

    Raises:
        MachineLoadError: On a missing DISK ROM entry, or an unsupported
            controller type or connection style.
    """
    fdc_raw = sub_val.get("fdc")
    if not _is_fdc_shape(fdc_raw):
        return None
    context = f"machine '{machine_id}' slot 3 sub-slot {sub_idx} fdc"
    rom_data = fdc_raw.get("rom")
    if not _is_rom_entry_shape(rom_data):
        raise MachineLoadError(f"{context}: missing required 'rom' entry")
    disk_rom_entry = _parse_rom_entry(rom_data, context)
    controller = str(fdc_raw.get("controller", "wd2793")).lower()
    if controller not in FDC_CONTROLLERS:
        raise MachineLoadError(
            f"{context}: unsupported controller {controller!r} "
            f"(supported: {sorted(FDC_CONTROLLERS)})"
        )
    style = str(fdc_raw.get("connection_style", "sony")).lower()
    if style not in FDC_CONNECTION_STYLES:
        raise MachineLoadError(
            f"{context}: unsupported connection_style {style!r} "
            f"(supported: {sorted(FDC_CONNECTION_STYLES)})"
        )
    if (controller, style) not in FDC_PAIRS:
        raise MachineLoadError(
            f"{context}: controller {controller!r} does not support "
            f"connection_style {style!r} "
            f"(supported pairs: {sorted(FDC_PAIRS)})"
        )
    drives = int(fdc_raw.get("drives", 1))
    if drives <= 0:
        raise MachineLoadError(f"{context}: drives must be positive, got {drives}")
    return FdcDef(
        disk_rom_entry=disk_rom_entry,
        controller=controller,
        connection_style=style,
        drives=drives,
    )


def _check_subslot_index(context: str, label: str, value: int) -> None:
    if not (0 <= value <= _MAX_SUB_SLOT_INDEX):
        raise MachineLoadError(
            f"{context}: {label} sub-slot {value} out of range "
            f"(must be 0-{_MAX_SUB_SLOT_INDEX})"
        )


def _check_ram_mapper_size_kb(context: str, size_kb: int) -> None:
    if size_kb <= 0 or size_kb % 16 != 0:
        raise MachineLoadError(
            f"{context}: RAM mapper size_kb must be a positive multiple of 16, got {size_kb}"
        )


def _parse_slot3_msx2(slot3: Slot3Msx2Yaml, machine_id: str) -> _Slot3Msx2:
    """Resolve an MSX2 slot 3 declaration into a _Slot3Msx2.

    A sub-slot declaring `type: ram` without `mapper: standard` is a flat
    (non-mapper) RAM (e.g. HB-F1XD's 64 KB in sub-slot 3); a `mapper: standard`
    sub-slot sets has_ram_mapper as before. The SUB ROM and an `fdc:` block are
    each resolved from whichever sub-slot declares them -- scanned in
    ascending sub-slot order, first match wins -- independently of each other,
    so a machine MAY place them in the same sub-slot (every machine predating
    this generalisation does, and still resolves to sub-slot 0 for both,
    unchanged) or in different sub-slots (e.g. FS-A1F's real hardware layout).

    Raises:
        MachineLoadError: If a declared sub-slot role's index falls outside
            0-_MAX_SUB_SLOT_INDEX, or if a mapper: standard sub-slot and a
            flat (non-mapper) RAM sub-slot are both declared -- these are
            mutually exclusive MSX2 slot 3 RAM strategies (see
            Memory.__post_init__'s corresponding construction-time check) --
            or if the flat RAM or the RAM mapper shares its sub-slot with
            the SUB ROM or the fdc.
    """
    result = _Slot3Msx2()
    if slot3.get("expanded"):
        secondary: dict[int, Any] = _int_keys(slot3.get("secondary", {}))
        for sub_idx in sorted(secondary):
            sub_val = secondary[sub_idx]
            if not _is_sub_slot_shape(sub_val):
                continue
            if result.sub_rom is None:
                for item in sub_val.get("content", []):
                    if not _is_content_item_shape(item):
                        continue
                    rom_data = item.get("rom")
                    if _is_rom_entry_shape(rom_data):
                        result.sub_rom = _parse_rom_entry(
                            rom_data, f"machine '{machine_id}' slot 3 sub-slot {sub_idx}"
                        )
                        result.sub_rom_subslot = sub_idx
                        break
            if result.fdc is None:
                fdc = _parse_fdc(sub_val, machine_id, sub_idx)
                if fdc is not None:
                    result.fdc = fdc
                    result.fdc_subslot = sub_idx
            if sub_val.get("mapper") == "standard":
                result.has_ram_mapper = True
                result.ram_mapper_subslot = sub_idx
                result.ram_mapper_size_kb = int(sub_val.get("size_kb", _DEFAULT_RAM_MAPPER_KB))
                _check_ram_mapper_size_kb(
                    f"machine '{machine_id}' slot 3 sub-slot {sub_idx}",
                    result.ram_mapper_size_kb,
                )
            elif sub_val.get("type") == "ram":
                result.flat_ram_subslot = sub_idx
                result.flat_ram_size_kb = int(sub_val.get("size_kb", _DEFAULT_FLAT_RAM_KB))
    elif slot3.get("mapper") == "standard":
        result.has_ram_mapper = True
        result.ram_mapper_size_kb = int(slot3.get("size_kb", _DEFAULT_RAM_MAPPER_KB))
        _check_ram_mapper_size_kb(f"machine '{machine_id}' slot 3", result.ram_mapper_size_kb)

    _validate_slot3(f"machine '{machine_id}' slot 3", result)
    return result


def _validate_slot3(context: str, result: _Slot3Msx2) -> None:
    """Enforce sub-slot index bounds and MSX2 slot 3's mutual-exclusivity
    rules on an already-parsed _Slot3Msx2: RAM mapper vs. flat RAM, and flat
    RAM vs. SUB ROM/fdc sharing the same sub-slot.

    Raises:
        MachineLoadError: on any violation -- see _parse_slot3_msx2's
            docstring for the rules this enforces.
    """
    if result.sub_rom is not None:
        _check_subslot_index(context, "SUB ROM", result.sub_rom_subslot)
    if result.fdc is not None:
        _check_subslot_index(context, "fdc", result.fdc_subslot)
    if result.flat_ram_subslot is not None:
        _check_subslot_index(context, "flat RAM", result.flat_ram_subslot)
    if result.ram_mapper_subslot is not None:
        _check_subslot_index(context, "RAM mapper", result.ram_mapper_subslot)
    sub_rom_subslot = result.sub_rom_subslot if result.sub_rom is not None else None
    fdc_subslot = result.fdc_subslot if result.fdc is not None else None
    if result.has_ram_mapper and result.flat_ram_subslot is not None:
        raise MachineLoadError(
            f"{context}: RAM mapper and flat RAM sub-slot {result.flat_ram_subslot} "
            "declared simultaneously -- these are mutually exclusive MSX2 slot 3 "
            "RAM strategies (Memory cannot host both at once)"
        )
    for ram_name, ram_subslot in (
        ("flat RAM", result.flat_ram_subslot),
        ("RAM mapper", result.ram_mapper_subslot),
    ):
        _reject_shared_subslot(context, ram_name, ram_subslot, "SUB ROM", sub_rom_subslot)
        _reject_shared_subslot(context, ram_name, ram_subslot, "fdc", fdc_subslot)


def _reject_shared_subslot(
    context: str, ram_name: str, ram_subslot: int | None,
    other_name: str, other_subslot: int | None,
) -> None:
    """Reject RAM (flat RAM or RAM mapper) declared in the same slot 3
    sub-slot as the SUB ROM or the fdc. None means not declared."""
    if ram_subslot is None or other_subslot is None or ram_subslot != other_subslot:
        return
    if other_name == "SUB ROM":
        reason = (
            "Memory's write path has no SUB-ROM guard, so a write to that page "
            f"would silently land in the {ram_name}"
        )
    else:
        reason = f"the {ram_name} would answer in the FDC sub-slot's other pages"
    raise MachineLoadError(
        f"{context}: {ram_name} and {other_name} both declared in sub-slot "
        f"{ram_subslot} -- {reason}"
    )


# ---------------------------------------------------------------------------
# Pass 2: machine spec
# ---------------------------------------------------------------------------

class _BuiltinDevices(NamedTuple):
    has_v9938: bool
    has_rtc: bool
    keyboard_type: KeyboardLayout
    ppi_control_read: PpiControlRead
    printer_port: PrinterPortForm
    cassette_port: bool
    mapper_io: MapperPortForm
    psg_read_back: PsgReadBack
    psg_pin67_read: PsgPin67Read
    psg_keyboard_layout: PsgKeyboardLayout
    rtc_read_back: RtcReadBack
    has_s1985_switched_io: bool
    io_ports: dict[str, tuple[int, int]]
    psg_volume_table: tuple[int, ...]


def _device_option(dev: _DeviceDef, overrides: object, key: str, default: object) -> object:
    """A device option: the device YAML's value, or the machine's override."""
    if isinstance(overrides, dict) and key in overrides:
        return overrides[key]
    return dev.raw.get(key, default)


def _parse_ppi8255(
    dev: _DeviceDef, entry: BuiltinDeviceEntryYaml, machine_path: Path
) -> tuple[KeyboardLayout, PpiControlRead]:
    """The keyboard layout and control-port read mode of a ppi8255 entry."""
    overrides = entry.get("overrides")
    kt = str(_device_option(dev, overrides, "keyboard_type", "int")).lower()
    if kt not in ("int", "jp"):
        raise MachineLoadError(
            f"{machine_path}: ppi8255 keyboard_type must be 'int' or 'jp', got {kt!r}"
        )
    if "control_readback" in dev.raw or (
        isinstance(overrides, dict) and "control_readback" in overrides
    ):
        raise MachineLoadError(
            f"{machine_path}: ppi8255 control_readback was replaced by "
            "control_read (control, open_bus or bus_latch)"
        )
    cr = _device_option(dev, overrides, "control_read", PpiControlRead.CONTROL.value)
    valid = [m.value for m in PpiControlRead]
    if cr not in valid:
        raise MachineLoadError(
            f"{machine_path}: ppi8255 control_read must be one of {valid}, got {cr!r}"
        )
    return KeyboardLayout.from_spelling(kt), PpiControlRead(str(cr))


_FormT = TypeVar("_FormT", bound=Enum)


def _parse_form_option(
    dev: _DeviceDef, entry: BuiltinDeviceEntryYaml, machine_path: Path,
    device: str, key: str, form_type: type[_FormT], default: _FormT, other: _FormT,
) -> _FormT:
    """A two-valued device option (printer_port and mapper_io `form`,
    psg_ay8910 and rtc_rp5c01 `read_back`, psg_ay8910 `pin67_read` and
    `keyboard_layout`):
    `default` when absent, else `default` or `other`."""
    form = _device_option(dev, entry.get("overrides"), key, default.value)
    if form != default.value and form != other.value:
        raise MachineLoadError(
            f"{machine_path}: {device} {key} must be '{default.value}' or "
            f"'{other.value}', got {form!r}"
        )
    return form_type(str(form))


# The psg_ay8910 volume_db option (machine-loader "A machine declares its PSG
# volume table"): the level of volumes 1 to 15 in dB to volume 15.
_PSG_VOLUME_DB_MIN = -80


def _parse_psg_volume_db(
    dev: _DeviceDef, entry: BuiltinDeviceEntryYaml, machine_path: Path
) -> tuple[int, ...]:
    """The PSG amplitude table from the volume_db option: level 0 is 0,
    level n is round(PSG_VOLUME_MAX * 10^(dB / 20)). Without the option, the
    AY-3-8910 table."""
    raw = _device_option(dev, entry.get("overrides"), "volume_db", None)
    if raw is None:
        return PSG_VOLUME_TABLE_AY8910
    where = f"{machine_path}: psg_ay8910 volume_db"
    if not isinstance(raw, list) or len(raw) != 15:
        raise MachineLoadError(f"{where}: expected a list of 15 numbers (volumes 1 to 15)")
    table = [0]
    previous = float(_PSG_VOLUME_DB_MIN)
    for level, value in enumerate(raw, start=1):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not (
            _PSG_VOLUME_DB_MIN <= value <= 0
        ):
            raise MachineLoadError(
                f"{where}: volume {level} {value!r}: expected a number from "
                f"{_PSG_VOLUME_DB_MIN} to 0"
            )
        if value < previous:
            raise MachineLoadError(f"{where}: volume {level} is below volume {level - 1}")
        previous = float(value)
        table.append(round(PSG_VOLUME_MAX * 10 ** (value / 20)))
    if raw[14] != 0:
        raise MachineLoadError(f"{where}: volume 15 must be 0 dB, got {raw[14]!r}")
    return tuple(table)


# Range of the machine YAML's audio block (machine-loader "A machine
# declares its audio output levels").
_AUDIO_KEYS = frozenset({"cartridge_gain_db", "lowpass_hz"})


def _parse_audio(raw: object, machine_path: Path) -> tuple[int, int]:
    """The machine's cartridge sound gain (Q8, 256 = unity) and output
    low-pass cutoff (Hz) from its optional audio block."""
    if raw is None:
        return CARTRIDGE_GAIN_UNITY, AUDIO_LOWPASS_HZ_MAX
    if not isinstance(raw, dict):
        raise MachineLoadError(f"{machine_path}: audio: expected a YAML mapping")
    unknown = sorted(str(key) for key in raw if key not in _AUDIO_KEYS)
    if unknown:
        raise MachineLoadError(f"{machine_path}: audio: unknown key {unknown[0]!r}")
    gain_db = raw.get("cartridge_gain_db", 0)
    if isinstance(gain_db, bool) or not isinstance(gain_db, (int, float)) or not (
        -CARTRIDGE_GAIN_DB_RANGE <= gain_db <= CARTRIDGE_GAIN_DB_RANGE
    ):
        raise MachineLoadError(
            f"{machine_path}: audio.cartridge_gain_db {gain_db!r}: expected a number "
            f"from -{CARTRIDGE_GAIN_DB_RANGE:g} to {CARTRIDGE_GAIN_DB_RANGE:g}"
        )
    lowpass_hz = raw.get("lowpass_hz", AUDIO_LOWPASS_HZ_MAX)
    if isinstance(lowpass_hz, bool) or not isinstance(lowpass_hz, int) or not (
        AUDIO_LOWPASS_HZ_MIN <= lowpass_hz <= AUDIO_LOWPASS_HZ_MAX
    ):
        raise MachineLoadError(
            f"{machine_path}: audio.lowpass_hz {lowpass_hz!r}: expected an integer "
            f"from {AUDIO_LOWPASS_HZ_MIN} to {AUDIO_LOWPASS_HZ_MAX}"
        )
    return round(CARTRIDGE_GAIN_UNITY * 10 ** (gain_db / 20)), lowpass_hz


def _parse_builtin_devices(
    raw: MachineEntryYaml,
    device_registry: dict[str, _DeviceDef],
    machine_path: Path,
) -> _BuiltinDevices:
    """Resolve the `builtin_devices` list against the device registry."""
    has_v9938 = False
    has_rtc = False
    keyboard_type = KeyboardLayout.INTERNATIONAL
    ppi_control_read = PpiControlRead.CONTROL
    printer_port = PrinterPortForm.NONE
    cassette_port = False
    mapper_io = MapperPortForm.PLAIN
    psg_read_back = PsgReadBack.YM2149
    psg_pin67_read = PsgPin67Read.PLAIN
    psg_keyboard_layout = PsgKeyboardLayout.JIS
    rtc_read_back = RtcReadBack.PLAIN
    has_s1985_switched_io = False
    device_io_ports: dict[str, tuple[int, int]] = {}
    psg_volume_table = PSG_VOLUME_TABLE_AY8910

    for entry in raw.get("builtin_devices", []):
        if not _is_builtin_device_entry_shape(entry):
            continue
        ref = entry.get("ref")
        if ref is None:
            continue
        ref_str = str(ref)
        if ref_str not in device_registry:
            raise MachineLoadError(
                f"{machine_path}: builtin_devices ref {ref_str!r} not found in device registry"
            )
        dev = device_registry[ref_str]
        if not dev.implemented:
            print(
                f"warning: device {ref_str!r} is not implemented, skipping",
                file=sys.stderr,
            )
            continue
        if ref_str == "vdp_v9938":
            has_v9938 = True
        elif ref_str == "rtc_rp5c01":
            has_rtc = True
            rtc_read_back = _parse_form_option(
                dev, entry, machine_path, "rtc_rp5c01", "read_back",
                RtcReadBack, RtcReadBack.PLAIN, RtcReadBack.S1985,
            )
        elif ref_str == "ppi8255":
            keyboard_type, ppi_control_read = _parse_ppi8255(dev, entry, machine_path)
        elif ref_str == "printer_port":
            printer_port = _parse_form_option(
                dev, entry, machine_path, "printer_port", "form",
                PrinterPortForm, PrinterPortForm.PLAIN, PrinterPortForm.S1985,
            )
        elif ref_str == "cassette_port":
            cassette_port = True
        elif ref_str == "s1985_switched_io":
            has_s1985_switched_io = True
        elif ref_str == "mapper_io":
            mapper_io = _parse_form_option(
                dev, entry, machine_path, "mapper_io", "form",
                MapperPortForm, MapperPortForm.PLAIN, MapperPortForm.S1985,
            )
        elif ref_str == "psg_ay8910":
            psg_read_back = _parse_form_option(
                dev, entry, machine_path, "psg_ay8910", "read_back",
                PsgReadBack, PsgReadBack.YM2149, PsgReadBack.AY8910,
            )
            psg_pin67_read = _parse_form_option(
                dev, entry, machine_path, "psg_ay8910", "pin67_read",
                PsgPin67Read, PsgPin67Read.PLAIN, PsgPin67Read.GATED,
            )
            psg_keyboard_layout = _parse_form_option(
                dev, entry, machine_path, "psg_ay8910", "keyboard_layout",
                PsgKeyboardLayout, PsgKeyboardLayout.JIS, PsgKeyboardLayout.FIFTY_ON,
            )
            psg_volume_table = _parse_psg_volume_db(dev, entry, machine_path)
        ports_raw: Any = dev.raw.get("io_ports")
        if isinstance(ports_raw, list) and len(ports_raw) >= 1:
            device_io_ports[ref_str] = (int(ports_raw[0]), int(ports_raw[-1]))

    return _BuiltinDevices(
        has_v9938, has_rtc, keyboard_type, ppi_control_read, printer_port, cassette_port,
        mapper_io, psg_read_back, psg_pin67_read, psg_keyboard_layout, rtc_read_back,
        has_s1985_switched_io, device_io_ports, psg_volume_table,
    )


def load_machine_spec(
    machine_id: str,
    config_dir: Path,
    device_registry: dict[str, _DeviceDef],
    project_root: Path,
) -> MachineSpec:
    """Load and validate a machine YAML by id.

    Args:
        machine_id: Stem of the YAML file in config_dir/machines/ (e.g. 'cbios_msx2').
        config_dir: Path to the config/ directory.
        device_registry: Pre-loaded registry from load_device_registry().
        project_root: Project root used to resolve rom_base relative paths.

    Returns:
        A MachineSpec with all ROM entries and device flags resolved.

    Raises:
        MachineLoadError: On missing file, bad schema_version, unresolved ref,
            missing slot 0 main ROM, or unknown generation.
    """
    machines_dir = config_dir / "machines"
    machine_path = machines_dir / f"{machine_id}.yaml"
    if not machine_path.exists():
        raise MachineLoadError(f"machine not found: {machine_path}")

    with machine_path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    if not _is_machine_entry_shape(raw):
        raise MachineLoadError(f"{machine_path}: expected a YAML mapping at top level")

    schema_version = raw.get("schema_version")
    if schema_version != 1:
        raise MachineLoadError(
            f"{machine_path}: unsupported schema_version {schema_version!r} (expected 1)"
        )

    m_id = raw.get("id")
    if m_id != machine_path.stem:
        raise MachineLoadError(
            f"{machine_path}: 'id' field {m_id!r} does not match filename stem "
            f"{machine_path.stem!r}"
        )

    generation = raw.get("generation")
    if generation not in ("msx1", "msx2"):
        raise MachineLoadError(
            f"{machine_path}: unsupported generation {generation!r} "
            f"(expected 'msx1' or 'msx2')"
        )

    name: str = str(raw.get("name", machine_id))
    rom_base: str = str(raw.get("rom_base", "roms/cbios"))
    rom_base_dir = project_root / rom_base

    video_standard_name = str(raw.get("video_standard", "ntsc")).lower()
    try:
        video_standard = VideoStandard.from_spelling(video_standard_name)
    except ValueError:
        expected: list[str] = []
        for member in VideoStandard:
            expected.append(repr(member.spelling))
        raise MachineLoadError(
            f"{machine_path}: unsupported video_standard {video_standard_name!r} "
            f"(expected one of {', '.join(expected)})"
        ) from None

    # CPU timing: extra T-states per M1 (opcode fetch). Absent → 0 (pure Z80).
    cpu_block: CpuBlockYaml = raw.get("cpu", {}) or {}
    m1_wait_states = int(cpu_block.get("m1_wait_states", 0))

    # --- Slot parsing ---
    slots = raw.get("slots", {})
    primary: dict[int, Any] = _int_keys(slots.get("primary", {}))

    slot0_raw = primary.get(0, {})
    slot0: Slot0Yaml = slot0_raw if _is_slot0_shape(slot0_raw) else {}
    main_rom_entry, logo_rom_entry, slot0_ram_entry = _parse_slot0(slot0, machine_id)
    if main_rom_entry is None:
        raise MachineLoadError(
            f"{machine_path}: slot 0 has no main ROM (content with pages [0] or [1])"
        )

    slot3: dict[str, Any] = primary.get(3, {})
    if not isinstance(slot3, dict):
        slot3 = {}

    ram_size_kb = _DEFAULT_MSX1_RAM_KB
    s3 = _Slot3Msx2()
    if generation == "msx2":
        # Same reasoning as the msx1 branch's cast below: slot3 is already
        # confirmed dict-shaped, shared with _parse_slot3_msx1's dict[str, Any].
        s3 = _parse_slot3_msx2(cast(Slot3Msx2Yaml, slot3), machine_id)
    else:
        # slot3 is already confirmed dict-shaped above; TypedDict is a plain
        # dict at runtime, so this is a widening/narrowing view of the same
        # object, not an unchecked cast (design.md Decision 2).
        ram_size_kb = _parse_slot3_msx1(cast(Slot3Msx1Yaml, slot3))

    # --- Builtin device resolution ---
    devices = _parse_builtin_devices(raw, device_registry, machine_path)

    # --- Machine-level global I/O device (e.g. a built-in Kanji font ROM) ---
    io_device_raw = raw.get("io_device")
    io_device: ExpandedSubslotDevice | None = None
    if io_device_raw is not None:
        if not _is_expanded_device_shape(io_device_raw):
            raise MachineLoadError(f"{machine_path}: io_device: expected a YAML mapping")
        io_device = _parse_expanded_device(
            io_device_raw, rom_base_dir, f"{machine_path}: io_device",
            IO_DEVICES, IO_DEVICES_REQUIRING_ROM,
        )

    cartridge_sound_gain, audio_lowpass_hz = _parse_audio(raw.get("audio"), machine_path)

    return MachineSpec(
        name=name,
        machine_id=machine_id,
        generation=str(generation),
        rom_base_dir=rom_base_dir,
        main_rom_entry=main_rom_entry,
        logo_rom_entry=logo_rom_entry,
        slot0_ram_entry=slot0_ram_entry,
        sub_rom_entry=s3.sub_rom,
        has_ram_mapper=s3.has_ram_mapper,
        ram_mapper_size_kb=s3.ram_mapper_size_kb,
        ram_size_kb=ram_size_kb,
        has_v9938=devices.has_v9938,
        has_rtc=devices.has_rtc,
        keyboard_type=devices.keyboard_type,
        ppi_control_read=devices.ppi_control_read,
        printer_port=devices.printer_port,
        cassette_port=devices.cassette_port,
        mapper_io=devices.mapper_io,
        psg_read_back=devices.psg_read_back,
        psg_pin67_read=devices.psg_pin67_read,
        psg_keyboard_layout=devices.psg_keyboard_layout,
        rtc_read_back=devices.rtc_read_back,
        has_s1985_switched_io=devices.has_s1985_switched_io,
        cartridge_sound_gain=cartridge_sound_gain,
        audio_lowpass_hz=audio_lowpass_hz,
        psg_volume_table=devices.psg_volume_table,
        device_io_ports=devices.io_ports,
        video_standard=video_standard,
        m1_wait_states=m1_wait_states,
        flat_ram_subslot=s3.flat_ram_subslot,
        flat_ram_size_kb=s3.flat_ram_size_kb,
        ram_mapper_subslot=s3.ram_mapper_subslot,
        sub_rom_subslot=s3.sub_rom_subslot,
        fdc=s3.fdc,
        fdc_subslot=s3.fdc_subslot,
        io_device=io_device,
    )


# ---------------------------------------------------------------------------
# Extension overlay (config/extensions/<id>.yaml)
# ---------------------------------------------------------------------------


def _parse_expanded_device(
    data: ExpandedDeviceYaml,
    rom_base_dir: Path,
    context: str,
    known_devices: frozenset[str],
    devices_requiring_rom: frozenset[str],
    devices_requiring_size: frozenset[str] = frozenset(),
) -> ExpandedSubslotDevice:
    """Parse one expanded-overlay device declaration (a sub-slot entry or
    the top-level io_device) -- resolved against its own known-device set
    rather than EXTENSION_DEVICES."""
    device = data.get("device")
    if not device:
        raise MachineLoadError(f"{context}: missing required field 'device'")
    if device not in known_devices:
        raise MachineLoadError(
            f"{context}: unrecognized 'device' {device!r} "
            f"(expected one of {sorted(known_devices)})"
        )
    if device in devices_requiring_size:
        size_kb = data.get("size_kb")
        if not isinstance(size_kb, int) or size_kb <= 0:
            raise MachineLoadError(f"{context}: device {device!r} requires a 'size_kb' entry")
        if device == "ram_mapper":
            _check_ram_mapper_size_kb(context, size_kb)
        return ExpandedSubslotDevice(device=str(device), size_kb=size_kb)
    rom_data = data.get("rom")
    if rom_data is None:
        if device in devices_requiring_rom:
            raise MachineLoadError(f"{context}: device {device!r} requires a 'rom' entry")
        return ExpandedSubslotDevice(device=str(device))
    if not _is_rom_entry_shape(rom_data):
        raise MachineLoadError(f"{context}: missing required 'rom' entry")
    rom_entry = _parse_rom_entry(rom_data, context)

    sram_data = data.get("sram")
    sram_save_path = Path(str(sram_data.get("save_file"))) \
        if _is_sram_shape(sram_data) and sram_data.get("save_file") else None

    return ExpandedSubslotDevice(
        device=str(device),
        rom_base_dir=rom_base_dir,
        rom_entry=rom_entry,
        sram_save_path=sram_save_path,
    )


def _parse_expanded_extension_overlay(
    raw: ExtensionOverlayYaml, path: Path, project_root: Path
) -> ExpandedExtensionOverlay:
    rom_base: str = str(raw.get("rom_base", ""))
    rom_base_dir = project_root / rom_base

    subslots_raw = raw.get("subslots")
    subslots_by_index: dict[int, Any] = {}
    if isinstance(subslots_raw, dict):
        subslots_by_index = _int_keys(cast("dict[Any, Any]", subslots_raw))
    if not subslots_by_index:
        raise MachineLoadError(f"{path}: expanded overlay missing required 'subslots' mapping")
    subslots: dict[int, ExpandedSubslotDevice] = {}
    for index, sub_data in subslots_by_index.items():
        _check_subslot_index(str(path), "extension", index)
        if not _is_expanded_device_shape(sub_data):
            raise MachineLoadError(f"{path}: subslot {index}: expected a YAML mapping")
        subslots[index] = _parse_expanded_device(
            sub_data, rom_base_dir, f"{path}: subslot {index}",
            SUBSLOT_DEVICES, SUBSLOT_DEVICES_REQUIRING_ROM,
            SUBSLOT_DEVICES_REQUIRING_SIZE,
        )

    ram_mapper_indices = [i for i, sub in subslots.items() if sub.device == "ram_mapper"]
    if len(ram_mapper_indices) > 1:
        raise MachineLoadError(
            f"{path}: at most one 'ram_mapper' sub-slot is allowed per overlay "
            f"(found it at sub-slots {sorted(ram_mapper_indices)}) -- two would both "
            "try to register the same standard memory-mapper I/O ports (0xFC-0xFF)"
        )

    io_device_raw = raw.get("io_device")
    io_device: ExpandedSubslotDevice | None = None
    if io_device_raw is not None:
        if not _is_expanded_device_shape(io_device_raw):
            raise MachineLoadError(f"{path}: io_device: expected a YAML mapping")
        io_device = _parse_expanded_device(
            io_device_raw, rom_base_dir, f"{path}: io_device",
            IO_DEVICES, IO_DEVICES_REQUIRING_ROM,
        )

    return ExpandedExtensionOverlay(subslots=subslots, io_device=io_device)


def load_extension_overlay(
    extension_id: str, config_dir: Path, project_root: Path
) -> AnyExtensionOverlay:
    """Load and validate an extension overlay fragment.

    Args:
        extension_id: The --extension value (one of VALID_EXTENSIONS, for
            example "fmpac" or "scc_plus"), also the YAML filename stem.
        config_dir: Path to the config/ directory.
        project_root: Project root used to resolve rom_base and the SRAM save
            path relative paths.

    Returns:
        A resolved ExtensionOverlay (flat shape) or ExpandedExtensionOverlay
        (expanded shape), ready for load_machine_config(extension_overlay1/2=...).

    Raises:
        MachineLoadError: On missing file, bad schema_version, an
            unsupported shape, missing or unrecognized 'device' field(s), a
            'device' that requires a 'rom' block but has none, or (when a
            'rom' block is present) a malformed 'rom' entry. For an expanded
            overlay: also a missing/empty 'subslots' mapping or an
            out-of-range sub-slot index.
    """
    path = config_dir / "extensions" / f"{extension_id}.yaml"
    if not path.exists():
        raise MachineLoadError(f"extension overlay not found: {path}")

    with path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    if not _is_extension_overlay_shape(raw):
        raise MachineLoadError(f"{path}: expected a YAML mapping at top level")

    schema_version = raw.get("schema_version")
    if schema_version != 1:
        raise MachineLoadError(
            f"{path}: unsupported schema_version {schema_version!r} (expected 1)"
        )

    # `slot:` documents which primary slot this overlay YAML's author
    # targeted/tested -- both slots 1 and 2 are supported placements now; it
    # does NOT itself route the overlay to a slot -- load_machine_config's
    # caller decides that via which of extension_overlay1/extension_overlay2
    # it passes the resolved overlay through as.
    slot = int(raw.get("slot", 2))
    if slot not in (1, 2):
        raise MachineLoadError(
            f"{path}: unsupported extension slot {slot!r} (must be 1 or 2)"
        )

    shape = raw.get("shape", "flat")
    if shape == "expanded":
        return _parse_expanded_extension_overlay(raw, path, project_root)
    if shape != "flat":
        raise MachineLoadError(
            f"{path}: unsupported extension shape {shape!r} (expected 'flat' or 'expanded')"
        )

    rom_base: str = str(raw.get("rom_base", ""))
    rom_base_dir = project_root / rom_base
    resolved = _parse_expanded_device(
        raw, rom_base_dir, f"extension overlay '{path}'",
        EXTENSION_DEVICES, EXTENSION_DEVICES_REQUIRING_ROM,
    )
    return ExtensionOverlay(
        device=resolved.device,
        rom_base_dir=resolved.rom_base_dir,
        rom_entry=resolved.rom_entry,
        sram_save_path=resolved.sram_save_path,
    )


def _load_rom(rom_base_dir: Path, filename: str, *, required: bool) -> bytes | None:
    """Load a ROM file, raising or warning based on the required flag.

    Args:
        rom_base_dir: Base directory for ROM files.
        filename: Filename relative to rom_base_dir.
        required: If True and the file is missing, raise MachineLoadError.
            If False and the file is missing, print a warning and return None.

    Returns:
        ROM bytes, or None if the file is missing and required is False.

    Raises:
        MachineLoadError: If required is True and the file does not exist.
    """
    path = rom_base_dir / filename
    if not path.exists():
        if required:
            raise MachineLoadError(f"ROM file not found: {path}")
        print(f"warning: optional ROM file not found, skipping: {path}", file=sys.stderr)
        return None
    return path.read_bytes()


def _load_sram_or_warn(path: Path, expected_size: int, label: str = "") -> bytearray | None:
    """Load a save file's SRAM bytes, or warn and start fresh if the size mismatches."""
    if not path.exists():
        return None
    raw = path.read_bytes()
    if len(raw) == expected_size:
        return bytearray(raw)
    print(
        f"warning: {label}SRAM file {path} has wrong size "
        f"({len(raw)} != {expected_size}), starting fresh",
        file=sys.stderr,
    )
    return None


def _load_device_rom(device: ExpandedSubslotDevice | ExtensionOverlay, label: str) -> bytes:
    """Load a resolved device's required ROM file. A device resolved from
    YAML (`_parse_expanded_device`/`load_extension_overlay`) always has both
    `rom_base_dir` and `rom_entry` when it needs a ROM; one without them --
    e.g. parsed back from a MachineConfig document, which holds no host path
    -- is a MachineLoadError naming `label`."""
    if device.rom_base_dir is None or device.rom_entry is None:
        raise MachineLoadError(f"{label}: no ROM file to read (rom_base_dir or rom unresolved)")
    rom = _load_rom(device.rom_base_dir, device.rom_entry.file, required=True)
    assert rom is not None
    return rom


# ---------------------------------------------------------------------------
# MachineConfig: every file the machine needs, read into bytes
# ---------------------------------------------------------------------------

def _cartridge_sram_path(cartridge: bytes) -> Path:
    sha1 = hashlib.sha1(cartridge, usedforsecurity=False).hexdigest()
    return Path("saves") / "sram" / f"{sha1}.sram"


@dataclass
class LoadedMachineConfig:
    """The MachineConfig load_machine_config() produces (`config`), plus host data that
    never reaches the core: the file each battery-backed medium is persisted
    in (see sram_paths) and the file of each disk in `disks`, by drive index
    (the initial contents of the run's host.media.DiskFiles table). create_machine() takes
    `config`."""

    config: MachineConfig
    sram_files: dict[int, Path] = field(default_factory=dict)
    disk_files: dict[int, Path] = field(default_factory=dict)


def sram_paths(config: LoadedMachineConfig) -> dict[int, Path]:
    """The file each battery-backed medium of `config` is persisted in, by
    media id: an SRAM cartridge's `saves/sram/<sha1>.sram`, an extension's
    own `sram:` file, an RTC machine's `saves/sram/rtc_<machine_id>.sram`,
    and an S1985 machine's `saves/sram/s1985_<machine_id>.sram`."""
    return dict(config.sram_files)


@dataclass
class _Cartridges:
    """The resolved cartridge choices load_machine_config works from."""

    cartridge1: bytes | None
    mapper1: str
    cartridge2: bytes | None
    mapper2: str
    extension_overlay1: AnyExtensionOverlay | None
    extension_overlay2: AnyExtensionOverlay | None


def _resolve_sram_files(spec: MachineSpec, carts: _Cartridges) -> dict[int, Path]:
    paths: dict[int, Path] = {}
    slots = ((1, carts.cartridge1, carts.mapper1), (2, carts.cartridge2, carts.mapper2))
    for slot, cartridge, mapper in slots:
        if cartridge is not None and mapper in _SRAM_SIZES:
            paths[int(slot_sram_id(slot))] = _cartridge_sram_path(cartridge)
    overlays = ((1, carts.extension_overlay1), (2, carts.extension_overlay2))
    for slot, overlay in overlays:
        if isinstance(overlay, ExpandedExtensionOverlay):
            for index, sub in overlay.subslots.items():
                if sub.device == "halnote" and sub.sram_save_path is not None:
                    paths[int(subslot_sram_id(slot, index))] = sub.sram_save_path
        elif (overlay is not None and overlay.device == "fmpac"
              and overlay.sram_save_path is not None):
            paths[int(MediaId.FMPAC_SRAM)] = overlay.sram_save_path
    if spec.generation == "msx2" and spec.has_rtc:
        paths[int(MediaId.RTC_CMOS)] = Path(f"saves/sram/rtc_{spec.machine_id}.sram")
    if spec.has_s1985_switched_io:
        paths[int(MediaId.S1985_RAM)] = Path(f"saves/sram/s1985_{spec.machine_id}.sram")
    return paths


def _sram_size_and_label(carts: _Cartridges, media_id: int) -> tuple[int, str]:
    """Expected image size and warning label of an id _sram_paths produced."""
    if media_id == slot_sram_id(1):
        return _SRAM_SIZES[carts.mapper1], ""
    if media_id == slot_sram_id(2):
        return _SRAM_SIZES[carts.mapper2], ""
    if media_id == MediaId.FMPAC_SRAM:
        return FMPAC_SRAM_SIZE, "FM-PAC "
    if media_id == MediaId.RTC_CMOS:
        return RTC_CMOS_SIZE, "RTC "
    if media_id == MediaId.S1985_RAM:
        return S1985_RAM_SIZE, "S1985 "
    for slot in (1, 2):
        for sub in range(_MAX_SUB_SLOT_INDEX + 1):
            if media_id == subslot_sram_id(slot, sub):
                return HALNOTE_SRAM_SIZE, "HBI-J1 MSX-JE "
    raise ValueError(f"unknown SRAM media id {MediaId(media_id).name}")


def _overlay_roms(
    slot: int, overlay: AnyExtensionOverlay | None
) -> dict[str, bytes]:
    roms: dict[str, bytes] = {}
    if isinstance(overlay, ExpandedExtensionOverlay):
        for index, sub in overlay.subslots.items():
            if sub.rom_entry is not None:
                roms[f"slot{slot}.{index}"] = _load_device_rom(
                    sub, f"expanded overlay sub-slot {index}"
                )
        if overlay.io_device is not None and overlay.io_device.device == "kanji_rom":
            roms[f"slot{slot}.io_device"] = _load_device_rom(
                overlay.io_device, "expanded overlay io_device"
            )
    elif (overlay is not None and overlay.rom_entry is not None
          and overlay.device in EXTENSION_DEVICES_REQUIRING_ROM):
        # Only a device that uses its ROM reads one: an SCC-I fragment's
        # `rom:` block, if any, is ignored as the device has no ROM.
        roms[f"slot{slot}.ext"] = _load_device_rom(overlay, f"{overlay.device} extension")
    return roms


def _load_spec_roms(
    spec: MachineSpec,
    bios_override: bytes | None,
    logo_override: bytes | None,
    extrom_override: bytes | None,
    disk_rom_override: bytes | None,
) -> dict[str, bytes]:
    """The machine's own ROM images by role (main, logo, sub, disk,
    io_device), each override replacing its file."""
    def spec_rom(filename: str, required: bool) -> bytes | None:
        if spec.rom_base_dir is None:
            raise MachineLoadError(f"machine '{spec.name}' has no rom_base_dir to read {filename}")
        return _load_rom(spec.rom_base_dir, filename, required=required)

    roms: dict[str, bytes] = {}
    if bios_override is not None:
        roms["main"] = bios_override
    else:
        main = spec_rom(spec.main_rom_entry.file, True)
        assert main is not None
        roms["main"] = main
    if logo_override is not None:
        roms["logo"] = logo_override
    elif spec.logo_rom_entry is not None:
        logo = spec_rom(spec.logo_rom_entry.file, False)
        if logo is not None:
            roms["logo"] = logo
    if spec.io_device is not None and spec.io_device.device == "kanji_rom":
        roms["io_device"] = _load_device_rom(spec.io_device, "machine io_device")
    if spec.generation != "msx2":
        return roms
    if extrom_override is not None:
        roms["sub"] = extrom_override
    elif spec.sub_rom_entry is not None:
        sub = spec_rom(spec.sub_rom_entry.file, True)
        assert sub is not None
        roms["sub"] = sub
    if spec.fdc is not None:
        if disk_rom_override is not None:
            roms["disk"] = disk_rom_override
        else:
            disk = spec_rom(spec.fdc.disk_rom_entry.file, True)
            assert disk is not None
            roms["disk"] = disk
    return roms


def _load_disks(
    spec: MachineSpec, fdd1: Path | None, fdd2: Path | None
) -> tuple[tuple[DiskMount, ...], dict[int, Path]]:
    """The disk images for the drives an MSX2 machine's FDC has, and the
    file of each, by drive index."""
    disks: list[DiskMount] = []
    files: dict[int, Path] = {}
    if spec.generation != "msx2" or spec.fdc is None:
        return (), files
    for index, path in enumerate((fdd1, fdd2)):
        if path is not None and index >= spec.fdc.drives:
            print(
                f"warning: --fdd{index + 1} given but machine has only "
                f"{spec.fdc.drives} drive(s); ignoring",
                file=sys.stderr,
            )
        elif path is not None:
            try:
                medium = read_disk_medium(path)
            except ValueError as exc:  # raised only for the .bad sidecar
                raise MachineLoadError(f"--fdd{index + 1}: {exc}") from exc
            disks.append(DiskMount(
                index, medium.data, medium.write_protected, medium.crc_error_sectors
            ))
            files[index] = path
    return tuple(disks), files


def _rom_images(images: dict[str, bytes]) -> tuple[RomImage, ...]:
    """The images the document references, as MachineConfig.roms records."""
    records: list[RomImage] = []
    for sha1, data in images.items():
        records.append(RomImage(sha1, data))
    return tuple(records)


def _load_media(
    sram_files: dict[int, Path], carts: _Cartridges
) -> tuple[MediaImage, ...]:
    """The saved image of each battery-backed medium that has one."""
    media: list[MediaImage] = []
    for media_id, path in sram_files.items():
        size, label = _sram_size_and_label(carts, media_id)
        sram = _load_sram_or_warn(path, size, label)
        if sram is not None:
            media.append(MediaImage(MediaId(media_id), bytes(sram)))
    return tuple(media)


def load_machine_config(
    spec: MachineSpec,
    cartridge1: bytes | None = None,
    mapper1: str = "auto",
    cartridge2: bytes | None = None,
    mapper2: str = "auto",
    bios_override: bytes | None = None,
    logo_override: bytes | None = None,
    extrom_override: bytes | None = None,
    disk_rom_override: bytes | None = None,
    fdd1: Path | None = None,
    fdd2: Path | None = None,
    extension_overlay1: AnyExtensionOverlay | None = None,
    extension_overlay2: AnyExtensionOverlay | None = None,
    rtc_initial_time: RtcTime = RTC_DEFAULT_START,
) -> LoadedMachineConfig:
    """Read every file `spec` and the arguments name, and encode the
    MachineConfig document, for msx.machine_loader.create_machine: the
    document, the ROM images it references keyed by SHA1, the run inputs
    (saved SRAM/CMOS images, disks, RTC start time), and the file each
    battery-backed medium is persisted in (sram_files).

    Args:
        spec: Fully-resolved MachineSpec from load_machine_spec().
        cartridge1, cartridge2: Optional cartridge ROM bytes for slots 1 and 2.
        mapper1, mapper2: Mapper names; "auto" is resolved here through the
            ROM database (Mirrored when unknown).
        bios_override, logo_override, extrom_override, disk_rom_override:
            Bytes used instead of the main, logo, SUB (MSX2) or DISK ROM file.
        fdd1, fdd2: Disk images for drives A and B (machines with an FDC).
        extension_overlay1, extension_overlay2: Resolved --extension1 /
            --extension2 overlays (see load_extension_overlay).
        rtc_initial_time: The RTC's start time (the host's clock).

    Raises:
        MachineLoadError: If a required ROM file is missing and no override
            is given, `spec` has no rom_base_dir to read a ROM file from, or
            the core's parser rejects the document (a value outside its
            bounds).
        OSError: If a disk image cannot be read.
    """
    roms = _load_spec_roms(spec, bios_override, logo_override, extrom_override, disk_rom_override)
    roms.update(_overlay_roms(1, extension_overlay1))
    roms.update(_overlay_roms(2, extension_overlay2))
    disks, disk_files = _load_disks(spec, fdd1, fdd2)
    carts = _Cartridges(
        cartridge1=cartridge1, mapper1=_resolve_mapper_type(mapper1, cartridge1),
        cartridge2=cartridge2, mapper2=_resolve_mapper_type(mapper2, cartridge2),
        extension_overlay1=extension_overlay1, extension_overlay2=extension_overlay2,
    )
    document, images = encode_machine_config(
        spec, roms,
        cartridge1=carts.cartridge1, mapper1=carts.mapper1,
        cartridge2=carts.cartridge2, mapper2=carts.mapper2,
        extension_overlay1=carts.extension_overlay1,
        extension_overlay2=carts.extension_overlay2,
    )
    # Parse here so that a bad value names the machine. machine_loader
    # parses the same document again when it builds the machine.
    try:
        parse_machine_config(document)
    except MachineLoadError as exc:
        raise MachineLoadError(f"machine '{spec.name}': {exc}") from exc
    sram_files = _resolve_sram_files(spec, carts)
    return LoadedMachineConfig(
        config=MachineConfig(
            document=document, roms=_rom_images(images), media=_load_media(sram_files, carts),
            disks=disks, rtc_initial_time=rtc_initial_time,
        ),
        sram_files=sram_files, disk_files=disk_files,
    )


def build_machine_from_spec(
    spec: MachineSpec,
    cartridge1: bytes | None = None,
    mapper1: str = "auto",
    cartridge2: bytes | None = None,
    mapper2: str = "auto",
    bios_override: bytes | None = None,
    logo_override: bytes | None = None,
    extrom_override: bytes | None = None,
    disk_rom_override: bytes | None = None,
    fdd1: Path | None = None,
    fdd2: Path | None = None,
    extension_overlay1: AnyExtensionOverlay | None = None,
    extension_overlay2: AnyExtensionOverlay | None = None,
    rtc_initial_time: RtcTime = RTC_DEFAULT_START,
) -> CoreApi:
    """load_machine_config() then create_machine(), raising MachineLoadError
    with the build's message, for callers that need no
    access to the MachineConfig (see load_machine_config for the arguments).
    The media file tables are dropped: no SRAM or disk is written back."""
    config = load_machine_config(
        spec, cartridge1, mapper1, cartridge2, mapper2,
        bios_override=bios_override, logo_override=logo_override,
        extrom_override=extrom_override, disk_rom_override=disk_rom_override,
        fdd1=fdd1, fdd2=fdd2,
        extension_overlay1=extension_overlay1, extension_overlay2=extension_overlay2,
        rtc_initial_time=rtc_initial_time,
    )
    result = create_machine(config.config)
    if result.machine is None:
        raise MachineLoadError(result.error_text.decode("utf-8"))
    return result.machine
