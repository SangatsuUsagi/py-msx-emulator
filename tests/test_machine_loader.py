"""Tests for msx/machine_loader.py — YAML-based machine configuration loader."""
from __future__ import annotations

import dataclasses
import textwrap
from pathlib import Path

import pytest

from host.machine_config import (
    _parse_fdc,
    _parse_slot0,
    _parse_slot3_msx2,
    build_machine_from_spec,
    load_device_registry,
    load_extension_overlay,
    load_machine_config,
    load_machine_spec,
)
from msx.boundary import KeyboardLayout
from msx.kanji import KanjiRom
from msx.machine_loader import _make_mapper, _require_scc
from msx.machine_spec import (
    ExpandedExtensionOverlay,
    ExpandedSubslotDevice,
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
from msx.ram_mapper import RamMapper
from msx.vdp.v9938 import V9938
from msx.vdp.vdp import VDP

_FAKE_ROM_32K = bytes(32768)
_FAKE_ROM_16K = bytes(16384)

# ---------------------------------------------------------------------------
# Helpers to build tmp config directory trees
# ---------------------------------------------------------------------------


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content), encoding="utf-8")


def _make_device_dir(tmp_path: Path) -> Path:
    """Return a config dir with one valid device file."""
    config_dir = tmp_path / "config"
    _write(
        config_dir / "devices" / "psg_ay8910.yaml",
        """\
        id: psg_ay8910
        type: io_device
        implemented: true
        io_ports: [0xA0, 0xA1, 0xA2]
        """,
    )
    return config_dir


def _msx1_machine_yaml(main_file: str = "main.rom") -> str:
    return f"""\
    schema_version: 1
    id: test_msx1
    name: "Test MSX1"
    generation: msx1
    rom_base: roms/fake
    cpu:
      type: z80a
      clock_mhz: 3.579545
    slots:
      primary:
        0:
          content:
            - rom:
                file: {main_file}
                size_kb: 32
                pages: [0, 1]
                sha1: null
        1: {{type: cartridge}}
        2: {{type: cartridge}}
        3:
          type: ram
          size_kb: 32
          mapper: none
    builtin_devices:
      - ref: psg_ay8910
    default_extensions: []
    """


def _msx2_machine_yaml(main_file: str = "main2.rom") -> str:
    return f"""\
    schema_version: 1
    id: test_msx2
    name: "Test MSX2"
    generation: msx2
    rom_base: roms/fake
    cpu:
      type: z80a
      clock_mhz: 3.579545
    slots:
      primary:
        0:
          content:
            - rom:
                file: {main_file}
                size_kb: 32
                pages: [0, 1]
                sha1: null
        1: {{type: cartridge}}
        2: {{type: cartridge}}
        3:
          expanded: true
          secondary:
            0:
              content:
                - rom:
                    file: sub.rom
                    size_kb: 32
                    pages: [0, 1]
                    sha1: null
            2:
              type: ram
              size_kb: 128
              mapper: standard
    builtin_devices:
      - ref: psg_ay8910
      - ref: vdp_v9938
      - ref: rtc_rp5c01
      - ref: memory_mapper_standard
    default_extensions: []
    """


# ---------------------------------------------------------------------------
# load_device_registry tests
# ---------------------------------------------------------------------------


def test_load_device_registry_returns_device(tmp_path: Path) -> None:
    config_dir = _make_device_dir(tmp_path)
    registry = load_device_registry(config_dir)
    assert "psg_ay8910" in registry
    assert registry["psg_ay8910"].raw["type"] == "io_device"
    assert registry["psg_ay8910"].implemented is True


def test_load_device_registry_empty_dir(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    (config_dir / "devices").mkdir(parents=True)
    registry = load_device_registry(config_dir)
    assert registry == {}


def test_load_device_registry_nonexistent_dir(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    registry = load_device_registry(config_dir)
    assert registry == {}


def test_load_device_registry_id_filename_mismatch(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    _write(
        config_dir / "devices" / "bar.yaml",
        "id: foo\ntype: io_device\nimplemented: true\n",
    )
    with pytest.raises(MachineLoadError, match="does not match filename stem"):
        load_device_registry(config_dir)


def test_load_device_registry_missing_type(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    _write(
        config_dir / "devices" / "mydev.yaml",
        "id: mydev\nimplemented: true\n",
    )
    with pytest.raises(MachineLoadError, match="missing required field 'type'"):
        load_device_registry(config_dir)


def test_load_device_registry_missing_id(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    _write(
        config_dir / "devices" / "mydev.yaml",
        "type: io_device\nimplemented: true\n",
    )
    with pytest.raises(MachineLoadError, match="missing required field 'id'"):
        load_device_registry(config_dir)


def test_load_device_registry_not_a_mapping(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    _write(config_dir / "devices" / "mydev.yaml", "- id: mydev\n")
    with pytest.raises(MachineLoadError, match="expected a YAML mapping at top level"):
        load_device_registry(config_dir)


# ---------------------------------------------------------------------------
# load_machine_spec tests
# ---------------------------------------------------------------------------


def _full_registry(tmp_path: Path) -> tuple[Path, dict]:
    """Config dir with all devices needed by test machines."""
    config_dir = tmp_path / "config"
    for dev_id, ports in [
        ("psg_ay8910", "[0xA0,0xA1,0xA2]"),
        ("vdp_v9938", "[0x98,0x99,0x9A,0x9B]"),
        ("rtc_rp5c01", "[0xB4,0xB5]"),
        ("memory_mapper_standard", "[0xFC,0xFD,0xFE,0xFF]"),
    ]:
        _write(
            config_dir / "devices" / f"{dev_id}.yaml",
            f"id: {dev_id}\ntype: io_device\nimplemented: true\nio_ports: {ports}\n",
        )
    registry = load_device_registry(config_dir)
    return config_dir, registry


def test_load_machine_spec_msx1(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(config_dir / "machines" / "test_msx1.yaml", _msx1_machine_yaml())
    spec = load_machine_spec("test_msx1", config_dir, registry, tmp_path)
    assert spec.generation == "msx1"
    assert spec.main_rom_entry.file == "main.rom"
    assert spec.logo_rom_entry is None
    assert spec.sub_rom_entry is None
    assert spec.has_ram_mapper is False
    assert spec.ram_size_kb == 32


def test_load_machine_spec_msx2(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(config_dir / "machines" / "test_msx2.yaml", _msx2_machine_yaml())
    spec = load_machine_spec("test_msx2", config_dir, registry, tmp_path)
    assert spec.generation == "msx2"
    assert spec.main_rom_entry.file == "main2.rom"
    assert spec.sub_rom_entry is not None
    assert spec.sub_rom_entry.file == "sub.rom"
    assert spec.has_ram_mapper is True
    assert spec.has_v9938 is True
    assert spec.has_rtc is True


def test_load_machine_spec_file_not_found(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    with pytest.raises(MachineLoadError, match="machine not found"):
        load_machine_spec("nonexistent", config_dir, registry, tmp_path)


def test_load_machine_spec_bad_schema_version(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    yaml_text = _msx1_machine_yaml().replace("schema_version: 1", "schema_version: 99")
    _write(config_dir / "machines" / "test_msx1.yaml", yaml_text)
    with pytest.raises(MachineLoadError, match="unsupported schema_version"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def _msx1_yaml_with_extra_ref(extra_ref: str) -> str:
    return textwrap.dedent(f"""\
    schema_version: 1
    id: test_msx1
    name: "Test MSX1"
    generation: msx1
    rom_base: roms/fake
    cpu:
      type: z80a
      clock_mhz: 3.579545
    slots:
      primary:
        0:
          content:
            - rom:
                file: main.rom
                size_kb: 32
                pages: [0, 1]
                sha1: null
        3:
          type: ram
          size_kb: 32
          mapper: none
    builtin_devices:
      - ref: psg_ay8910
      - ref: {extra_ref}
    default_extensions: []
    """)


def test_load_machine_spec_unresolved_ref(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "machines" / "test_msx1.yaml",
        _msx1_yaml_with_extra_ref("totally_unknown_chip"),
    )
    with pytest.raises(MachineLoadError, match="not found in device registry"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def test_load_machine_spec_unimplemented_device_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "devices" / "future_chip.yaml",
        "id: future_chip\ntype: io_device\nimplemented: false\n",
    )
    registry = load_device_registry(config_dir)
    _write(
        config_dir / "machines" / "test_msx1.yaml",
        _msx1_yaml_with_extra_ref("future_chip"),
    )
    spec = load_machine_spec("test_msx1", config_dir, registry, tmp_path)
    assert spec.generation == "msx1"
    captured = capsys.readouterr()
    assert "future_chip" in captured.err
    assert "not implemented" in captured.err


def test_load_machine_spec_missing_main_rom(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    yaml_text = textwrap.dedent("""\
    schema_version: 1
    id: test_msx1
    name: "Test"
    generation: msx1
    rom_base: roms/fake
    cpu: {type: z80a, clock_mhz: 3.579545}
    slots:
      primary:
        0:
          content: []
        3: {type: ram, size_kb: 32, mapper: none}
    builtin_devices:
      - ref: psg_ay8910
    default_extensions: []
    """)
    _write(config_dir / "machines" / "test_msx1.yaml", yaml_text)
    with pytest.raises(MachineLoadError, match="no main ROM"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


# ---------------------------------------------------------------------------
# build_machine tests (use bios_override to avoid disk I/O)
# ---------------------------------------------------------------------------


def _make_msx1_spec(tmp_path: Path) -> MachineSpec:
    config_dir, registry = _full_registry(tmp_path)
    _write(config_dir / "machines" / "test_msx1.yaml", _msx1_machine_yaml())
    return load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def _make_msx2_spec(tmp_path: Path) -> MachineSpec:
    config_dir, registry = _full_registry(tmp_path)
    _write(config_dir / "machines" / "test_msx2.yaml", _msx2_machine_yaml())
    return load_machine_spec("test_msx2", config_dir, registry, tmp_path)


def test_build_machine_msx1_vdp_type(tmp_path: Path) -> None:
    spec = _make_msx1_spec(tmp_path)
    machine = build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K)
    assert isinstance(machine.vdp, VDP)
    assert not isinstance(machine.vdp, V9938)


def test_build_machine_msx1_no_ram_mapper(tmp_path: Path) -> None:
    spec = _make_msx1_spec(tmp_path)
    machine = build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K)
    assert machine.memory.ram_mapper is None


def test_build_machine_msx1_slot0_ram_entry_reaches_memory(tmp_path: Path) -> None:
    """Sony HB-10 shape: slot0_ram_entry threads through build_machine into
    Memory.slot0_ram/slot0_ram_page, coexisting with the main ROM."""
    spec = dataclasses.replace(
        _make_msx1_spec(tmp_path), slot0_ram_entry=Slot0RamEntry(size_kb=16, page=3)
    )
    machine = build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K)
    assert machine.memory.slot0_ram is not None
    assert len(machine.memory.slot0_ram) == 16 * 1024
    assert machine.memory.slot0_ram_page == 3


def test_build_machine_msx1_no_slot0_ram_entry_leaves_slot0_ram_none(tmp_path: Path) -> None:
    spec = _make_msx1_spec(tmp_path)
    machine = build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K)
    assert machine.memory.slot0_ram is None


def test_real_hb_10_config_has_no_slot3_ram() -> None:
    """Sony HB-10's slot 3 is genuinely unpopulated on real hardware
    (size_kb: 0 in config/machines/hb_10.yaml); real RAM lives only in
    slot 0's page 3. Regression guard for the BIOS-finds-phantom-32KB bug a
    bare omission of slot 3 previously caused."""
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec("hb_10", Path("config"), reg, Path("."))
    assert spec.ram_size_kb == 0
    assert spec.slot0_ram_entry is not None
    assert spec.slot0_ram_entry.size_kb == 16
    assert spec.slot0_ram_entry.page == 3

    machine = build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K)
    assert len(machine.memory.ram) == 0
    assert machine.memory.slot0_ram is not None
    assert len(machine.memory.slot0_ram) == 16 * 1024


def test_real_hb_10_64k_config_moves_ram_to_slot3() -> None:
    """The HB-10 64 KB RAM mod drops slot 0's 16 KB RAM and fills all four
    pages of slot 3 with flat RAM; slot 0 keeps only the main ROM."""
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec("hb_10_64k", Path("config"), reg, Path("."))
    assert spec.ram_size_kb == 64
    assert spec.slot0_ram_entry is None

    machine = build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K)
    assert machine.memory.slot0_ram is None
    assert len(machine.memory.ram) == 64 * 1024
    machine.memory.set_slot_register(0xFF)  # all pages -> slot 3
    machine.memory.write(0x0000, 0x5A)
    assert machine.memory.read(0x0000) == 0x5A


def test_build_machine_msx2_vdp_type(tmp_path: Path) -> None:
    spec = _make_msx2_spec(tmp_path)
    machine = build_machine_from_spec(
        spec, bios_override=_FAKE_ROM_32K, extrom_override=_FAKE_ROM_32K
    )
    assert isinstance(machine.vdp, V9938)


def test_build_machine_msx2_has_ram_mapper(tmp_path: Path) -> None:
    spec = _make_msx2_spec(tmp_path)
    machine = build_machine_from_spec(
        spec, bios_override=_FAKE_ROM_32K, extrom_override=_FAKE_ROM_32K
    )
    assert isinstance(machine.memory.ram_mapper, RamMapper)


def test_build_machine_msx2_ram_mapper_default_size_is_128kb(tmp_path: Path) -> None:
    spec = _make_msx2_spec(tmp_path)
    machine = build_machine_from_spec(
        spec, bios_override=_FAKE_ROM_32K, extrom_override=_FAKE_ROM_32K
    )
    assert machine.memory.ram_mapper is not None
    assert len(machine.memory.ram_mapper.ram) == 131072


def test_build_machine_msx2_ram_mapper_honours_configured_size(tmp_path: Path) -> None:
    spec = dataclasses.replace(_make_msx2_spec(tmp_path), ram_mapper_size_kb=256)
    machine = build_machine_from_spec(
        spec, bios_override=_FAKE_ROM_32K, extrom_override=_FAKE_ROM_32K
    )
    assert machine.memory.ram_mapper is not None
    assert len(machine.memory.ram_mapper.ram) == 262144


def test_build_machine_bios_override_no_disk_needed(tmp_path: Path) -> None:
    spec = _make_msx1_spec(tmp_path)
    # rom_base_dir points at a directory that has no ROM files — override must bypass disk
    machine = build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K)
    assert machine.memory.read(0x0000) == 0x00  # first byte of _FAKE_ROM_32K


def test_build_machine_extrom_override_msx2(tmp_path: Path) -> None:
    spec = _make_msx2_spec(tmp_path)
    custom_sub = bytes([0xAB] + [0x00] * 32767)
    machine = build_machine_from_spec(
        spec, bios_override=_FAKE_ROM_32K, extrom_override=custom_sub
    )
    assert machine.memory.sub0_rom is not None
    assert machine.memory.sub0_rom[0] == 0xAB


# ---------------------------------------------------------------------------
# keyboard_type resolution (ppi8255 device default + per-machine override)
# ---------------------------------------------------------------------------

def test_keyboard_type_defaults_to_int_from_real_config() -> None:
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec("cbios_msx2", Path("config"), reg, Path("."))
    assert spec.keyboard_type is KeyboardLayout.INTERNATIONAL


def test_keyboard_type_override_jp_from_real_config() -> None:
    reg = load_device_registry(Path("config"))
    for mid in ("cbios_msx1_jp", "cbios_msx2_jp"):
        spec = load_machine_spec(mid, Path("config"), reg, Path("."))
        assert spec.keyboard_type is KeyboardLayout.JAPANESE, mid


# ---------------------------------------------------------------------------
# printer port form resolution
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("machine_id", "form"),
    [
        ("hb_10", PrinterPortForm.PLAIN),
        ("hb_10_64k", PrinterPortForm.PLAIN),
        ("hb_f1xd", PrinterPortForm.S1985),
        ("hb_f1xd_256k", PrinterPortForm.S1985),
        ("fs_a1f", PrinterPortForm.S1985),
        ("cbios_msx1", PrinterPortForm.NONE),
        ("cbios_msx1_br", PrinterPortForm.NONE),
        ("cbios_msx1_eu", PrinterPortForm.NONE),
        ("cbios_msx1_jp", PrinterPortForm.NONE),
        ("cbios_msx2", PrinterPortForm.NONE),
        ("cbios_msx2_br", PrinterPortForm.NONE),
        ("cbios_msx2_eu", PrinterPortForm.NONE),
        ("cbios_msx2_jp", PrinterPortForm.NONE),
    ],
)
def test_a_machine_declares_its_printer_port_form(
    machine_id: str, form: PrinterPortForm
) -> None:
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.printer_port is form


def test_an_unknown_printer_port_form_is_rejected(tmp_path: Path) -> None:
    source = Path("config/machines/hb_10.yaml").read_text(encoding="utf-8")
    config_dir = tmp_path / "config"
    _write(
        config_dir / "machines" / "hb_10.yaml",
        source.replace("overrides: { form: plain }", "overrides: { form: bidi }"),
    )
    (config_dir / "devices").mkdir()
    for path in Path("config/devices").glob("*.yaml"):
        (config_dir / "devices" / path.name).write_bytes(path.read_bytes())
    reg = load_device_registry(config_dir)
    with pytest.raises(MachineLoadError, match="bidi"):
        load_machine_spec("hb_10", config_dir, reg, tmp_path)


# ---------------------------------------------------------------------------
# mapper port form resolution (machine-loader "A machine declares its mapper
# port form")
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("machine_id", ["hb_f1xd", "hb_f1xd_256k", "fs_a1f"])
def test_s1985_machines_declare_the_s1985_form(machine_id: str) -> None:
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.mapper_io is MapperPortForm.S1985


@pytest.mark.parametrize(
    "machine_id",
    ["hb_10", "hb_10_64k", *sorted(p.stem for p in Path("config/machines").glob("cbios_*.yaml"))],
)
def test_other_machines_have_the_plain_form(machine_id: str) -> None:
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.mapper_io is MapperPortForm.PLAIN


def test_an_unknown_mapper_port_form_is_rejected(tmp_path: Path) -> None:
    source = Path("config/machines/hb_f1xd.yaml").read_text(encoding="utf-8")
    config_dir = tmp_path / "config"
    _write(
        config_dir / "machines" / "hb_f1xd.yaml",
        source.replace(
            "(verified on a real HB-F1XD).\n    overrides: { form: s1985 }",
            "(verified on a real HB-F1XD).\n    overrides: { form: s3527 }",
        ),
    )
    (config_dir / "devices").mkdir()
    for path in Path("config/devices").glob("*.yaml"):
        (config_dir / "devices" / path.name).write_bytes(path.read_bytes())
    reg = load_device_registry(config_dir)
    with pytest.raises(MachineLoadError, match="s3527"):
        load_machine_spec("hb_f1xd", config_dir, reg, tmp_path)


# ---------------------------------------------------------------------------
# PSG read-back form resolution (machine-loader "A machine declares its PSG
# read-back form")
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("machine_id", ["hb_f1xd", "hb_f1xd_256k", "fs_a1f"])
def test_s1985_machines_declare_the_ay8910_form(machine_id: str) -> None:
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.psg_read_back is PsgReadBack.AY8910


@pytest.mark.parametrize(
    "machine_id",
    ["hb_10", "hb_10_64k", *sorted(p.stem for p in Path("config/machines").glob("cbios_*.yaml"))],
)
def test_other_machines_have_the_ym2149_form(machine_id: str) -> None:
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.psg_read_back is PsgReadBack.YM2149


def test_an_unknown_psg_read_back_form_is_rejected(tmp_path: Path) -> None:
    source = Path("config/machines/hb_f1xd.yaml").read_text(encoding="utf-8")
    config_dir = tmp_path / "config"
    _write(
        config_dir / "machines" / "hb_f1xd.yaml",
        source.replace(
            "      read_back: ay8910\n",
            "      read_back: ym2413\n",
        ),
    )
    (config_dir / "devices").mkdir()
    for path in Path("config/devices").glob("*.yaml"):
        (config_dir / "devices" / path.name).write_bytes(path.read_bytes())
    reg = load_device_registry(config_dir)
    with pytest.raises(MachineLoadError, match="ym2413"):
        load_machine_spec("hb_f1xd", config_dir, reg, tmp_path)


# ---------------------------------------------------------------------------
# RTC read-back form resolution (machine-loader "A machine declares its RTC
# read-back form")
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("machine_id", ["hb_f1xd", "hb_f1xd_256k", "fs_a1f"])
def test_s1985_machines_declare_the_s1985_rtc_form(machine_id: str) -> None:
    # machine-loader "S1985 machines declare the s1985 RTC form".
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.rtc_read_back is RtcReadBack.S1985


@pytest.mark.parametrize(
    "machine_id",
    ["hb_10", "hb_10_64k", *sorted(p.stem for p in Path("config/machines").glob("cbios_*.yaml"))],
)
def test_other_machines_have_the_plain_rtc_form(machine_id: str) -> None:
    # machine-loader "Other machines have the plain RTC form".
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.rtc_read_back is RtcReadBack.PLAIN


def test_an_unknown_rtc_read_back_form_is_rejected(tmp_path: Path) -> None:
    # machine-loader "An unknown RTC read-back form is rejected".
    source = Path("config/machines/hb_f1xd.yaml").read_text(encoding="utf-8")
    config_dir = tmp_path / "config"
    _write(
        config_dir / "machines" / "hb_f1xd.yaml",
        source.replace("overrides: { read_back: s1985 }", "overrides: { read_back: mirror }"),
    )
    (config_dir / "devices").mkdir()
    for path in Path("config/devices").glob("*.yaml"):
        (config_dir / "devices" / path.name).write_bytes(path.read_bytes())
    reg = load_device_registry(config_dir)
    with pytest.raises(MachineLoadError, match="mirror"):
        load_machine_spec("hb_f1xd", config_dir, reg, tmp_path)


# ---------------------------------------------------------------------------
# PSG pin 6/7 read form resolution (machine-loader "A machine declares its
# PSG pin 6/7 read form")
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("machine_id", ["hb_f1xd", "hb_f1xd_256k", "fs_a1f"])
def test_s1985_machines_declare_the_gated_pin67_form(machine_id: str) -> None:
    # machine-loader "S1985 machines declare the gated pin 6/7 form".
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.psg_pin67_read is PsgPin67Read.GATED


@pytest.mark.parametrize("machine_id", ["hb_10", "hb_10_64k"])
def test_hb_10_machines_declare_the_gated_pin67_form(machine_id: str) -> None:
    # machine-loader "The HB-10 machines declare the gated pin 6/7 form".
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.psg_pin67_read is PsgPin67Read.GATED


@pytest.mark.parametrize(
    "machine_id",
    sorted(p.stem for p in Path("config/machines").glob("cbios_*.yaml")),
)
def test_other_machines_have_the_plain_pin67_form(machine_id: str) -> None:
    # machine-loader "Other machines have the plain pin 6/7 form".
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.psg_pin67_read is PsgPin67Read.PLAIN


def test_an_unknown_pin67_read_form_is_rejected(tmp_path: Path) -> None:
    # machine-loader "An unknown pin 6/7 read form is rejected".
    source = Path("config/machines/hb_f1xd.yaml").read_text(encoding="utf-8")
    config_dir = tmp_path / "config"
    _write(
        config_dir / "machines" / "hb_f1xd.yaml",
        source.replace("pin67_read: gated", "pin67_read: open"),
    )
    (config_dir / "devices").mkdir()
    for path in Path("config/devices").glob("*.yaml"):
        (config_dir / "devices" / path.name).write_bytes(path.read_bytes())
    reg = load_device_registry(config_dir)
    with pytest.raises(MachineLoadError, match="open"):
        load_machine_spec("hb_f1xd", config_dir, reg, tmp_path)


# ---------------------------------------------------------------------------
# PSG keyboard layout resolution (machine-loader "A machine declares its PSG
# keyboard layout")
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("machine_id", ["hb_10", "hb_10_64k"])
def test_hb_10_machines_declare_the_50on_layout(machine_id: str) -> None:
    # machine-loader "HB-10 machines declare the 50on layout".
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.psg_keyboard_layout is PsgKeyboardLayout.FIFTY_ON


@pytest.mark.parametrize(
    "machine_id",
    ["hb_f1xd", "hb_f1xd_256k", "fs_a1f"]
    + sorted(p.stem for p in Path("config/machines").glob("cbios_*.yaml")),
)
def test_other_machines_have_the_jis_layout(machine_id: str) -> None:
    # machine-loader "Other machines have the jis layout".
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    assert spec.psg_keyboard_layout is PsgKeyboardLayout.JIS


def test_an_unknown_keyboard_layout_is_rejected(tmp_path: Path) -> None:
    # machine-loader "An unknown keyboard layout is rejected".
    source = Path("config/machines/hb_10.yaml").read_text(encoding="utf-8")
    config_dir = tmp_path / "config"
    _write(
        config_dir / "machines" / "hb_10.yaml",
        source.replace("keyboard_layout: 50on", "keyboard_layout: ansi"),
    )
    (config_dir / "devices").mkdir()
    for path in Path("config/devices").glob("*.yaml"):
        (config_dir / "devices" / path.name).write_bytes(path.read_bytes())
    reg = load_device_registry(config_dir)
    with pytest.raises(MachineLoadError, match="ansi"):
        load_machine_spec("hb_10", config_dir, reg, tmp_path)


# ---------------------------------------------------------------------------
# ppi_control_read resolution (ppi8255 device default + per-machine override)
# ---------------------------------------------------------------------------

def test_ppi_control_read_defaults_to_control_from_real_config() -> None:
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec("cbios_msx2", Path("config"), reg, Path("."))
    assert spec.ppi_control_read is PpiControlRead.CONTROL


def test_ppi_control_read_open_bus_for_s1985_machines() -> None:
    reg = load_device_registry(Path("config"))
    for mid in ("hb_f1xd", "hb_f1xd_256k", "fs_a1f"):
        spec = load_machine_spec(mid, Path("config"), reg, Path("."))
        assert spec.ppi_control_read is PpiControlRead.OPEN_BUS, mid


def test_ppi_control_read_bus_latch_for_s3527_machines() -> None:
    reg = load_device_registry(Path("config"))
    for mid in ("hb_10", "hb_10_64k"):
        spec = load_machine_spec(mid, Path("config"), reg, Path("."))
        assert spec.ppi_control_read is PpiControlRead.BUS_LATCH, mid


def _ppi_control_read_machine(
    tmp_path: Path, override: str, key: str = "control_read"
) -> tuple[Path, dict]:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "devices" / "ppi8255.yaml",
        "id: ppi8255\ntype: io_device\nimplemented: true\n"
        "io_ports: [0xA8]\nkeyboard_type: int\ncontrol_read: control\n",
    )
    registry = load_device_registry(config_dir)
    yaml_text = _msx1_yaml_with_extra_ref("ppi8255").replace(
        "- ref: ppi8255",
        f"- ref: ppi8255\n    overrides: {{{key}: {override}}}",
    )
    _write(config_dir / "machines" / "test_msx1.yaml", yaml_text)
    return config_dir, registry


def test_ppi_control_read_override_reaches_the_ppi(tmp_path: Path) -> None:
    config_dir, registry = _ppi_control_read_machine(tmp_path, "open_bus")
    spec = load_machine_spec("test_msx1", config_dir, registry, tmp_path)
    assert spec.ppi_control_read is PpiControlRead.OPEN_BUS
    machine = build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K)
    assert machine.ppi is not None
    machine.ppi.write_port(0xAB, 0x82)
    assert machine.ppi.read_port(0xAB) == 0xFF


def test_ppi_control_read_unknown_value_raises(tmp_path: Path) -> None:
    config_dir, registry = _ppi_control_read_machine(tmp_path, "no_way")
    with pytest.raises(MachineLoadError, match="control_read must be one of"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def test_ppi_former_control_readback_key_raises(tmp_path: Path) -> None:
    config_dir, registry = _ppi_control_read_machine(
        tmp_path, "false", key="control_readback"
    )
    with pytest.raises(MachineLoadError, match="replaced by control_read"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def test_ppi_former_control_readback_key_in_device_file_raises(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "devices" / "ppi8255.yaml",
        "id: ppi8255\ntype: io_device\nimplemented: true\n"
        "io_ports: [0xA8]\nkeyboard_type: int\ncontrol_readback: true\n",
    )
    registry = load_device_registry(config_dir)
    _write(config_dir / "machines" / "test_msx1.yaml", _msx1_yaml_with_extra_ref("ppi8255"))
    with pytest.raises(MachineLoadError, match="replaced by control_read"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def test_load_machine_spec_string_slot_keys(tmp_path: Path) -> None:
    # Slot-map keys may arrive as strings (quoted YAML / JSON). They must be
    # normalised to int so slot 0 (main ROM) and slot 3 (RAM) still resolve.
    config_dir, registry = _full_registry(tmp_path)
    yaml_text = textwrap.dedent("""\
    schema_version: 1
    id: test_msx1
    name: "Test MSX1"
    generation: msx1
    rom_base: roms/fake
    cpu: {type: z80a, clock_mhz: 3.579545}
    slots:
      primary:
        "0":
          content:
            - rom:
                file: main.rom
                size_kb: 32
                pages: [0, 1]
                sha1: null
        "3":
          type: ram
          size_kb: 64
          mapper: none
    builtin_devices:
      - ref: psg_ay8910
    default_extensions: []
    """)
    _write(config_dir / "machines" / "test_msx1.yaml", yaml_text)
    spec = load_machine_spec("test_msx1", config_dir, registry, tmp_path)
    assert spec.main_rom_entry.file == "main.rom"  # slot 0 resolved
    assert spec.ram_size_kb == 64                  # slot 3 resolved


def test_m1_wait_states_absent_defaults_to_zero(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(config_dir / "machines" / "test_msx1.yaml", _msx1_machine_yaml())
    spec = load_machine_spec("test_msx1", config_dir, registry, tmp_path)
    assert spec.m1_wait_states == 0


def test_m1_wait_states_read_from_cpu_block(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    yaml_text = _msx1_machine_yaml().replace(
        "clock_mhz: 3.579545",
        "clock_mhz: 3.579545\n      m1_wait_states: 1",
    )
    _write(config_dir / "machines" / "test_msx1.yaml", yaml_text)
    spec = load_machine_spec("test_msx1", config_dir, registry, tmp_path)
    assert spec.m1_wait_states == 1


# ---------------------------------------------------------------------------
# Invalid keyboard_type override is rejected (allium A-2 regression guard —
# the old spec modelled the `??` default-fallback chain as swallowing an
# out-of-enum value into null; the real loader has always rejected it
# unconditionally instead)
# ---------------------------------------------------------------------------


def test_keyboard_type_invalid_override_raises(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "devices" / "ppi8255.yaml",
        "id: ppi8255\ntype: io_device\nimplemented: true\n"
        "io_ports: [0xA8]\nkeyboard_type: int\n",
    )
    registry = load_device_registry(config_dir)
    yaml_text = _msx1_yaml_with_extra_ref("ppi8255").replace(
        "- ref: ppi8255",
        "- ref: ppi8255\n    overrides: {keyboard_type: de}",
    )
    _write(config_dir / "machines" / "test_msx1.yaml", yaml_text)
    with pytest.raises(MachineLoadError, match="must be 'int' or 'jp'"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def test_keyboard_type_null_override_is_rejected_not_defaulted(tmp_path: Path) -> None:
    """An explicit `keyboard_type: null` override is a declared-but-invalid
    value, not "no override" — it must be rejected, not silently fall back
    to the device's default."""
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "devices" / "ppi8255.yaml",
        "id: ppi8255\ntype: io_device\nimplemented: true\n"
        "io_ports: [0xA8]\nkeyboard_type: int\n",
    )
    registry = load_device_registry(config_dir)
    yaml_text = _msx1_yaml_with_extra_ref("ppi8255").replace(
        "- ref: ppi8255",
        "- ref: ppi8255\n    overrides: {keyboard_type: null}",
    )
    _write(config_dir / "machines" / "test_msx1.yaml", yaml_text)
    with pytest.raises(MachineLoadError, match="must be 'int' or 'jp'"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


# ---------------------------------------------------------------------------
# Resolved keyboard_type reaches the built Machine's keyboard_layout (allium B-6)
# ---------------------------------------------------------------------------


def test_build_machine_keyboard_type_reaches_machine(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "devices" / "ppi8255.yaml",
        "id: ppi8255\ntype: io_device\nimplemented: true\n"
        "io_ports: [0xA8]\nkeyboard_type: int\n",
    )
    registry = load_device_registry(config_dir)
    yaml_text = _msx1_yaml_with_extra_ref("ppi8255").replace(
        "- ref: ppi8255",
        "- ref: ppi8255\n    overrides: {keyboard_type: jp}",
    )
    _write(config_dir / "machines" / "test_msx1.yaml", yaml_text)
    spec = load_machine_spec("test_msx1", config_dir, registry, tmp_path)
    assert spec.keyboard_type is KeyboardLayout.JAPANESE
    machine = build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K)
    assert machine.keyboard_layout is KeyboardLayout.JAPANESE


# ---------------------------------------------------------------------------
# _parse_slot0 role assignment: single scan, main checked before logo
# (allium A-1 — a block claiming both a main page and page 2 is main only,
# never both main and logo, and never logo-only)
# ---------------------------------------------------------------------------


def test_parse_slot0_entry_claiming_main_and_logo_pages_is_main_only() -> None:
    slot0 = {
        "content": [
            {"rom": {"file": "combo.rom", "size_kb": 48, "pages": [0, 1, 2]}},
        ],
    }
    main_rom, logo_rom, ram_entry = _parse_slot0(slot0, "test")
    assert main_rom is not None
    assert main_rom.file == "combo.rom"
    assert logo_rom is None
    assert ram_entry is None


def test_parse_slot0_last_match_wins_for_each_role() -> None:
    slot0 = {
        "content": [
            {"rom": {"file": "main1.rom", "size_kb": 32, "pages": [0, 1]}},
            {"rom": {"file": "main2.rom", "size_kb": 32, "pages": [0, 1]}},
        ],
    }
    main_rom, _logo_rom, _ram_entry = _parse_slot0(slot0, "test")
    assert main_rom is not None
    assert main_rom.file == "main2.rom"


# ---------------------------------------------------------------------------
# Slot 0 flat RAM (e.g. Sony HB-10: 32 KB main ROM in pages 0-1, 16 KB RAM in
# page 3) -- coexists with the ROM content items above; see
# the memory-slot-bus spec's "Slot 0 MAY host flat RAM at a
# configured page" Requirement.
# ---------------------------------------------------------------------------


def test_parse_slot0_ram_entry_coexists_with_rom() -> None:
    slot0 = {
        "content": [
            {"rom": {"file": "main.rom", "size_kb": 32, "pages": [0, 1]}},
            {"ram": {"size_kb": 16, "pages": [3]}},
        ],
    }
    main_rom, logo_rom, ram_entry = _parse_slot0(slot0, "test")
    assert main_rom is not None
    assert main_rom.file == "main.rom"
    assert logo_rom is None
    assert ram_entry is not None
    assert ram_entry.size_kb == 16
    assert ram_entry.page == 3


def test_parse_slot0_no_ram_entry_defaults_to_none() -> None:
    slot0 = {
        "content": [
            {"rom": {"file": "main.rom", "size_kb": 32, "pages": [0, 1]}},
        ],
    }
    _main_rom, _logo_rom, ram_entry = _parse_slot0(slot0, "test")
    assert ram_entry is None


def test_parse_slot0_ram_entry_with_two_pages_raises() -> None:
    slot0 = {
        "content": [
            {"rom": {"file": "main.rom", "size_kb": 32, "pages": [0, 1]}},
            {"ram": {"size_kb": 32, "pages": [2, 3]}},
        ],
    }
    with pytest.raises(MachineLoadError):
        _parse_slot0(slot0, "test")


def test_parse_slot0_duplicate_ram_entry_raises() -> None:
    slot0 = {
        "content": [
            {"rom": {"file": "main.rom", "size_kb": 32, "pages": [0, 1]}},
            {"ram": {"size_kb": 16, "pages": [2]}},
            {"ram": {"size_kb": 16, "pages": [3]}},
        ],
    }
    with pytest.raises(MachineLoadError):
        _parse_slot0(slot0, "test")


# ---------------------------------------------------------------------------
# Flat (non-mapper) RAM sub-slot resolution: last declared sub-slot wins
# (slots.allium 1.1 — unlike SUB ROM/FDC, which are first-match-wins
# via an `if result.X is None` guard, flat_ram_subslot is assigned
# unconditionally on every `type: ram` sub-slot, msx/machine_loader.py:710-712)
# ---------------------------------------------------------------------------


def test_parse_slot3_msx2_flat_ram_last_declared_subslot_wins() -> None:
    slot3 = {
        "expanded": True,
        "secondary": {
            1: {"type": "ram", "size_kb": 64},
            3: {"type": "ram", "size_kb": 64},
        },
    }
    result = _parse_slot3_msx2(slot3, "test")
    assert result.flat_ram_subslot == 3


# ---------------------------------------------------------------------------
# RAM mapper size resolution (machine-loader "MachineSpec resolves MSX2 slot 3
# sub-ROM and RAM mapper")
# ---------------------------------------------------------------------------


def test_parse_slot3_msx2_mapper_standard_defaults_to_128kb() -> None:
    slot3 = {"expanded": True, "secondary": {2: {"type": "ram", "mapper": "standard"}}}
    result = _parse_slot3_msx2(slot3, "test")
    assert result.has_ram_mapper is True
    assert result.ram_mapper_size_kb == 128


def test_parse_slot3_msx2_mapper_standard_honours_declared_size() -> None:
    slot3 = {
        "expanded": True,
        "secondary": {2: {"type": "ram", "mapper": "standard", "size_kb": 256}},
    }
    result = _parse_slot3_msx2(slot3, "test")
    assert result.ram_mapper_size_kb == 256


def test_parse_slot3_msx2_mapper_standard_non_expanded_honours_declared_size() -> None:
    slot3 = {"mapper": "standard", "size_kb": 512}
    result = _parse_slot3_msx2(slot3, "test")
    assert result.has_ram_mapper is True
    assert result.ram_mapper_size_kb == 512


def test_parse_slot3_msx2_records_the_mapper_subslot() -> None:
    # machine-loader "Mapper RAM sub-slot still resolved".
    slot3 = {
        "expanded": True,
        "secondary": {2: {"type": "ram", "mapper": "standard", "size_kb": 128}},
    }
    result = _parse_slot3_msx2(slot3, "test")
    assert result.has_ram_mapper is True
    assert result.ram_mapper_subslot == 2
    assert result.flat_ram_subslot is None


def test_parse_slot3_msx2_non_expanded_mapper_has_no_subslot() -> None:
    # machine-loader "A non-expanded mapper slot 3 records no mapper sub-slot".
    result = _parse_slot3_msx2({"mapper": "standard", "size_kb": 128}, "test")
    assert result.has_ram_mapper is True
    assert result.ram_mapper_subslot is None


def test_parse_slot3_msx2_mapper_and_sub_rom_in_one_subslot_rejected() -> None:
    slot3 = {
        "expanded": True,
        "secondary": {0: {
            "type": "ram", "mapper": "standard", "size_kb": 128,
            "content": [{"rom": {"file": "sub.rom", "size_kb": 16, "pages": [0]}}],
        }},
    }
    with pytest.raises(
        MachineLoadError, match="RAM mapper and SUB ROM both declared in sub-slot 0"
    ):
        _parse_slot3_msx2(slot3, "test")


def test_parse_slot3_msx2_mapper_and_fdc_in_one_subslot_rejected() -> None:
    slot3 = {
        "expanded": True,
        "secondary": {1: {
            "type": "ram", "mapper": "standard", "size_kb": 128,
            "fdc": {
                "ref": "fdc_wd2793", "controller": "wd2793", "connection_style": "sony",
                "drives": 1, "rom": {"file": "disk.rom", "size_kb": 16, "pages": [1]},
            },
        }},
    }
    with pytest.raises(MachineLoadError, match="RAM mapper and fdc both declared in sub-slot 1"):
        _parse_slot3_msx2(slot3, "test")


def test_parse_slot3_msx2_mapper_standard_invalid_size_rejected() -> None:
    slot3 = {
        "expanded": True,
        "secondary": {2: {"type": "ram", "mapper": "standard", "size_kb": 100}},
    }
    with pytest.raises(MachineLoadError, match="size_kb.*100"):
        _parse_slot3_msx2(slot3, "test")


def test_parse_slot3_msx2_mapper_standard_non_expanded_invalid_size_rejected() -> None:
    # Same _check_ram_mapper_size_kb helper as the expanded case above, but
    # reached through the non-expanded `mapper: standard` call site.
    slot3 = {"mapper": "standard", "size_kb": 100}
    with pytest.raises(MachineLoadError, match="size_kb.*100"):
        _parse_slot3_msx2(slot3, "test")


def test_parse_slot3_msx2_flat_ram_size_not_validated_as_mapper_granularity() -> None:
    # A flat (non-mapper) RAM sub-slot's size_kb is unrelated to the RAM
    # mapper's 16KB-multiple granularity check -- RejectRamMapperSizeInvalid
    # only fires when a sub-slot actually declares `mapper: standard`.
    slot3 = {"expanded": True, "secondary": {3: {"type": "ram", "size_kb": 100}}}
    result = _parse_slot3_msx2(slot3, "test")
    assert result.has_ram_mapper is False
    assert result.flat_ram_subslot == 3
    assert result.flat_ram_size_kb == 100


# ---------------------------------------------------------------------------
# Malformed `content:` list items are silently skipped, not a crash
# (allium A-8 / code fix: _is_content_item_shape guard)
# ---------------------------------------------------------------------------


def test_parse_slot0_skips_non_mapping_content_item() -> None:
    slot0 = {"content": ["oops", {"rom": {"file": "main.rom", "size_kb": 32, "pages": [0, 1]}}]}
    main_rom, logo_rom, ram_entry = _parse_slot0(slot0, "test")
    assert main_rom is not None
    assert main_rom.file == "main.rom"
    assert logo_rom is None
    assert ram_entry is None


def test_parse_slot3_msx2_skips_non_mapping_content_item() -> None:
    slot3 = {
        "expanded": True,
        "secondary": {
            0: {"content": ["oops", {"rom": {"file": "sub.rom", "size_kb": 16, "pages": [0]}}]},
        },
    }
    result = _parse_slot3_msx2(slot3, "test")
    assert result.sub_rom is not None
    assert result.sub_rom.file == "sub.rom"


# ---------------------------------------------------------------------------
# Slot-3 validation order: sub_rom -> fdc -> flat_ram -> RAM-strategy
# exclusivity. When multiple violations coexist, the first one in this
# order is the one reported (allium A-6).
# ---------------------------------------------------------------------------


def test_slot3_multiple_violations_reports_sub_rom_out_of_range_first() -> None:
    slot3 = {
        "expanded": True,
        "secondary": {
            4: {"content": [{"rom": {"file": "sub.rom", "size_kb": 16, "pages": [0]}}]},
            0: {"mapper": "standard"},
            1: {"type": "ram", "size_kb": 64},
        },
    }
    with pytest.raises(MachineLoadError, match="SUB ROM sub-slot .* out of range"):
        _parse_slot3_msx2(slot3, "test")


# ---------------------------------------------------------------------------
# _parse_fdc: drives must be positive, not silently clamped
# (machine-loader "Zero or negative drive count is rejected")
# ---------------------------------------------------------------------------

_FDC_ROM = {"rom": {"file": "disk.rom", "size_kb": 16, "pages": [1]}}
_FDC_ROM_SUBSLOT = {"fdc": _FDC_ROM}


def test_parse_fdc_rejects_zero_drives() -> None:
    sub_val = {"fdc": {**_FDC_ROM, "drives": 0}}
    with pytest.raises(MachineLoadError, match="drives must be positive"):
        _parse_fdc(sub_val, "test", 0)


def test_parse_fdc_rejects_negative_drives() -> None:
    sub_val = {"fdc": {**_FDC_ROM, "drives": -1}}
    with pytest.raises(MachineLoadError, match="drives must be positive"):
        _parse_fdc(sub_val, "test", 0)


# ---------------------------------------------------------------------------
# flat RAM colliding with SUB ROM's or the FDC's sub-slot is rejected;
# SUB ROM and FDC sharing a sub-slot (HB-F1XD's real layout) remains allowed
# (machine-loader "Loader resolves MSX2 slot 3 sub-slot layout")
# ---------------------------------------------------------------------------


def test_parse_slot3_msx2_flat_ram_colliding_with_sub_rom_rejected() -> None:
    slot3 = {
        "expanded": True,
        "secondary": {
            0: {
                "content": [{"rom": {"file": "sub.rom", "size_kb": 16, "pages": [0]}}],
                "type": "ram",
                "size_kb": 64,
            },
        },
    }
    with pytest.raises(MachineLoadError, match="flat RAM and SUB ROM both declared"):
        _parse_slot3_msx2(slot3, "test")


def test_parse_slot3_msx2_flat_ram_colliding_with_fdc_rejected() -> None:
    slot3 = {
        "expanded": True,
        "secondary": {
            0: {**_FDC_ROM_SUBSLOT, "type": "ram", "size_kb": 64},
        },
    }
    with pytest.raises(MachineLoadError, match="flat RAM and fdc both declared"):
        _parse_slot3_msx2(slot3, "test")


def test_parse_slot3_msx2_sub_rom_and_fdc_sharing_subslot_still_allowed() -> None:
    """HB-F1XD's real shape: SUB ROM and fdc share sub-slot 0, flat RAM is
    elsewhere -- must keep loading successfully."""
    slot3 = {
        "expanded": True,
        "secondary": {
            0: {
                "content": [{"rom": {"file": "sub.rom", "size_kb": 16, "pages": [0]}}],
                **_FDC_ROM_SUBSLOT,
            },
            3: {"type": "ram", "size_kb": 64},
        },
    }
    result = _parse_slot3_msx2(slot3, "test")
    assert result.sub_rom_subslot == 0
    assert result.fdc_subslot == 0
    assert result.flat_ram_subslot == 3


# ---------------------------------------------------------------------------
# _make_mapper / _require_scc raise MachineLoadError, not ValueError
# (allium A-4 / code fix regression guard)
# ---------------------------------------------------------------------------


def test_make_mapper_unknown_type_raises_machine_load_error() -> None:
    with pytest.raises(MachineLoadError, match="unknown mapper type"):
        _make_mapper("NotAMapper", None)


def test_require_scc_none_raises_machine_load_error() -> None:
    with pytest.raises(MachineLoadError, match="requires an SCC instance"):
        _require_scc(None)


def test_make_mapper_konami_scc_without_scc_raises_machine_load_error() -> None:
    with pytest.raises(MachineLoadError, match="requires an SCC instance"):
        _make_mapper("KonamiSCC", bytes(0x4000), scc=None)


# ---------------------------------------------------------------------------
# logo_override bypasses disk loading entirely (allium B-1)
# ---------------------------------------------------------------------------


def test_build_machine_logo_override_bypasses_disk(tmp_path: Path) -> None:
    spec = _make_msx1_spec(tmp_path)
    # spec.logo_rom_entry is None (msx1 fixture declares no page-2 ROM) — set
    # one by hand so the override path has a file to bypass.
    spec.logo_rom_entry = RomEntry(
        file="nonexistent_logo.rom", size_kb=32, pages=[2], sha1=None
    )
    custom_logo = bytes([0xCD] + [0x00] * 32767)
    machine = build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K, logo_override=custom_logo)
    assert machine.memory.extrom is not None
    assert machine.memory.extrom[0] == 0xCD


# ---------------------------------------------------------------------------
# Real config/machines/cbios_msx2*.yaml keep their pre-existing 128 KB RAM
# mapper resolution unchanged now that size_kb is configurable
# (machine-loader "mapper: standard sub-slot defaults to 128 KB")
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parent.parent
_REPO_CONFIG = _REPO_ROOT / "config"


@pytest.mark.parametrize(
    "machine_id", ["cbios_msx2", "cbios_msx2_jp", "cbios_msx2_eu", "cbios_msx2_br"]
)
def test_real_cbios_msx2_machines_resolve_128kb_ram_mapper(machine_id: str) -> None:
    registry = load_device_registry(_REPO_CONFIG)
    spec = load_machine_spec(machine_id, _REPO_CONFIG, registry, _REPO_ROOT)
    assert spec.has_ram_mapper is True
    assert spec.ram_mapper_size_kb == 128
    machine = build_machine_from_spec(
        spec, bios_override=_FAKE_ROM_32K, extrom_override=_FAKE_ROM_32K
    )
    assert machine.memory.ram_mapper is not None
    assert len(machine.memory.ram_mapper.ram) == 131072


# ---------------------------------------------------------------------------
# Machine-level io_device (machine-loader "Machine YAML declares a
# machine-level global I/O device"): a global
# I/O device (kanji_rom) declared directly on a machine's own YAML, decoupled
# from --extension's overlay-only io_device (see tests/test_cli_hbi_j1.py for
# the overlay-side coverage of the same device kind).
# ---------------------------------------------------------------------------

_KANJI_FONT_ROM_SIZE = 131072  # 128 KB, JIS level 1 only


def _msx1_yaml_with_io_device(device: str = "kanji_rom", rom_block: str | None = None) -> str:
    if rom_block is None:
        rom_block = "\n      rom:\n        file: kanjifont.rom\n        size_kb: 128"
    return textwrap.dedent(f"""\
    schema_version: 1
    id: test_msx1
    name: "Test MSX1"
    generation: msx1
    rom_base: roms/fake
    cpu:
      type: z80a
      clock_mhz: 3.579545
    slots:
      primary:
        0:
          content:
            - rom:
                file: main.rom
                size_kb: 32
                pages: [0, 1]
                sha1: null
        1: {{type: cartridge}}
        2: {{type: cartridge}}
        3:
          type: ram
          size_kb: 32
          mapper: none
    builtin_devices:
      - ref: psg_ay8910
    io_device:
      device: {device}{rom_block}
    default_extensions: []
    """)


def test_load_machine_spec_io_device_resolves(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(config_dir / "machines" / "test_msx1.yaml", _msx1_yaml_with_io_device())
    spec = load_machine_spec("test_msx1", config_dir, registry, tmp_path)
    assert spec.io_device is not None
    assert spec.io_device.device == "kanji_rom"
    assert spec.io_device.rom_entry is not None
    assert spec.io_device.rom_entry.file == "kanjifont.rom"


def test_load_machine_spec_no_io_device_key_is_none(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(config_dir / "machines" / "test_msx1.yaml", _msx1_machine_yaml())
    spec = load_machine_spec("test_msx1", config_dir, registry, tmp_path)
    assert spec.io_device is None


def test_load_machine_spec_io_device_unknown_device_rejected(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "machines" / "test_msx1.yaml",
        _msx1_yaml_with_io_device(device="totally_unknown_device"),
    )
    with pytest.raises(MachineLoadError, match="unrecognized 'device'"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def test_load_machine_spec_io_device_missing_rom_block_rejected(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "machines" / "test_msx1.yaml",
        _msx1_yaml_with_io_device(rom_block=""),
    )
    with pytest.raises(MachineLoadError, match="requires a 'rom' entry"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def _msx1_yaml_with_raw_io_device(io_device_yaml: str) -> str:
    return textwrap.dedent(f"""\
    schema_version: 1
    id: test_msx1
    name: "Test MSX1"
    generation: msx1
    rom_base: roms/fake
    cpu:
      type: z80a
      clock_mhz: 3.579545
    slots:
      primary:
        0:
          content:
            - rom:
                file: main.rom
                size_kb: 32
                pages: [0, 1]
                sha1: null
        1: {{type: cartridge}}
        2: {{type: cartridge}}
        3:
          type: ram
          size_kb: 32
          mapper: none
    builtin_devices:
      - ref: psg_ay8910
    {io_device_yaml}
    default_extensions: []
    """)


def test_load_machine_spec_io_device_not_a_mapping_rejected(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "machines" / "test_msx1.yaml",
        _msx1_yaml_with_raw_io_device("io_device: kanji_rom"),
    )
    with pytest.raises(MachineLoadError, match="expected a YAML mapping"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def test_load_machine_spec_io_device_missing_device_field_rejected(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "machines" / "test_msx1.yaml",
        _msx1_yaml_with_raw_io_device(
            "io_device:\n      rom:\n        file: kanjifont.rom\n        size_kb: 128"
        ),
    )
    with pytest.raises(MachineLoadError, match="missing required field 'device'"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def test_load_machine_spec_io_device_rom_block_not_a_mapping_rejected(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "machines" / "test_msx1.yaml",
        _msx1_yaml_with_raw_io_device(
            "io_device:\n      device: kanji_rom\n      rom: [1, 2, 3]"
        ),
    )
    with pytest.raises(MachineLoadError, match="missing required 'rom' entry"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def test_build_machine_wires_machine_declared_kanji_device(tmp_path: Path) -> None:
    rom_dir = tmp_path / "kanji_rom_dir"
    rom_dir.mkdir()
    (rom_dir / "kanjifont.rom").write_bytes(bytes(_KANJI_FONT_ROM_SIZE))
    spec = dataclasses.replace(
        _make_msx1_spec(tmp_path),
        io_device=ExpandedSubslotDevice(
            device="kanji_rom", rom_base_dir=rom_dir,
            rom_entry=RomEntry(file="kanjifont.rom", size_kb=128, pages=[]),
        ),
    )
    machine = build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K)
    assert isinstance(machine.kanji, KanjiRom)


def test_build_machine_missing_machine_declared_kanji_rom_raises_naming_file(
    tmp_path: Path,
) -> None:
    rom_dir = tmp_path / "kanji_rom_dir"
    rom_dir.mkdir()
    spec = dataclasses.replace(
        _make_msx1_spec(tmp_path),
        io_device=ExpandedSubslotDevice(
            device="kanji_rom", rom_base_dir=rom_dir,
            rom_entry=RomEntry(file="kanjifont.rom", size_kb=128, pages=[]),
        ),
    )
    with pytest.raises(MachineLoadError, match="kanjifont.rom"):
        build_machine_from_spec(spec, bios_override=_FAKE_ROM_32K)


def test_build_machine_machine_declared_and_overlay_io_device_conflict(
    tmp_path: Path,
) -> None:
    machine_rom_dir = tmp_path / "kanji_rom_dir"
    machine_rom_dir.mkdir()
    (machine_rom_dir / "kanjifont.rom").write_bytes(bytes(_KANJI_FONT_ROM_SIZE))
    # MSX2: an expanded extension overlay has no MSX1 counterpart (see
    # cart-extension-overlay's "Expanded extension overlay requires an MSX2
    # base machine" Requirement) -- unrelated to the io_device conflict this
    # test targets, but ExpandedExtensionOverlay's empty `subslots={}` still
    # goes through _wire_expanded_overlay, which now checks generation first.
    spec = dataclasses.replace(
        _make_msx2_spec(tmp_path),
        io_device=ExpandedSubslotDevice(
            device="kanji_rom", rom_base_dir=machine_rom_dir,
            rom_entry=RomEntry(file="kanjifont.rom", size_kb=128, pages=[]),
        ),
    )
    overlay_rom_dir = tmp_path / "overlay_kanji_rom_dir"
    overlay_rom_dir.mkdir()
    (overlay_rom_dir / "kanjifont.rom").write_bytes(bytes(_KANJI_FONT_ROM_SIZE))
    overlay = ExpandedExtensionOverlay(
        subslots={},
        io_device=ExpandedSubslotDevice(
            device="kanji_rom", rom_base_dir=overlay_rom_dir,
            rom_entry=RomEntry(file="kanjifont.rom", size_kb=128, pages=[]),
        ),
    )
    with pytest.raises(MachineLoadError, match="cannot coexist"):
        build_machine_from_spec(
            spec, bios_override=_FAKE_ROM_32K, extrom_override=_FAKE_ROM_32K,
            extension_overlay2=overlay,
        )


@pytest.mark.parametrize("pages", [[4], [-1]])
def test_parse_slot0_ram_page_out_of_range_raises(pages: list[int]) -> None:
    slot0 = {"content": [{"ram": {"size_kb": 16, "pages": pages}}]}
    with pytest.raises(MachineLoadError):
        _parse_slot0(slot0, "test")


@pytest.mark.parametrize("size_kb", [0, 8, 32])
def test_parse_slot0_ram_size_other_than_16k_raises(size_kb: int) -> None:
    slot0 = {"content": [{"ram": {"size_kb": size_kb, "pages": [3]}}]}
    with pytest.raises(MachineLoadError):
        _parse_slot0(slot0, "test")


def test_parse_slot0_page2_ram_with_page2_rom_raises() -> None:
    slot0 = {
        "content": [
            {"rom": {"file": "main.rom", "size_kb": 32, "pages": [0, 1]}},
            {"rom": {"file": "logo.rom", "size_kb": 16, "pages": [2]}},
            {"ram": {"size_kb": 16, "pages": [2]}},
        ],
    }
    with pytest.raises(MachineLoadError):
        _parse_slot0(slot0, "test")


def test_build_machine_msx2_slot0_ram_entry_reaches_memory(tmp_path: Path) -> None:
    spec = dataclasses.replace(
        _make_msx2_spec(tmp_path), slot0_ram_entry=Slot0RamEntry(size_kb=16, page=3)
    )
    machine = build_machine_from_spec(
        spec, bios_override=_FAKE_ROM_32K, extrom_override=_FAKE_ROM_32K
    )
    assert machine.memory.slot0_ram is not None
    assert len(machine.memory.slot0_ram) == 16 * 1024
    assert machine.memory.slot0_ram_page == 3


# ---------------------------------------------------------------------------
# Machine file shape checks (machine-config-loader RejectMachineFileNotAMapping,
# RejectMachineIdFilenameMismatch, RejectUnsupportedGeneration,
# RejectRomEntryWithoutFile)
# ---------------------------------------------------------------------------


def test_load_machine_spec_not_a_mapping(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(config_dir / "machines" / "test_msx1.yaml", "- schema_version: 1\n")
    with pytest.raises(MachineLoadError, match="expected a YAML mapping at top level"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def test_load_machine_spec_id_filename_mismatch(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "machines" / "other.yaml",
        _msx1_machine_yaml().replace("id: test_msx1", "id: test_msx1_x"),
    )
    with pytest.raises(MachineLoadError, match="does not match filename stem 'other'"):
        load_machine_spec("other", config_dir, registry, tmp_path)


def test_load_machine_spec_unsupported_generation(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "machines" / "test_msx1.yaml",
        _msx1_machine_yaml().replace("generation: msx1", "generation: msx3"),
    )
    with pytest.raises(MachineLoadError, match="unsupported generation 'msx3'"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


def test_load_machine_spec_rom_entry_without_file(tmp_path: Path) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(config_dir / "machines" / "test_msx1.yaml", _msx1_machine_yaml(main_file='""'))
    with pytest.raises(MachineLoadError, match="ROM entry missing required field 'file'"):
        load_machine_spec("test_msx1", config_dir, registry, tmp_path)


# ---------------------------------------------------------------------------
# machine-loader "The host checks its document with the core parser"
# ---------------------------------------------------------------------------


def test_a_yaml_value_outside_the_document_bounds_is_rejected_by_the_host(
    tmp_path: Path,
) -> None:
    config_dir, registry = _full_registry(tmp_path)
    _write(
        config_dir / "machines" / "test_msx1.yaml",
        _msx1_machine_yaml().replace(
            "clock_mhz: 3.579545", "clock_mhz: 3.579545\n      m1_wait_states: 16"
        ),
    )
    spec = load_machine_spec("test_msx1", config_dir, registry, tmp_path)
    with pytest.raises(MachineLoadError, match="machine 'Test MSX1': .*m1_wait_states"):
        load_machine_config(spec, bios_override=_FAKE_ROM_32K)


# ---------------------------------------------------------------------------
# Expanded overlay shape checks (load_extension_overlay)
# ---------------------------------------------------------------------------


def _write_expanded_overlay(tmp_path: Path, body: str) -> Path:
    config_dir = tmp_path / "config"
    _write(
        config_dir / "extensions" / "bad.yaml",
        "schema_version: 1\nid: bad\noverlay: true\nshape: expanded\nslot: 2\n" + body,
    )
    return config_dir


def test_expanded_overlay_subslots_without_an_integer_key_rejected(tmp_path: Path) -> None:
    # machine-loader "A subslots mapping with no sub-slot index is rejected".
    config_dir = _write_expanded_overlay(tmp_path, "subslots:\n  a: {device: ram_mapper}\n")
    with pytest.raises(MachineLoadError, match="missing required 'subslots' mapping"):
        load_extension_overlay("bad", config_dir, tmp_path)


def test_expanded_overlay_subslot_not_a_mapping_rejected(tmp_path: Path) -> None:
    config_dir = _write_expanded_overlay(tmp_path, "subslots:\n  0: ram_mapper\n")
    with pytest.raises(MachineLoadError, match="subslot 0: expected a YAML mapping"):
        load_extension_overlay("bad", config_dir, tmp_path)


def test_expanded_overlay_subslot_without_device_rejected(tmp_path: Path) -> None:
    config_dir = _write_expanded_overlay(tmp_path, "subslots:\n  0: {size_kb: 512}\n")
    with pytest.raises(MachineLoadError, match="subslot 0: missing required field 'device'"):
        load_extension_overlay("bad", config_dir, tmp_path)


def test_expanded_overlay_io_device_not_a_mapping_rejected(tmp_path: Path) -> None:
    config_dir = _write_expanded_overlay(
        tmp_path,
        "subslots:\n  0: {device: ram_mapper, size_kb: 512}\nio_device: kanji_rom\n",
    )
    with pytest.raises(MachineLoadError, match="io_device: expected a YAML mapping"):
        load_extension_overlay("bad", config_dir, tmp_path)


def test_expanded_overlay_io_device_without_device_rejected(tmp_path: Path) -> None:
    config_dir = _write_expanded_overlay(
        tmp_path,
        "subslots:\n  0: {device: ram_mapper, size_kb: 512}\nio_device: {rom: {file: k.rom}}\n",
    )
    with pytest.raises(MachineLoadError, match="io_device: missing required field 'device'"):
        load_extension_overlay("bad", config_dir, tmp_path)


# ---------------------------------------------------------------------------
# Audio output levels (machine-loader "A machine declares its audio output
# levels")
# ---------------------------------------------------------------------------

def _audio_values(machine_id: str) -> tuple[int, int]:
    reg = load_device_registry(Path("config"))
    spec = load_machine_spec(machine_id, Path("config"), reg, Path("."))
    return spec.cartridge_sound_gain, spec.audio_lowpass_hz


@pytest.mark.parametrize(
    "machine_id",
    ["hb_f1xd", "hb_f1xd_256k"]
    + sorted(p.stem for p in Path("config/machines").glob("cbios_msx2*.yaml")),
)
def test_msx2_machines_have_the_hb_f1xd_audio_levels(machine_id: str) -> None:
    # machine-loader "Machine values".
    assert _audio_values(machine_id) == (256, 19300)


@pytest.mark.parametrize(
    "machine_id",
    ["hb_10", "hb_10_64k"]
    + sorted(p.stem for p in Path("config/machines").glob("cbios_msx1*.yaml")),
)
def test_msx1_machines_have_the_hb_10_audio_levels(machine_id: str) -> None:
    # machine-loader "Machine values".
    assert _audio_values(machine_id) == (235, 20000)


def test_fs_a1f_has_its_audio_levels() -> None:
    # machine-loader "Machine values": +3.33 dB, not verified on real hardware.
    assert _audio_values("fs_a1f") == (376, 19300)


# ---------------------------------------------------------------------------
# PSG volume table (machine-loader "A machine declares its PSG volume table")
# ---------------------------------------------------------------------------

_HB_10_TABLE = (0, 11, 36, 59, 107, 154, 248, 340, 528, 711, 1088, 1454, 2218, 2968, 4549, 6144)
_HB_F1XD_TABLE = (0, 8, 26, 42, 77, 110, 180, 247, 385, 521, 809, 1093, 1696, 2325, 3940, 6144)
_AYUMI_TABLE = (0, 61, 89, 129, 189, 280, 396, 660, 778, 1259, 1795, 2291, 3026, 3903, 4950, 6144)


def _volume_table(machine_id: str) -> tuple[int, ...]:
    reg = load_device_registry(Path("config"))
    return load_machine_spec(machine_id, Path("config"), reg, Path(".")).psg_volume_table


@pytest.mark.parametrize(
    ("machine_id", "table"),
    [
        ("hb_10", _HB_10_TABLE),
        ("hb_10_64k", _HB_10_TABLE),
        ("hb_f1xd", _HB_F1XD_TABLE),
        ("hb_f1xd_256k", _HB_F1XD_TABLE),
        ("fs_a1f", _HB_F1XD_TABLE),
    ]
    + [(p.stem, _AYUMI_TABLE) for p in sorted(Path("config/machines").glob("cbios_*.yaml"))],
)
def test_machine_tables(machine_id: str, table: tuple[int, ...]) -> None:
    # machine-loader "Machine tables".
    assert _volume_table(machine_id) == table


def _copy_config_with_psg_overrides(tmp_path: Path, overrides: str) -> Path:
    """The config with hb_10's psg_ay8910 overrides replaced by `overrides`."""
    source = Path("config/machines/hb_10.yaml").read_text(encoding="utf-8")
    start = source.index("  - ref: psg_ay8910\n")
    end = source.index("  - ref: cassette_port\n")
    entry = "  - ref: psg_ay8910\n" + (f"    overrides: {overrides}\n" if overrides else "")
    config_dir = tmp_path / "config"
    _write(config_dir / "machines" / "hb_10.yaml", source[:start] + entry + source[end:])
    (config_dir / "devices").mkdir()
    for path in Path("config/devices").glob("*.yaml"):
        (config_dir / "devices" / path.name).write_bytes(path.read_bytes())
    return config_dir


def test_a_machine_without_volume_db_has_the_ayumi_table(tmp_path: Path) -> None:
    # machine-loader "A machine without volume_db has the ayumi table".
    config_dir = _copy_config_with_psg_overrides(tmp_path, "")
    spec = load_machine_spec("hb_10", config_dir, load_device_registry(config_dir), tmp_path)
    assert spec.psg_volume_table == _AYUMI_TABLE


_GOOD_DB = [-54.80, -44.71, -40.33, -35.18, -32.04, -27.87, -25.14, -21.32, -18.73, -15.04,
            -12.52, -8.85, -6.32, -2.61, 0]


@pytest.mark.parametrize(
    "values",
    [
        _GOOD_DB[1:],
        _GOOD_DB[:14] + [-1],
        _GOOD_DB[:5] + [-40] + _GOOD_DB[6:],
        ["x"] + _GOOD_DB[1:],
    ],
    ids=["14 numbers", "last -1", "decreasing", "not a number"],
)
def test_a_bad_volume_list_is_rejected(tmp_path: Path, values: list[object]) -> None:
    # machine-loader "A bad volume list is rejected".
    config_dir = _copy_config_with_psg_overrides(tmp_path, "{ volume_db: " + repr(values) + " }")
    reg = load_device_registry(config_dir)
    with pytest.raises(MachineLoadError, match="volume_db"):
        load_machine_spec("hb_10", config_dir, reg, tmp_path)


def test_an_override_volume_db_gives_the_table(tmp_path: Path) -> None:
    config_dir = _copy_config_with_psg_overrides(tmp_path, "{ volume_db: " + repr(_GOOD_DB) + " }")
    spec = load_machine_spec("hb_10", config_dir, load_device_registry(config_dir), tmp_path)
    assert spec.psg_volume_table == _HB_10_TABLE


def _copy_config_with_audio(tmp_path: Path, audio: str) -> Path:
    source = Path("config/machines/hb_10.yaml").read_text(encoding="utf-8")
    head = source[:source.index("\naudio:")]
    config_dir = tmp_path / "config"
    _write(config_dir / "machines" / "hb_10.yaml", head + "\n" + audio)
    (config_dir / "devices").mkdir()
    for path in Path("config/devices").glob("*.yaml"):
        (config_dir / "devices" / path.name).write_bytes(path.read_bytes())
    return config_dir


def test_a_machine_without_an_audio_block_has_the_defaults(tmp_path: Path) -> None:
    # machine-loader "A machine without an audio block has the defaults".
    config_dir = _copy_config_with_audio(tmp_path, "")
    spec = load_machine_spec("hb_10", config_dir, load_device_registry(config_dir), tmp_path)
    assert (spec.cartridge_sound_gain, spec.audio_lowpass_hz) == (256, 20000)


def test_an_out_of_range_low_pass_is_rejected(tmp_path: Path) -> None:
    # machine-loader "An out-of-range low-pass is rejected".
    config_dir = _copy_config_with_audio(tmp_path, "audio:\n  lowpass_hz: 22050\n")
    reg = load_device_registry(config_dir)
    with pytest.raises(MachineLoadError, match="22050"):
        load_machine_spec("hb_10", config_dir, reg, tmp_path)


def test_an_out_of_range_cartridge_gain_is_rejected(tmp_path: Path) -> None:
    config_dir = _copy_config_with_audio(tmp_path, "audio:\n  cartridge_gain_db: 13\n")
    reg = load_device_registry(config_dir)
    with pytest.raises(MachineLoadError, match="cartridge_gain_db"):
        load_machine_spec("hb_10", config_dir, reg, tmp_path)
