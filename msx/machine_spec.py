"""Resolved machine-wiring values the core builds a Machine from.

`MachineSpec` and the extension-overlay dataclasses are the resolved form of
a machine: host/machine_config.py fills them from config/machines/*.yaml and
config/extensions/*.yaml, and msx/machine_config.py parses them from a
MachineConfig document. Their `Path` fields (`rom_base_dir`,
`sram_save_path`) are host data, optional and keyword-only: the host sets
them when it resolves the YAML, the core never opens them, and they are None
in a spec parsed from a document (which carries no host paths).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from msx.boundary import KeyboardLayout, VideoStandard

# Audio levels of a machine (machine-loader "A machine declares its audio
# output levels"): the cartridge sound gain in Q8 over -12 to +12 dB, and
# the output low-pass cutoff over 1 to 20 kHz.
CARTRIDGE_GAIN_UNITY = 256  # Q8 1.0, 0 dB
CARTRIDGE_GAIN_DB_RANGE = 12
CARTRIDGE_GAIN_MIN = 64  # round(256 * 10 ** (-12 / 20))
CARTRIDGE_GAIN_MAX = 1019  # round(256 * 10 ** (12 / 20))
AUDIO_LOWPASS_HZ_MIN = 1000
AUDIO_LOWPASS_HZ_MAX = 20000

# PSG amplitude per volume level 0-15 (machine-loader "A machine declares its
# PSG volume table"; audio-psg "Volume and amplitude table"). Level 15 is
# PSG_VOLUME_MAX on every machine, so three channels at max sum to 18432 and
# leave headroom for the cartridge sources. The default is the AY-3-8910 DAC
# curve of references/ayumi's AY_dac_table (an oscilloscope-measured curve,
# agreeing with references/emu2149's measured table), rescaled from [0, 1] to
# [0, 6144]. A machine with a measured table declares it in its YAML.
PSG_VOLUME_MAX = 6144
PSG_VOLUME_TABLE_AY8910: tuple[int, ...] = (
    0,    61,   89,    129,   189,   280,   396,   660,
    778,  1259, 1795,  2291,  3026,  3903,  4950,  6144,
)


class PrinterPortForm(str, Enum):
    """A machine's printer port decode (msx/printer.py), from the openMSX
    machine files."""

    NONE = "none"    # no port: 0x90-0x97 are open bus
    PLAIN = "plain"  # 0x90-0x91, unused status bits 1
    S1985 = "s1985"  # 0x90-0x97 with mirrors, unused status bits 0


class MapperPortForm(str, Enum):
    """What a read of the RAM mapper ports 0xFC-0xFF returns (msx/mapper_io.py)."""

    PLAIN = "plain"  # the RAM mapper's bank register, unused bits 1
    S1985 = "s1985"  # the S1985 latch of the last write, (latch & 0x1F) | 0x80


class PsgReadBack(str, Enum):
    """What a PSG register read on port 0xA2 returns (msx/psg.py read masks)."""

    YM2149 = "ym2149"  # every bit as written
    AY8910 = "ay8910"  # the AY-3-8910 latch widths, unused bits 0


class PsgPin67Read(str, Enum):
    """What a PSG register 14 read gives on bits 4-5, the joystick pins 6/7."""

    PLAIN = "plain"  # the port's input lines only
    GATED = "gated"  # each input ANDed with its own R15 output bit


class PsgKeyboardLayout(str, Enum):
    """What a PSG register 14 read gives on bit 6, the keyboard layout line."""

    JIS = "jis"  # bit 6 = 1
    FIFTY_ON = "50on"  # bit 6 = 0


class FdcMotorTiming(str, Enum):
    """How the Sony/Philips FDC drives the WD2793 READY input."""

    TIMED = "timed"  # the motor bit spins the drive up and down (real HB-F1XD)
    INSTANT = "instant"  # READY follows the disk alone (for benchmarks)


class RtcReadBack(str, Enum):
    """What the RTC ports read (msx/rtc.py read values)."""

    PLAIN = "plain"  # 0xB5 0xF0 | nibble, 0xB4 0xFF
    S1985 = "s1985"  # 0xB5 the nibble, 0xB4/0xB6/0xB7 0x8B


class PpiControlRead(str, Enum):
    """What a port 0xAB read returns; the 8255A data sheet calls it illegal."""

    # The last mode-set word: CMOS 82C55A, as openMSX I8255::readControlPort.
    CONTROL = "control"
    # 0xFF: nothing drives the bus. Verified on a real SONY HB-F1XD (S1985
    # MSX-ENGINE), 2026-10-05.
    OPEN_BUS = "open_bus"
    # The byte latched by the last PPI access (see msx/ppi.py PPI._bus_latch). Verified
    # on a real SONY HB-10 (S3527 MSX-ENGINE), 2026-10-08.
    BUS_LATCH = "bus_latch"


class MachineLoadError(Exception):
    """Raised when a machine definition or MachineConfig is invalid or
    self-conflicting (YAML validation on the host; wiring conflicts and missing
    ROM roles in build_machine)."""


@dataclass
class RomEntry:
    file: str
    size_kb: int
    pages: list[int]
    sha1: str | None = None


@dataclass
class Slot0RamEntry:
    """Resolved slot-0 flat RAM region (e.g. Sony HB-10's 16 KB page 3),
    coexisting with slot 0's main/logo ROM. Named to avoid a positional
    tuple, matching RomEntry/FdcDef's own precedent."""
    size_kb: int
    page: int


@dataclass
class FdcDef:
    """Resolved floppy interface: DISK ROM entry, controller, style, drive count."""
    disk_rom_entry: RomEntry
    controller: str
    connection_style: str
    drives: int


@dataclass
class MachineSpec:
    """Fully-resolved machine wiring, ready for instantiation."""

    name: str
    generation: str          # 'msx1' | 'msx2'
    # Host data (see the module docstring); None when parsed from a document.
    rom_base_dir: Path | None = field(default=None, kw_only=True)

    # Slot 0
    main_rom_entry: RomEntry
    logo_rom_entry: RomEntry | None

    # Slot 3 MSX2
    sub_rom_entry: RomEntry | None
    has_ram_mapper: bool

    # Slot 3 MSX1
    ram_size_kb: int

    # Device flags
    has_v9938: bool
    has_rtc: bool

    # Optional flat RAM region in slot 0, coexisting with main_rom_entry/
    # logo_rom_entry above (e.g. Sony HB-10's 16 KB page 3). None for every
    # machine that doesn't declare one (the default, unaffected by this
    # field's addition).
    slot0_ram_entry: Slot0RamEntry | None = None

    # Keyboard layout resolved from the ppi8255 device
    keyboard_type: KeyboardLayout = KeyboardLayout.INTERNATIONAL

    # What a port 0xAB read returns, resolved from the ppi8255 device
    # (open_bus on the S1985 machines, bus_latch on the S3527 ones -- see
    # msx/ppi.py).
    ppi_control_read: PpiControlRead = PpiControlRead.CONTROL

    # The printer port, resolved from the printer_port device.
    printer_port: PrinterPortForm = PrinterPortForm.NONE

    # Whether the machine has a cassette port (msx/cassette.py), resolved
    # from the cassette_port device.
    cassette_port: bool = False

    # What a read of the mapper ports 0xFC-0xFF returns, resolved from the
    # mapper_io device.
    mapper_io: MapperPortForm = MapperPortForm.PLAIN

    # What a PSG register read returns, resolved from the psg_ay8910
    # device's read_back option.
    psg_read_back: PsgReadBack = PsgReadBack.YM2149

    # What a PSG register 14 read gives on the pin 6/7 bits, resolved from
    # the psg_ay8910 device's pin67_read option.
    psg_pin67_read: PsgPin67Read = PsgPin67Read.PLAIN

    # What a PSG register 14 read gives on bit 6, resolved from the
    # psg_ay8910 device's keyboard_layout option.
    psg_keyboard_layout: PsgKeyboardLayout = PsgKeyboardLayout.JIS

    # What the RTC ports read, resolved from the rtc_rp5c01 device's
    # read_back option.
    rtc_read_back: RtcReadBack = RtcReadBack.PLAIN

    # Whether the machine has the S1985 switched I/O device (ID 0xFE) on
    # ports 0x40-0x4F (msx/s1985.py), resolved from the s1985_switched_io
    # device.
    has_s1985_switched_io: bool = False

    # Weight of the cartridge sound pin (SCC, Majutsushi DAC, OPLL) against
    # the PSG in the mix, Q8 (256 = unity), resolved from the machine YAML's
    # audio.cartridge_gain_db.
    cartridge_sound_gain: int = CARTRIDGE_GAIN_UNITY

    # Cutoff in Hz of the output low-pass the frontend applies to the core's
    # PCM, from the machine YAML's audio.lowpass_hz.
    audio_lowpass_hz: int = AUDIO_LOWPASS_HZ_MAX

    # PSG amplitude per volume level 0-15, resolved from the psg_ay8910
    # device's volume_db option (default PSG_VOLUME_TABLE_AY8910).
    psg_volume_table: tuple[int, ...] = PSG_VOLUME_TABLE_AY8910

    # The FDC motor timing. The machine YAML does not set it: the host sets
    # INSTANT from --fdc-instant-ready.
    fdc_motor_timing: FdcMotorTiming = FdcMotorTiming.TIMED

    # RAM mapper's configured size (MSX2, when has_ram_mapper is True), resolved
    # from the mapper: standard sub-slot's size_kb -- default 128 preserves
    # every machine configured before this became configurable.
    ram_mapper_size_kb: int = 128

    # The --machine value / config/machines/<machine_id>.yaml stem this spec
    # was loaded for (set by load_machine_spec). Used for per-machine (as
    # opposed to per-cartridge) persistence paths, e.g. each RTC-equipped
    # machine's own CMOS RAM file. Defaults to "unknown" for direct/test
    # construction, which never goes through load_machine_spec and doesn't
    # need a real id (each test isolates its own saves/ via tmp_path).
    machine_id: str = "unknown"

    # I/O port ranges from device YAML: device_id -> (first_port, last_port)
    device_io_ports: dict[str, tuple[int, int]] = field(default_factory=dict)

    # Slot-independent global I/O device declared directly on this machine
    # (e.g. a built-in Kanji font ROM), as opposed to one supplied by an
    # --extension overlay. Same resolved shape as an overlay's own io_device
    # (ExpandedSubslotDevice) -- see load_machine_spec's io_device parsing
    # and build_machine's KanjiRom construction, either of which SHALL NOT
    # both resolve a device at once (build_machine raises MachineLoadError).
    io_device: ExpandedSubslotDevice | None = None

    # Video standard from the YAML (NTSC default); the frame timing derives
    # from it (msx/vdp/_geometry.py cycles_per_frame / lines_per_frame).
    video_standard: VideoStandard = VideoStandard.NTSC

    # Extra T-states per Z80 M1 (opcode fetch), from the YAML `cpu:` block.
    # 0 = pure datasheet Z80; MSX machines set 1 (the MSX M1 wait state).
    m1_wait_states: int = 0

    # MSX2 flat (non-mapper) RAM sub-slot, e.g. HB-F1XD's 64 KB in sub-slot 3.
    # None when RAM is mapper-backed (the common C-BIOS case).
    flat_ram_subslot: int | None = None
    flat_ram_size_kb: int = 64
    # MSX2 RAM mapper sub-slot (e.g. C-BIOS MSX2's sub-slot 2) of an expanded
    # slot 3. None for a non-expanded mapper slot 3 or no mapper.
    ram_mapper_subslot: int | None = None

    # Which sub-slot the SUB ROM resolves to -- default 0 preserves every
    # existing machine's resolved layout (all predate this field and
    # declare SUB ROM in sub-slot 0).
    sub_rom_subslot: int = 0

    # Floppy interface in slot 3, or None when the machine has none. Which
    # sub-slot it resolves to -- default 0, same backward-compat rationale
    # as sub_rom_subslot -- independent of sub_rom_subslot (a machine MAY
    # place SUB ROM and the FDC in different sub-slots, e.g. FS-A1F's real
    # hardware layout).
    fdc: FdcDef | None = None
    fdc_subslot: int = 0


@dataclass
class ExtensionOverlay:
    """Resolved extension overlay (config/extensions/<id>.yaml): the device
    kind plus optional ROM/SRAM paths for the --extension flag. Not a machine
    spec — applied on top of one, in cartridge slot 1 or 2.

    `rom_base_dir`/`rom_entry`/`sram_save_path` are None for a device with no
    ROM file and no persisted SRAM (e.g. "scc_i_cart", whose RAM starts
    blank).
    """

    device: str
    rom_base_dir: Path | None = field(default=None, kw_only=True)
    rom_entry: RomEntry | None = None
    sram_save_path: Path | None = field(default=None, kw_only=True)


@dataclass
class ExpandedSubslotDevice:
    """One sub-slot's (or the io_device's) resolved device declaration
    within an expanded extension overlay -- same shape as ExtensionOverlay
    above, since a sub-slot declaration uses the identical device/rom/sram
    schema a flat overlay's top level does (see cart-extension-overlay's
    "Extension overlay shape: flat vs expanded" Requirement), plus a
    `size_kb` alternative to `rom`/`sram` for a size-configured device kind
    (e.g. `ram_mapper`, which needs no ROM file)."""

    device: str
    rom_base_dir: Path | None = field(default=None, kw_only=True)
    rom_entry: RomEntry | None = None
    sram_save_path: Path | None = field(default=None, kw_only=True)
    size_kb: int | None = None


@dataclass
class ExpandedExtensionOverlay:
    """Resolved expanded-shape extension overlay (config/extensions/<id>.yaml
    with `shape: expanded`, e.g. hbi_j1.yaml): its cartridge slot becomes an
    expanded slot with one device per declared sub-slot index, plus an
    optional slot-independent global I/O device (e.g. the Kanji-ROM font
    device, which has no cartridge-slot address decode of its own)."""

    subslots: dict[int, ExpandedSubslotDevice]
    io_device: ExpandedSubslotDevice | None = None


# Either overlay shape, as carried by MachineConfig.extension_overlay1/2.
AnyExtensionOverlay = ExtensionOverlay | ExpandedExtensionOverlay


