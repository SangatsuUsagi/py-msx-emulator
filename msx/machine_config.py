"""The MachineConfig document: the resolved machine as canonical JSON.

The host resolves the authored YAML (machine, devices, extensions), the
cartridges and their mappers into a MachineSpec, extension overlays and ROM
images by role; encode_machine_config() turns those into the document, and
parse_machine_config() turns a document back into them. Both are pure: no
file is read. The document holds no host path. Each ROM is a reference
{name, size, sha1, pages}: `name` is the bare file name (a display label for
the debugger), and the image itself travels beside the document, keyed by
SHA1. Run inputs (initial SRAM/CMOS images, disks, the RTC start time) are
not part of it. msx/machine_config.schema.json states the same layout
language-neutrally; see machine-loader "The document layout is published as
a JSON Schema".
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from msx.boundary import KeyboardLayout, VideoStandard
from msx.canonical_json import decode_strict, encode_canonical, mismatched_version
from msx.machine_spec import (
    AUDIO_LOWPASS_HZ_MAX,
    AUDIO_LOWPASS_HZ_MIN,
    CARTRIDGE_GAIN_MAX,
    CARTRIDGE_GAIN_MIN,
    CARTRIDGE_GAIN_UNITY,
    PSG_VOLUME_MAX,
    PSG_VOLUME_TABLE_AY8910,
    AnyExtensionOverlay,
    ExpandedExtensionOverlay,
    ExpandedSubslotDevice,
    ExtensionOverlay,
    FdcDef,
    FdcMotorTiming,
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
from msx.snapshot_schema import (
    SAFE_INT_MAX,
    SchemaError,
    check_bool,
    check_int,
    check_int_list,
    check_lower_hex,
    check_object,
    check_optional_int,
    check_str,
)

_T = TypeVar("_T")

# Version 1: the first MachineConfig document.
# Version 2: machine.printer_port added.
# Version 3: machine.cassette_port added.
# Version 4: machine.ram_mapper_subslot added.
# Version 5: machine.mapper_io added.
# Version 6: machine.psg_read_back added.
# Version 7: machine.rtc_read_back added.
# Version 8: machine.psg_pin67_read added.
# Version 9: machine.psg_keyboard_layout and machine.s1985_switched_io added
#   (one version per release: both go out together).
# Version 10: machine.cartridge_sound_gain and machine.audio_lowpass_hz added.
# Version 11: machine.psg_volume_table and machine.fdc_motor_timing added
#   (one version per release: both go out together).
MACHINE_CONFIG_FORMAT_VERSION: int = 11
# The oldest version the parser accepts (machine-loader "build_machine checks
# the document and its ROM images"). A key that a later version adds has a
# default for an older document: version 1 has no printer_port, so its form
# is none, versions 1 and 2 have no cassette_port, so the machine has none,
# versions 1 to 3 have no ram_mapper_subslot, so the mapper has no
# sub-slot (Memory's legacy slot-3 dispatch), versions 1 to 4 have no
# mapper_io, so its form is plain, versions 1 to 5 have no
# psg_read_back, so its form is ym2149, versions 1 to 6 have no
# rtc_read_back, so its form is plain, versions 1 to 7 have no
# psg_pin67_read, so its form is plain, and versions 1 to 8 have no
# psg_keyboard_layout, so the layout is jis, and no s1985_switched_io, so
# the machine has none, and versions 1 to 9 have no cartridge_sound_gain
# (256, unity) and no audio_lowpass_hz (20000), and versions 1 to 10 have
# no psg_volume_table (the AY-3-8910 table) and no fdc_motor_timing (timed).
MACHINE_CONFIG_MIN_FORMAT_VERSION: int = 1

_SHA1_HEX_LEN = 40

# --- closed vocabularies ------------------------------------------------------
# The values a document field can take: what build_machine knows how to
# construct. Defined here, the core boundary, and enforced by the parser
# below; host/machine_config.py checks the authored YAML against the same sets.

# Cartridge mapper names (ROM-database vocabulary); msx/machine_loader.py's
# _MAPPER_BUILDERS has exactly these keys.
MAPPER_NAMES: frozenset[str] = frozenset({
    "Mirrored", "Normal", "ASCII8", "ASCII16", "Konami", "KonamiSCC", "Majutsushi",
    "ASCII8SRAM2", "ASCII8SRAM8", "ASCII16SRAM2", "ASCII16SRAM8",
    "R-Type", "Page2", "0x4000", "0x8000", "KoeiSRAM32", "GameMaster2",
})

# FDC controller chips and connection styles. Each controller family has
# exactly one style today, but the two are independent fields, so the pair is
# checked explicitly rather than letting a mismatched combination (wd2793 +
# tc8566af) fall into whichever _build_fdc branch it happens to reach.
FDC_CONTROLLERS: frozenset[str] = frozenset({"wd2793", "tc8566af"})
FDC_CONNECTION_STYLES: frozenset[str] = frozenset({"sony", "tc8566af"})
FDC_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {("wd2793", "sony"), ("tc8566af", "tc8566af")}
)

# Flat extension devices; fmpac needs its ROM, the SCC-I's RAM starts blank
# (scc_i_cart: mirrored RAM layout, scc_i_cart_lower: the lower layout).
EXTENSION_DEVICES: frozenset[str] = frozenset({"fmpac", "scc_i_cart", "scc_i_cart_lower"})
EXTENSION_DEVICES_REQUIRING_ROM: frozenset[str] = frozenset({"fmpac"})

# Devices an expanded overlay's sub-slot may hold -- a separate namespace from
# EXTENSION_DEVICES, sharing no member with it. ram_mapper carries no ROM; it
# is configured by size_kb instead.
SUBSLOT_DEVICES: frozenset[str] = frozenset(
    {"halnote", "flat_rom", "ram_mapper", "ascii8", "ascii16"}
)
SUBSLOT_DEVICES_REQUIRING_ROM: frozenset[str] = frozenset(
    {"halnote", "flat_rom", "ascii8", "ascii16"}
)
SUBSLOT_DEVICES_REQUIRING_SIZE: frozenset[str] = frozenset({"ram_mapper"})

# I/O devices (no cartridge-slot address decode of their own), for a
# machine's or an expanded overlay's io_device: the Kanji-ROM font device.
IO_DEVICES: frozenset[str] = frozenset({"kanji_rom"})
IO_DEVICES_REQUIRING_ROM: frozenset[str] = frozenset({"kanji_rom"})


@dataclass
class RomRef:
    """A ROM the document names: its bare file name (a display label, never
    a path), size in bytes, SHA1 (lowercase hex) and the slot pages it maps
    (empty for a device ROM)."""

    name: str
    size: int
    sha1: str
    pages: list[int]


@dataclass
class ParsedMachineConfig:
    """A document parsed back into the values build_machine wires from.
    `roms` maps each ROM role the wiring reads ("main", "sub", "slot2.ext",
    ..., and "cartridge1"/"cartridge2") to the reference whose image it
    needs. `config_sha256` is the configuration identity: the SHA-256 of the
    document's canonical form, whatever whitespace and key order it came in."""

    spec: MachineSpec
    mapper1: str
    mapper2: str
    extension_overlay1: AnyExtensionOverlay | None
    extension_overlay2: AnyExtensionOverlay | None
    roms: dict[str, RomRef]
    config_sha256: str


def rom_ref(name: str, data: bytes, pages: list[int]) -> RomRef:
    """The reference of ROM image `data`."""
    sha1 = hashlib.sha1(data, usedforsecurity=False).hexdigest()
    return RomRef(name=name, size=len(data), sha1=sha1, pages=list(pages))


def document_sha256(document: bytes) -> str:
    """The identity of a configuration: SHA-256 of its canonical bytes."""
    return hashlib.sha256(document).hexdigest()


# --- encoding ---------------------------------------------------------------

def _ref_object(ref: RomRef) -> dict[str, object]:
    return {"name": ref.name, "size": ref.size, "sha1": ref.sha1, "pages": list(ref.pages)}


def _entry_ref(
    role: str, name: str, pages: list[int], roms: dict[str, bytes], images: dict[str, bytes]
) -> dict[str, object] | None:
    """The reference of the image the host loaded for `role` (also recorded
    in `images` by SHA1), or None when it loaded none (an optional ROM whose
    file is absent)."""
    data = roms.get(role)
    if data is None:
        return None
    ref = rom_ref(name, data, pages)
    images[ref.sha1] = data
    return _ref_object(ref)


def _device_object(
    device: ExpandedSubslotDevice, role: str, roms: dict[str, bytes], images: dict[str, bytes]
) -> dict[str, object]:
    rom = None
    if device.rom_entry is not None:
        rom = _entry_ref(role, device.rom_entry.file, [], roms, images)
    return {"device": device.device, "rom": rom, "size_kb": device.size_kb}


def _overlay_object(
    slot: int, overlay: AnyExtensionOverlay | None, roms: dict[str, bytes],
    images: dict[str, bytes],
) -> dict[str, object] | None:
    if overlay is None:
        return None
    if isinstance(overlay, ExpandedExtensionOverlay):
        subslots: dict[str, object] = {}
        for index, sub in sorted(overlay.subslots.items()):
            subslots[str(index)] = _device_object(sub, f"slot{slot}.{index}", roms, images)
        io_device = None
        if overlay.io_device is not None:
            io_device = _device_object(overlay.io_device, f"slot{slot}.io_device", roms, images)
        return {"shape": "expanded", "subslots": subslots, "io_device": io_device}
    rom = None
    if overlay.rom_entry is not None:
        rom = _entry_ref(f"slot{slot}.ext", overlay.rom_entry.file, [], roms, images)
    return {"shape": "flat", "device": overlay.device, "rom": rom}


def _machine_object(
    spec: MachineSpec, roms: dict[str, bytes], images: dict[str, bytes]
) -> dict[str, object]:
    main = spec.main_rom_entry
    # A logo image is used whenever the host loaded one (an override needs no
    # YAML entry), as build_machine always has.
    logo_entry = spec.logo_rom_entry
    logo = _entry_ref(
        "logo", logo_entry.file if logo_entry is not None else "",
        logo_entry.pages if logo_entry is not None else [2], roms, images,
    )
    sub = None
    if spec.sub_rom_entry is not None:
        sub = _entry_ref("sub", spec.sub_rom_entry.file, spec.sub_rom_entry.pages, roms, images)
    slot0_ram = None
    if spec.slot0_ram_entry is not None:
        slot0_ram = {"size_kb": spec.slot0_ram_entry.size_kb, "page": spec.slot0_ram_entry.page}
    fdc = None
    if spec.fdc is not None:
        disk = spec.fdc.disk_rom_entry
        fdc = {
            "controller": spec.fdc.controller,
            "connection_style": spec.fdc.connection_style,
            "drives": spec.fdc.drives,
            "disk_rom": _entry_ref("disk", disk.file, disk.pages, roms, images),
        }
    io_device = None
    if spec.io_device is not None:
        io_device = _device_object(spec.io_device, "io_device", roms, images)
    io_ports: dict[str, object] = {}
    for device_id, (first, last) in sorted(spec.device_io_ports.items()):
        io_ports[device_id] = [first, last]
    main_ref = _entry_ref("main", main.file, main.pages, roms, images)
    if main_ref is None:
        raise MachineLoadError(f"{spec.machine_id}: no main ROM image to describe")
    return {
        "id": spec.machine_id,
        "name": spec.name,
        "generation": spec.generation,
        "video_standard": spec.video_standard.spelling,
        "m1_wait_states": spec.m1_wait_states,
        "keyboard_layout": spec.keyboard_type.spelling,
        "ppi_control_read": spec.ppi_control_read.value,
        "printer_port": spec.printer_port.value,
        "cassette_port": spec.cassette_port,
        "mapper_io": spec.mapper_io.value,
        "psg_read_back": spec.psg_read_back.value,
        "psg_pin67_read": spec.psg_pin67_read.value,
        "psg_keyboard_layout": spec.psg_keyboard_layout.value,
        "rtc_read_back": spec.rtc_read_back.value,
        "has_v9938": spec.has_v9938,
        "has_rtc": spec.has_rtc,
        "s1985_switched_io": spec.has_s1985_switched_io,
        "cartridge_sound_gain": spec.cartridge_sound_gain,
        "audio_lowpass_hz": spec.audio_lowpass_hz,
        "psg_volume_table": list(spec.psg_volume_table),
        "fdc_motor_timing": spec.fdc_motor_timing.value,
        "main_rom": main_ref,
        "logo_rom": logo,
        "slot0_ram": slot0_ram,
        "ram_size_kb": spec.ram_size_kb,
        "sub_rom": sub,
        "sub_rom_subslot": spec.sub_rom_subslot,
        "has_ram_mapper": spec.has_ram_mapper,
        "ram_mapper_size_kb": spec.ram_mapper_size_kb,
        "flat_ram_subslot": spec.flat_ram_subslot,
        "flat_ram_size_kb": spec.flat_ram_size_kb,
        "ram_mapper_subslot": spec.ram_mapper_subslot,
        "fdc": fdc,
        "fdc_subslot": spec.fdc_subslot,
        "io_device": io_device,
        "device_io_ports": io_ports,
    }


def _cartridge_object(
    cartridge: bytes | None, mapper: str, images: dict[str, bytes]
) -> dict[str, object]:
    rom = None
    if cartridge is not None:
        ref = rom_ref("", cartridge, [])
        images[ref.sha1] = cartridge
        rom = _ref_object(ref)
    return {"mapper": mapper, "rom": rom}


def encode_machine_config(
    spec: MachineSpec,
    roms: dict[str, bytes],
    *,
    cartridge1: bytes | None = None,
    mapper1: str = "Mirrored",
    cartridge2: bytes | None = None,
    mapper2: str = "Mirrored",
    extension_overlay1: AnyExtensionOverlay | None = None,
    extension_overlay2: AnyExtensionOverlay | None = None,
) -> tuple[bytes, dict[str, bytes]]:
    """The canonical document of a resolved machine, and the images it
    references keyed by SHA1 (the host makes MachineConfig.roms records
    from them). `roms` holds the images
    the host loaded, by role; `mapper1`/`mapper2` are resolved names, never
    "auto"."""
    images: dict[str, bytes] = {}
    document = {
        "format_version": MACHINE_CONFIG_FORMAT_VERSION,
        "machine": _machine_object(spec, roms, images),
        "cartridges": {
            "slot1": _cartridge_object(cartridge1, mapper1, images),
            "slot2": _cartridge_object(cartridge2, mapper2, images),
        },
        "extensions": {
            "slot1": _overlay_object(1, extension_overlay1, roms, images),
            "slot2": _overlay_object(2, extension_overlay2, roms, images),
        },
    }
    return encode_canonical(document), images


# --- parsing ------------------------------------------------------------------

_TOP_KEYS = frozenset({"format_version", "machine", "cartridges", "extensions"})
_MACHINE_KEYS = frozenset({
    "id", "name", "generation", "video_standard", "m1_wait_states", "keyboard_layout",
    "ppi_control_read", "printer_port", "cassette_port", "mapper_io", "psg_read_back",
    "rtc_read_back", "psg_pin67_read", "psg_keyboard_layout", "s1985_switched_io",
    "cartridge_sound_gain", "audio_lowpass_hz", "psg_volume_table", "fdc_motor_timing",
    "has_v9938", "has_rtc", "main_rom",
    "logo_rom",
    "slot0_ram", "ram_size_kb", "sub_rom", "sub_rom_subslot", "has_ram_mapper",
    "ram_mapper_size_kb", "flat_ram_subslot", "flat_ram_size_kb", "ram_mapper_subslot",
    "fdc", "fdc_subslot", "io_device", "device_io_ports",
})
# The machine keys added after format version 1, with the version that
# added each: an older document has none of them.
_KEY_SINCE_VERSION: tuple[tuple[str, int], ...] = (
    ("printer_port", 2),
    ("cassette_port", 3),
    ("ram_mapper_subslot", 4),
    ("mapper_io", 5),
    ("psg_read_back", 6),
    ("rtc_read_back", 7),
    ("psg_pin67_read", 8),
    ("psg_keyboard_layout", 9),
    ("s1985_switched_io", 9),
    ("cartridge_sound_gain", 10),
    ("audio_lowpass_hz", 10),
    ("psg_volume_table", 11),
    ("fdc_motor_timing", 11),
)
_ROM_KEYS = frozenset({"name", "size", "sha1", "pages"})
_SLOT0_RAM_KEYS = frozenset({"size_kb", "page"})
_FDC_KEYS = frozenset({"controller", "connection_style", "drives", "disk_rom"})
_DEVICE_KEYS = frozenset({"device", "rom", "size_kb"})
_SLOT_PAIR_KEYS = frozenset({"slot1", "slot2"})
_CARTRIDGE_KEYS = frozenset({"mapper", "rom"})
_FLAT_KEYS = frozenset({"shape", "device", "rom"})
_EXPANDED_KEYS = frozenset({"shape", "subslots", "io_device"})
_MAX_RAM_KB = 64       # the Z80 address space
_MAX_MAPPER_KB = 4096  # 256 segments of 16 KB: an 8-bit segment register
# The I/O devices the build reads a port range for (msx/machine_loader.py).
_IO_DEVICES = frozenset({
    "vdp_tms9918a", "vdp_v9938", "psg_ay8910", "ppi8255", "rtc_rp5c01",
    "memory_mapper_standard",
})
_SUBSLOTS = 4
_PAGES = 4


def _choice(value: object, label: str, choices: frozenset[str]) -> str:
    text = check_str(value, label)
    if text not in choices:
        raise SchemaError(f"{label} must be one of {sorted(choices)}, got {text!r}")
    return text


def _enum(value: object, label: str, enum_type: Callable[[str], _T], names: list[str]) -> _T:
    return enum_type(_choice(value, label, frozenset(names)))


def _check_mapper_size(size_kb: int, label: str) -> None:
    """A RAM mapper size is 0 (none) or at least one 16 KB segment."""
    if 0 < size_kb < 16:
        raise SchemaError(f"{label} must be 0 or 16-{_MAX_MAPPER_KB}, got {size_kb}")


def _rom(value: object, label: str) -> RomRef:
    obj = check_object(value, label, _ROM_KEYS)
    sha1 = check_lower_hex(obj["sha1"], f"{label}.sha1", _SHA1_HEX_LEN)
    pages_obj = obj["pages"]
    if not isinstance(pages_obj, list) or len(pages_obj) > _PAGES:
        raise SchemaError(f"{label}.pages must be a list of at most {_PAGES} pages")
    pages = check_int_list(pages_obj, f"{label}.pages", len(pages_obj), 0, _PAGES - 1)
    return RomRef(
        name=check_str(obj["name"], f"{label}.name"),
        size=check_int(obj["size"], f"{label}.size", 0, SAFE_INT_MAX),
        sha1=sha1,
        pages=pages,
    )


def _optional_rom(value: object, label: str) -> RomRef | None:
    return None if value is None else _rom(value, label)


def _entry(ref: RomRef) -> RomEntry:
    return RomEntry(file=ref.name, size_kb=ref.size // 1024, pages=list(ref.pages), sha1=ref.sha1)


def _add_rom(roms: dict[str, RomRef], role: str, ref: RomRef | None) -> RomEntry | None:
    if ref is None:
        return None
    roms[role] = ref
    return _entry(ref)


def _device(
    value: object, label: str, role: str, roms: dict[str, RomRef],
    devices: frozenset[str], requiring_rom: frozenset[str],
    requiring_size: frozenset[str] = frozenset(),
) -> ExpandedSubslotDevice:
    """A sub-slot or io_device entry whose `device` is one of `devices`, with
    the ROM / size_kb the requiring sets demand."""
    obj = check_object(value, label, _DEVICE_KEYS)
    device = _choice(obj["device"], f"{label}.device", devices)
    rom = _optional_rom(obj["rom"], f"{label}.rom")
    if rom is None and device in requiring_rom:
        raise SchemaError(f"{label}.rom is required for device {device!r}")
    size_kb = check_optional_int(obj["size_kb"], f"{label}.size_kb", 0, _MAX_MAPPER_KB)
    if size_kb is not None:
        _check_mapper_size(size_kb, f"{label}.size_kb")
    if size_kb is None and device in requiring_size:
        raise SchemaError(f"{label}.size_kb is required for device {device!r}")
    return ExpandedSubslotDevice(
        device=device,
        rom_entry=_add_rom(roms, role, rom),
        size_kb=size_kb,
    )


def _optional_io_device(
    value: object, label: str, role: str, roms: dict[str, RomRef]
) -> ExpandedSubslotDevice | None:
    if value is None:
        return None
    return _device(value, label, role, roms, IO_DEVICES, IO_DEVICES_REQUIRING_ROM)


def _printer_port(obj: dict[str, object], label: str) -> PrinterPortForm:
    if "printer_port" not in obj:  # format version 1
        return PrinterPortForm.NONE
    return _enum(
        obj["printer_port"], f"{label}.printer_port", PrinterPortForm,
        [form.value for form in PrinterPortForm],
    )


def _cassette_port(obj: dict[str, object], label: str) -> bool:
    if "cassette_port" not in obj:  # format version 1 or 2
        return False
    return check_bool(obj["cassette_port"], f"{label}.cassette_port")


def _mapper_io(obj: dict[str, object], label: str) -> MapperPortForm:
    if "mapper_io" not in obj:  # format version 1 to 4
        return MapperPortForm.PLAIN
    return _enum(
        obj["mapper_io"], f"{label}.mapper_io", MapperPortForm,
        [form.value for form in MapperPortForm],
    )


def _psg_read_back(obj: dict[str, object], label: str) -> PsgReadBack:
    if "psg_read_back" not in obj:  # format version 1 to 5
        return PsgReadBack.YM2149
    return _enum(
        obj["psg_read_back"], f"{label}.psg_read_back", PsgReadBack,
        [form.value for form in PsgReadBack],
    )


def _rtc_read_back(obj: dict[str, object], label: str) -> RtcReadBack:
    if "rtc_read_back" not in obj:  # format version 1 to 6
        return RtcReadBack.PLAIN
    return _enum(
        obj["rtc_read_back"], f"{label}.rtc_read_back", RtcReadBack,
        [form.value for form in RtcReadBack],
    )


def _psg_pin67_read(obj: dict[str, object], label: str) -> PsgPin67Read:
    if "psg_pin67_read" not in obj:  # format version 1 to 7
        return PsgPin67Read.PLAIN
    return _enum(
        obj["psg_pin67_read"], f"{label}.psg_pin67_read", PsgPin67Read,
        [form.value for form in PsgPin67Read],
    )


def _s1985_switched_io(obj: dict[str, object], label: str) -> bool:
    if "s1985_switched_io" not in obj:  # format version 1 to 8
        return False
    return check_bool(obj["s1985_switched_io"], f"{label}.s1985_switched_io")


def _cartridge_sound_gain(obj: dict[str, object], label: str) -> int:
    if "cartridge_sound_gain" not in obj:  # format version 1 to 9
        return CARTRIDGE_GAIN_UNITY
    return check_int(
        obj["cartridge_sound_gain"], f"{label}.cartridge_sound_gain",
        CARTRIDGE_GAIN_MIN, CARTRIDGE_GAIN_MAX,
    )


def _audio_lowpass_hz(obj: dict[str, object], label: str) -> int:
    if "audio_lowpass_hz" not in obj:  # format version 1 to 9
        return AUDIO_LOWPASS_HZ_MAX
    return check_int(
        obj["audio_lowpass_hz"], f"{label}.audio_lowpass_hz",
        AUDIO_LOWPASS_HZ_MIN, AUDIO_LOWPASS_HZ_MAX,
    )


def _psg_volume_table(obj: dict[str, object], label: str) -> tuple[int, ...]:
    """16 amplitudes: level 0 is 0, level 15 is PSG_VOLUME_MAX, none below
    the level before it."""
    if "psg_volume_table" not in obj:  # format version 1 to 10
        return PSG_VOLUME_TABLE_AY8910
    table_label = f"{label}.psg_volume_table"
    table = check_int_list(obj["psg_volume_table"], table_label, 16, 0, PSG_VOLUME_MAX)
    if table[0] != 0 or table[15] != PSG_VOLUME_MAX:
        raise SchemaError(f"{table_label}: level 0 must be 0 and level 15 {PSG_VOLUME_MAX}")
    for level in range(1, 16):
        if table[level] < table[level - 1]:
            raise SchemaError(f"{table_label}: level {level} is below level {level - 1}")
    return tuple(table)


def _fdc_motor_timing(obj: dict[str, object], label: str) -> FdcMotorTiming:
    if "fdc_motor_timing" not in obj:  # format version 1 to 10
        return FdcMotorTiming.TIMED
    return _enum(
        obj["fdc_motor_timing"], f"{label}.fdc_motor_timing", FdcMotorTiming,
        [timing.value for timing in FdcMotorTiming],
    )


def _psg_keyboard_layout(obj: dict[str, object], label: str) -> PsgKeyboardLayout:
    if "psg_keyboard_layout" not in obj:  # format version 1 to 8
        return PsgKeyboardLayout.JIS
    return _enum(
        obj["psg_keyboard_layout"], f"{label}.psg_keyboard_layout", PsgKeyboardLayout,
        [layout.value for layout in PsgKeyboardLayout],
    )


def _ram_mapper_subslot(obj: dict[str, object], label: str) -> int | None:
    if "ram_mapper_subslot" not in obj:  # format version 1 to 3
        return None
    subslot = check_optional_int(
        obj["ram_mapper_subslot"], f"{label}.ram_mapper_subslot", 0, _SUBSLOTS - 1
    )
    if subslot is not None and obj["has_ram_mapper"] is not True:
        raise SchemaError(f"{label}.ram_mapper_subslot: set without has_ram_mapper")
    return subslot


def _parse_machine(value: object, roms: dict[str, RomRef], version: int) -> MachineSpec:
    keys = _MACHINE_KEYS
    for key, since in _KEY_SINCE_VERSION:
        if version < since:
            keys = keys - {key}
    obj = check_object(value, "machine", keys)
    label = "machine"
    main = _add_rom(roms, "main", _rom(obj["main_rom"], f"{label}.main_rom"))
    assert main is not None
    slot0_ram = None
    if obj["slot0_ram"] is not None:
        ram = check_object(obj["slot0_ram"], f"{label}.slot0_ram", _SLOT0_RAM_KEYS)
        slot0_ram = Slot0RamEntry(
            size_kb=check_int(ram["size_kb"], f"{label}.slot0_ram.size_kb", 0, 64),
            page=check_int(ram["page"], f"{label}.slot0_ram.page", 0, _PAGES - 1),
        )
    fdc = None
    if obj["fdc"] is not None:
        fdc_obj = check_object(obj["fdc"], f"{label}.fdc", _FDC_KEYS)
        disk = _add_rom(roms, "disk", _optional_rom(fdc_obj["disk_rom"], f"{label}.fdc.disk_rom"))
        if disk is None:
            raise SchemaError(f"{label}.fdc.disk_rom is required when an FDC is declared")
        controller = _choice(fdc_obj["controller"], f"{label}.fdc.controller", FDC_CONTROLLERS)
        style = _choice(
            fdc_obj["connection_style"], f"{label}.fdc.connection_style", FDC_CONNECTION_STYLES
        )
        if (controller, style) not in FDC_PAIRS:
            raise SchemaError(
                f"{label}.fdc: controller {controller!r} with connection_style {style!r} "
                f"is not a supported pair {sorted(FDC_PAIRS)}"
            )
        fdc = FdcDef(
            disk_rom_entry=disk,
            controller=controller,
            connection_style=style,
            drives=check_int(fdc_obj["drives"], f"{label}.fdc.drives", 1, 4),
        )
    io_ports_obj = check_object(obj["device_io_ports"], f"{label}.device_io_ports")
    io_ports: dict[str, tuple[int, int]] = {}
    for device_id, pair in io_ports_obj.items():
        ports_label = f"{label}.device_io_ports.{device_id}"
        if device_id not in _IO_DEVICES:
            raise SchemaError(f"{ports_label}: unknown I/O device")
        ports = check_int_list(pair, ports_label, 2, 0, 0xFF)
        if ports[0] > ports[1]:
            raise SchemaError(f"{ports_label}: first port above last port")
        io_ports[device_id] = (ports[0], ports[1])
    mapper_kb = check_int(
        obj["ram_mapper_size_kb"], f"{label}.ram_mapper_size_kb", 0, _MAX_MAPPER_KB
    )
    _check_mapper_size(mapper_kb, f"{label}.ram_mapper_size_kb")
    return MachineSpec(
        name=check_str(obj["name"], f"{label}.name"),
        generation=_choice(obj["generation"], f"{label}.generation", frozenset({"msx1", "msx2"})),
        main_rom_entry=main,
        logo_rom_entry=_add_rom(
            roms, "logo", _optional_rom(obj["logo_rom"], f"{label}.logo_rom")
        ),
        sub_rom_entry=_add_rom(roms, "sub", _optional_rom(obj["sub_rom"], f"{label}.sub_rom")),
        has_ram_mapper=check_bool(obj["has_ram_mapper"], f"{label}.has_ram_mapper"),
        ram_size_kb=check_int(obj["ram_size_kb"], f"{label}.ram_size_kb", 0, _MAX_RAM_KB),
        has_v9938=check_bool(obj["has_v9938"], f"{label}.has_v9938"),
        has_rtc=check_bool(obj["has_rtc"], f"{label}.has_rtc"),
        slot0_ram_entry=slot0_ram,
        keyboard_type=_enum(
            obj["keyboard_layout"], f"{label}.keyboard_layout",
            KeyboardLayout.from_spelling, [layout.spelling for layout in KeyboardLayout],
        ),
        ppi_control_read=_enum(
            obj["ppi_control_read"], f"{label}.ppi_control_read", PpiControlRead,
            [mode.value for mode in PpiControlRead],
        ),
        printer_port=_printer_port(obj, label),
        cassette_port=_cassette_port(obj, label),
        mapper_io=_mapper_io(obj, label),
        psg_read_back=_psg_read_back(obj, label),
        psg_pin67_read=_psg_pin67_read(obj, label),
        psg_keyboard_layout=_psg_keyboard_layout(obj, label),
        rtc_read_back=_rtc_read_back(obj, label),
        has_s1985_switched_io=_s1985_switched_io(obj, label),
        cartridge_sound_gain=_cartridge_sound_gain(obj, label),
        audio_lowpass_hz=_audio_lowpass_hz(obj, label),
        psg_volume_table=_psg_volume_table(obj, label),
        fdc_motor_timing=_fdc_motor_timing(obj, label),
        ram_mapper_size_kb=mapper_kb,
        machine_id=check_str(obj["id"], f"{label}.id"),
        device_io_ports=io_ports,
        io_device=_optional_io_device(obj["io_device"], f"{label}.io_device", "io_device", roms),
        video_standard=_enum(
            obj["video_standard"], f"{label}.video_standard",
            VideoStandard.from_spelling, [standard.spelling for standard in VideoStandard],
        ),
        m1_wait_states=check_int(obj["m1_wait_states"], f"{label}.m1_wait_states", 0, 15),
        flat_ram_subslot=check_optional_int(
            obj["flat_ram_subslot"], f"{label}.flat_ram_subslot", 0, _SUBSLOTS - 1
        ),
        flat_ram_size_kb=check_int(
            obj["flat_ram_size_kb"], f"{label}.flat_ram_size_kb", 0, _MAX_RAM_KB
        ),
        ram_mapper_subslot=_ram_mapper_subslot(obj, label),
        sub_rom_subslot=check_int(
            obj["sub_rom_subslot"], f"{label}.sub_rom_subslot", 0, _SUBSLOTS - 1
        ),
        fdc=fdc,
        fdc_subslot=check_int(obj["fdc_subslot"], f"{label}.fdc_subslot", 0, _SUBSLOTS - 1),
    )


def _parse_cartridge(value: object, slot: int, roms: dict[str, RomRef]) -> str:
    label = f"cartridges.slot{slot}"
    obj = check_object(value, label, _CARTRIDGE_KEYS)
    mapper = check_str(obj["mapper"], f"{label}.mapper")
    if mapper == "auto":
        raise SchemaError(f"{label}.mapper must be resolved, got 'auto'")
    _choice(mapper, f"{label}.mapper", MAPPER_NAMES)
    rom = _optional_rom(obj["rom"], f"{label}.rom")
    if rom is not None:
        roms[f"cartridge{slot}"] = rom
    return mapper


def _parse_overlay(
    value: object, slot: int, roms: dict[str, RomRef]
) -> AnyExtensionOverlay | None:
    if value is None:
        return None
    label = f"extensions.slot{slot}"
    shape_obj = check_object(value, label)
    shape = _choice(shape_obj.get("shape"), f"{label}.shape", frozenset({"flat", "expanded"}))
    if shape == "flat":
        obj = check_object(value, label, _FLAT_KEYS)
        flat_device = _choice(obj["device"], f"{label}.device", EXTENSION_DEVICES)
        rom = _optional_rom(obj["rom"], f"{label}.rom")
        if rom is None and flat_device in EXTENSION_DEVICES_REQUIRING_ROM:
            raise SchemaError(f"{label}.rom is required for device {flat_device!r}")
        return ExtensionOverlay(
            device=flat_device,
            rom_entry=_add_rom(roms, f"slot{slot}.ext", rom),
        )
    obj = check_object(value, label, _EXPANDED_KEYS)
    subslots_obj = check_object(obj["subslots"], f"{label}.subslots")
    subslots: dict[int, ExpandedSubslotDevice] = {}
    for key, device in subslots_obj.items():
        if key not in ("0", "1", "2", "3"):
            raise SchemaError(f"{label}.subslots has a key {key!r} that is not a sub-slot 0-3")
        index = int(key)
        subslots[index] = _device(
            device, f"{label}.subslots.{key}", f"slot{slot}.{index}", roms,
            SUBSLOT_DEVICES, SUBSLOT_DEVICES_REQUIRING_ROM, SUBSLOT_DEVICES_REQUIRING_SIZE,
        )
    return ExpandedExtensionOverlay(
        subslots=subslots,
        io_device=_optional_io_device(
            obj["io_device"], f"{label}.io_device", f"slot{slot}.io_device", roms
        ),
    )


def _parse(decoded: object, config_sha256: str) -> ParsedMachineConfig:
    obj = check_object(decoded, "document", _TOP_KEYS)
    version = obj["format_version"]
    if (type(version) is not int
            or not MACHINE_CONFIG_MIN_FORMAT_VERSION <= version <= MACHINE_CONFIG_FORMAT_VERSION):
        raise SchemaError(
            f"format_version {version!r} is not in "
            f"[{MACHINE_CONFIG_MIN_FORMAT_VERSION}, {MACHINE_CONFIG_FORMAT_VERSION}]"
        )
    roms: dict[str, RomRef] = {}
    spec = _parse_machine(obj["machine"], roms, version)
    cartridges = check_object(obj["cartridges"], "cartridges", _SLOT_PAIR_KEYS)
    extensions = check_object(obj["extensions"], "extensions", _SLOT_PAIR_KEYS)
    return ParsedMachineConfig(
        spec=spec,
        mapper1=_parse_cartridge(cartridges["slot1"], 1, roms),
        mapper2=_parse_cartridge(cartridges["slot2"], 2, roms),
        extension_overlay1=_parse_overlay(extensions["slot1"], 1, roms),
        extension_overlay2=_parse_overlay(extensions["slot2"], 2, roms),
        roms=roms,
        config_sha256=config_sha256,
    )


def parse_machine_config(document: bytes) -> ParsedMachineConfig:
    """Parse a MachineConfig document strictly: every key required, no
    unknown key, every value's type and range checked. Any whitespace and
    key order is accepted; the identity is taken from the canonical form.

    Raises:
        MachineLoadError: For anything malformed, naming the field; for a
            format version outside MACHINE_CONFIG_MIN_FORMAT_VERSION to
            MACHINE_CONFIG_FORMAT_VERSION, naming the version.
    """
    try:
        decoded = decode_strict(document)
        canonical = encode_canonical(decoded)
    except ValueError as exc:
        version = mismatched_version(
            document, MACHINE_CONFIG_FORMAT_VERSION, MACHINE_CONFIG_MIN_FORMAT_VERSION
        )
        if version is not None:
            raise MachineLoadError(
                f"MachineConfig document: version {version}, expected "
                f"{MACHINE_CONFIG_MIN_FORMAT_VERSION} to {MACHINE_CONFIG_FORMAT_VERSION}"
            ) from exc
        raise MachineLoadError(f"MachineConfig document is not valid JSON: {exc}") from exc
    try:
        return _parse(decoded, document_sha256(canonical))
    except SchemaError as exc:
        raise MachineLoadError(f"MachineConfig document: {exc}") from exc
