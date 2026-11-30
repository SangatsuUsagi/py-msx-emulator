"""FDC config resolution and Memory/Machine wiring."""
from __future__ import annotations

from pathlib import Path

import pytest

from host.machine_config import (
    _parse_fdc,
    _parse_slot3_msx2,
    build_machine_from_spec,
    load_device_registry,
    load_machine_config,
    load_machine_spec,
)
from msx.boundary import DiskMount, MediaId, MediaImage, RomImage
from msx.fdc.disk_image import DskDiskImage
from msx.fdc.interface import SonyPhilipsInterface
from msx.machine_loader import build_machine
from msx.machine_spec import FdcDef, MachineLoadError, MachineSpec, RomEntry

_ROOT = Path(__file__).resolve().parent.parent
_CONFIG = _ROOT / "config"
_2DD = 737280


# --- Loader resolution ---------------------------------------------------

def test_loader_resolves_fdc_from_hb_f1xd() -> None:
    registry = load_device_registry(_CONFIG)
    spec = load_machine_spec("hb_f1xd", _CONFIG, registry, _ROOT)
    assert spec.fdc is not None
    assert spec.fdc.controller == "wd2793"
    assert spec.fdc.connection_style == "sony"
    assert spec.fdc.drives == 1
    assert spec.fdc.disk_rom_entry.file == "hb-f1xd_disk.rom"


def test_cbios_msx2_has_no_fdc() -> None:
    registry = load_device_registry(_CONFIG)
    spec = load_machine_spec("cbios_msx2_jp", _CONFIG, registry, _ROOT)
    assert spec.fdc is None


@pytest.mark.parametrize(
    "machine_id",
    ["cbios_msx2", "cbios_msx2_jp", "cbios_msx2_br", "cbios_msx2_eu", "hb_f1xd"],
)
def test_every_msx2_machine_except_fs_a1f_defaults_both_roles_to_subslot_0(
    machine_id: str,
) -> None:
    """Permanent spec, not a temporary exclusion: every MSX2 machine except
    fs_a1f declares SUB ROM and the FDC (where present) in sub-slot 0, so both
    resolve to the loader's default (0). fs_a1f is the deliberate, permanent
    exception -- its real hardware wires SUB ROM into sub-slot 1 and the FDC
    into sub-slot 2 (config/machines/fs_a1f.yaml), and that non-default
    resolution is itself asserted as a permanent regression test in
    tests/test_machine_fs_a1f.py::test_loader_resolves_tc8566af_fdc."""
    registry = load_device_registry(_CONFIG)
    spec = load_machine_spec(machine_id, _CONFIG, registry, _ROOT)
    assert spec.sub_rom_subslot == 0
    assert spec.fdc_subslot == 0


def test_unknown_controller_rejected() -> None:
    sub0 = {"fdc": {"rom": {"file": "d.rom", "size_kb": 16, "pages": [1]},
                    "controller": "bogus"}}
    with pytest.raises(MachineLoadError, match="controller"):
        _parse_fdc(sub0, "test", 0)


def test_unknown_connection_style_rejected() -> None:
    sub0 = {"fdc": {"rom": {"file": "d.rom", "size_kb": 16, "pages": [1]},
                    "controller": "wd2793", "connection_style": "bogus"}}
    with pytest.raises(MachineLoadError, match="connection_style"):
        _parse_fdc(sub0, "test", 0)


def test_mismatched_controller_style_pair_rejected() -> None:
    """Each supported controller/connection_style is individually valid, but
    wd2793+tc8566af isn't a pair _build_fdc knows how to construct."""
    sub0 = {"fdc": {"rom": {"file": "d.rom", "size_kb": 16, "pages": [1]},
                    "controller": "wd2793", "connection_style": "tc8566af"}}
    with pytest.raises(MachineLoadError, match="does not support"):
        _parse_fdc(sub0, "test", 0)


def test_loader_resolves_fdc_from_fs_a1f() -> None:
    registry = load_device_registry(_CONFIG)
    spec = load_machine_spec("fs_a1f", _CONFIG, registry, _ROOT)
    assert spec.fdc is not None
    assert spec.fdc.controller == "tc8566af"
    assert spec.fdc.connection_style == "tc8566af"
    assert spec.fdc.drives == 1
    assert spec.fdc.disk_rom_entry.file == "fs-a1f_disk.rom"


def test_fdc_block_missing_rom_rejected() -> None:
    with pytest.raises(MachineLoadError, match="rom"):
        _parse_fdc({"fdc": {"controller": "wd2793"}}, "test", 0)


def test_sub_rom_and_fdc_default_to_subslot_0_when_combined() -> None:
    """hb_f1xd.yaml's existing shape: SUB ROM content and an fdc: block both
    declared in the same (sub-slot 0) secondary dict -- must resolve both
    indices to 0, unchanged from before this generalisation."""
    slot3 = {
        "expanded": True,
        "secondary": {
            0: {
                "content": [{"rom": {"file": "sub.rom", "size_kb": 16, "pages": [0]}}],
                "fdc": {
                    "rom": {"file": "disk.rom", "size_kb": 16, "pages": [1]},
                    "controller": "wd2793",
                    "connection_style": "sony",
                },
            },
            3: {"type": "ram", "size_kb": 64},
        },
    }
    result = _parse_slot3_msx2(slot3, "test")
    assert result.sub_rom is not None and result.sub_rom_subslot == 0
    assert result.fdc is not None and result.fdc_subslot == 0


def test_sub_rom_and_fdc_resolve_to_independent_subslots() -> None:
    """The FS-A1F's shape: SUB ROM in one secondary slot, the fdc:
    block in a different one -- each resolves to its own declared index."""
    slot3 = {
        "expanded": True,
        "secondary": {
            0: {"type": "ram", "size_kb": 64},
            1: {"content": [{"rom": {"file": "sub.rom", "size_kb": 16, "pages": [0]}}]},
            2: {
                "fdc": {
                    "rom": {"file": "disk.rom", "size_kb": 16, "pages": [1]},
                    "controller": "tc8566af",
                    "connection_style": "tc8566af",
                },
            },
        },
    }
    result = _parse_slot3_msx2(slot3, "test")
    assert result.sub_rom is not None and result.sub_rom_subslot == 1
    assert result.fdc is not None and result.fdc_subslot == 2
    assert result.flat_ram_subslot == 0


# --- Memory / Machine wiring (synthetic ROMs) ----------------------------

def _make_roms(tmp_path: Path) -> None:
    (tmp_path / "main.rom").write_bytes(bytes([0xC9]) + bytes(32768 - 1))
    (tmp_path / "sub.rom").write_bytes(bytes([0xAB]) + bytes(16384 - 1))
    (tmp_path / "disk.rom").write_bytes(bytes([0xC3]) + bytes(16384 - 1))


def _fdc_spec(tmp_path: Path) -> MachineSpec:
    return MachineSpec(
        name="test_fdc",
        generation="msx2",
        rom_base_dir=tmp_path,
        main_rom_entry=RomEntry(file="main.rom", size_kb=32, pages=[0, 1]),
        logo_rom_entry=None,
        sub_rom_entry=RomEntry(file="sub.rom", size_kb=16, pages=[0]),
        has_ram_mapper=False,
        ram_size_kb=32,
        has_v9938=True,
        has_rtc=True,
        flat_ram_subslot=3,
        flat_ram_size_kb=64,
        fdc=FdcDef(
            disk_rom_entry=RomEntry(file="disk.rom", size_kb=16, pages=[1]),
            controller="wd2793",
            connection_style="sony",
            drives=1,
        ),
    )


def test_build_wires_fdc_device(tmp_path: Path) -> None:
    _make_roms(tmp_path)
    machine = build_machine_from_spec(_fdc_spec(tmp_path))
    assert machine.fdc is not None
    assert machine.memory.fdc is machine.fdc


def test_wd2793_reads_the_machine_clock(tmp_path: Path) -> None:
    # Type I step times count machine cycles (fdc-wd2793 "Type I step timing").
    _make_roms(tmp_path)
    machine = build_machine_from_spec(_fdc_spec(tmp_path))
    assert isinstance(machine.fdc, SonyPhilipsInterface)
    assert machine.fdc.controller._clock is machine.clock


def test_disk_rom_and_registers_routed_through_memory(tmp_path: Path) -> None:
    _make_roms(tmp_path)
    machine = build_machine_from_spec(_fdc_spec(tmp_path))
    mem = machine.memory
    mem.set_slot_register(0xFF)  # all pages -> slot 3
    mem.set_sub_slot_reg(0x00)  # all pages -> sub-slot 0
    assert mem.read(0x4000) == 0xC3        # DISK ROM byte 0
    mem.write(0x7FF8, 0x80)                # COMMAND = READ SECTOR (routed via Memory)
    assert (mem.read(0x7FF8) & 0x80) != 0  # FDC STATUS: NOT_READY (no disk), no crash
    # SUB ROM in page 0 is still served, and the FDC is not consulted there.
    assert mem.read(0x0000) == 0xAB


def test_fdd1_mounts_into_drive_a(tmp_path: Path) -> None:
    _make_roms(tmp_path)
    dsk = tmp_path / "game.dsk"
    dsk.write_bytes(bytes(_2DD))
    machine = build_machine_from_spec(_fdc_spec(tmp_path), fdd1=dsk)
    assert machine.fdc is not None
    assert machine.fdc.drives[0].has_disk is True
    assert isinstance(machine.fdc.drives[0].image, DskDiskImage)


def _fdc_spec_two_drives(tmp_path: Path) -> MachineSpec:
    spec = _fdc_spec(tmp_path)
    spec.fdc = FdcDef(
        disk_rom_entry=spec.fdc.disk_rom_entry,
        controller=spec.fdc.controller,
        connection_style=spec.fdc.connection_style,
        drives=2,
    )
    return spec


def test_fdd2_alone_mounts_into_drive_b_not_a(tmp_path: Path) -> None:
    """`fdd_images` position is preserved positionally, not compacted: an
    unset fdd1 alongside a set fdd2 must leave drive A empty and mount into
    drive B (index 1) -- not shift fdd2's image down into drive A."""
    _make_roms(tmp_path)
    dsk = tmp_path / "game.dsk"
    dsk.write_bytes(bytes(_2DD))
    machine = build_machine_from_spec(_fdc_spec_two_drives(tmp_path), fdd1=None, fdd2=dsk)
    assert machine.fdc is not None
    assert machine.fdc.drives[0].has_disk is False
    assert machine.fdc.drives[1].has_disk is True
    assert isinstance(machine.fdc.drives[1].image, DskDiskImage)


def test_fdd2_on_single_drive_machine_is_skipped_by_the_host(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _make_roms(tmp_path)
    dsk = tmp_path / "b.dsk"
    dsk.write_bytes(bytes(_2DD))
    config = load_machine_config(_fdc_spec(tmp_path), fdd2=dsk).config
    assert [disk.drive for disk in config.disks] == []
    assert "only 1 drive" in capsys.readouterr().err


def test_build_rejects_a_disk_for_a_missing_drive(tmp_path: Path) -> None:
    # machine-loader "A disk for a missing drive is rejected".
    _make_roms(tmp_path)
    config = load_machine_config(_fdc_spec(tmp_path)).config
    config.disks = (DiskMount(1, bytes(_2DD)),)
    with pytest.raises(MachineLoadError, match=r"disk for drive 1 but the machine has 1 drive"):
        build_machine(config)


def test_two_disks_for_one_drive_are_rejected(tmp_path: Path) -> None:
    _make_roms(tmp_path)
    config = load_machine_config(_fdc_spec(tmp_path)).config
    config.disks = (DiskMount(0, bytes(_2DD)), DiskMount(0, bytes(_2DD)))
    with pytest.raises(MachineLoadError, match="two disks for drive 0"):
        build_machine(config)


def test_the_images_are_flat_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # machine-loader "The images are flat records".
    import hashlib

    monkeypatch.chdir(tmp_path)
    _make_roms(tmp_path)
    cartridge = bytes(range(256)) * 128
    sram_dir = tmp_path / "saves" / "sram"
    sram_dir.mkdir(parents=True)
    sha1 = hashlib.sha1(cartridge).hexdigest()
    (sram_dir / f"{sha1}.sram").write_bytes(bytes([0x5A]) * 2048)
    dsk = tmp_path / "a.dsk"
    dsk.write_bytes(bytes(_2DD))
    config = load_machine_config(
        _fdc_spec(tmp_path), cartridge1=cartridge, mapper1="ASCII8SRAM2", fdd1=dsk
    ).config
    for images in (config.roms, config.media, config.disks):
        assert isinstance(images, tuple) and images
    assert all(isinstance(rom, RomImage) for rom in config.roms)
    assert config.media == (MediaImage(MediaId.SLOT1_SRAM, bytes([0x5A]) * 2048),)
    assert config.disks == (DiskMount(0, bytes(_2DD), False),)
    for rom in config.roms:
        assert len(rom.sha1) == 40 and rom.sha1 == hashlib.sha1(rom.data).hexdigest()


def test_every_drive_of_a_four_drive_fdc_has_a_media_id(tmp_path: Path) -> None:
    # machine-core "Every drive of a four-drive FDC has a media id".
    _make_roms(tmp_path)
    spec = _fdc_spec(tmp_path)
    spec.fdc = FdcDef(
        disk_rom_entry=spec.fdc.disk_rom_entry,
        controller="tc8566af",
        connection_style="tc8566af",
        drives=4,
    )
    machine = build_machine_from_spec(spec)
    assert machine.fdc is not None
    assert len(machine.fdc.drives) == 4
    image = bytes([0x5A]) * _2DD
    machine.mount_disk(2, image, False)
    assert machine.read_media(MediaId.DRIVE_C) == image


@pytest.mark.parametrize("size", [100, 0])
def test_a_disk_of_a_bad_size_is_rejected(tmp_path: Path, size: int) -> None:
    # machine-core "A disk of a bad size is rejected".
    from msx.boundary import STATUS_BAD_CONFIG
    from msx.machine_loader import create_machine

    _make_roms(tmp_path)
    config = load_machine_config(_fdc_spec(tmp_path)).config
    config.disks = (DiskMount(0, bytes(size)),)
    result = create_machine(config)
    assert result.status == STATUS_BAD_CONFIG
    assert result.machine is None
    assert f"size {size}".encode() in result.error_text


def test_fdc_register_read_in_the_page_after_the_configured_page(
    tmp_path: Path,
) -> None:
    _make_roms(tmp_path)
    machine = build_machine_from_spec(_fdc_spec(tmp_path))
    mem = machine.memory
    mem.set_slot_register(0xFF)  # all pages -> slot 3
    mem.set_sub_slot_reg(0x00)  # all pages -> sub-slot 0
    assert mem.read(0xBFF8) == mem.read(0x7FF8)  # WD2793 STATUS via page 2
    assert mem.read(0x8000) == 0xFF  # no DISK ROM in page 2


def test_a_build_time_disk_carries_its_crc_error_sectors(tmp_path: Path) -> None:
    # machine-core "A build-time disk carries its CRC-error sectors".
    _make_roms(tmp_path)
    config = load_machine_config(_fdc_spec(tmp_path)).config
    config.disks = (DiskMount(0, bytes(_2DD), crc_error_sectors=(14,)),)
    machine = build_machine(config)
    assert machine.fdc is not None
    image = machine.fdc.drives[0].image
    assert image is not None
    assert image.crc_error_sectors() == (14,)


def test_a_build_time_crc_error_sector_outside_the_image_fails_the_build(
    tmp_path: Path,
) -> None:
    # machine-core "A build-time sector outside the image fails the build".
    from msx.boundary import STATUS_BAD_CONFIG
    from msx.machine_loader import create_machine

    _make_roms(tmp_path)
    config = load_machine_config(_fdc_spec(tmp_path)).config
    config.disks = (DiskMount(0, bytes(_2DD), crc_error_sectors=(1440,)),)
    result = create_machine(config)
    assert result.status == STATUS_BAD_CONFIG
    assert result.machine is None
    assert b"1440" in result.error_text
