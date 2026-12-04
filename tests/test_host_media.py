"""host/media.py: files <-> the machine's media bytes."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from host.machine_config import sram_paths
from host.media import (
    DiskFiles,
    persist_dirty_media,
    read_disk_medium,
    read_sidecar,
    swap_disk,
)
from msx.boundary import MediaId
from msx.fdc.disk_drive import DiskDrive
from msx.fdc.disk_image import SECTOR_SIZE
from msx.fdc.interface import SonyPhilipsInterface
from msx.fdc.wd2793 import WD2793
from msx.machine import Machine
from msx.machine_loader import build_machine
from msx.mapper import Ascii8Sram2Mapper
from tests.factories import (
    make_loaded_config,
    make_loaded_config_msx2,
    make_machine,
)

_ROM = bytes(32 * 1024)
_CART = bytes(range(256)) * 32
_2DD = bytes(737280)


def _fdc_machine() -> Machine:
    m = make_machine(rom=_ROM)
    m.fdc = SonyPhilipsInterface(WD2793(), [DiskDrive()], disk_rom=bytes(16384))
    return m


def _dsk(path: Path, fill: int = 0) -> Path:
    path.write_bytes(bytes([fill]) * len(_2DD))
    return path


# --- cart-sram-mapper "machine_loader SRAM load/save integration" ------------

def test_dirty_cartridge_sram_is_written_to_its_sha1_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    config = make_loaded_config(rom=_ROM, cartridge=_CART, mapper="ASCII8SRAM2")
    m = build_machine(config.config)
    mapper = m.memory.mapper1
    assert isinstance(mapper, Ascii8Sram2Mapper)
    mapper.write(0x7000, mapper._sram_enable_bit())
    mapper.write(0x8000, 0x5A)
    persist_dirty_media(m, sram_paths(config))
    assert sram_paths(config)[MediaId.SLOT1_SRAM].read_bytes()[0] == 0x5A
    assert m.dirty_media() == []


def test_unchanged_sram_is_not_rewritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    config = make_loaded_config(rom=_ROM, cartridge=_CART, mapper="ASCII8SRAM2")
    persist_dirty_media(build_machine(config.config), sram_paths(config))
    assert not (tmp_path / "saves").exists()


def test_non_sram_mapper_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    config = make_loaded_config(rom=_ROM, cartridge=_CART, mapper="ASCII8")
    m = build_machine(config.config)
    m.memory.mapper1.write(0x6000, 1)
    persist_dirty_media(m, sram_paths(config))
    assert not (tmp_path / "saves").exists()


# --- io-rtc "RTC sram file created on first shutdown" ------------------------

def test_rtc_file_is_created_on_first_shutdown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    config = make_loaded_config_msx2(bytes(32 * 1024), bytes(16 * 1024))
    m = build_machine(config.config)
    assert m.rtc is not None
    m.rtc.write_port(0xB4, 0x0D)  # mode register
    m.rtc.write_port(0xB5, 0x02)  # select block 2
    m.rtc.write_port(0xB4, 0x00)
    m.rtc.write_port(0xB5, 0x0A)  # CMOS write
    persist_dirty_media(m, sram_paths(config))
    data = (tmp_path / sram_paths(config)[MediaId.RTC_CMOS]).read_bytes()
    assert len(data) == 52 and data[2 * 13] == 0x0A


# --- fdc-interface swap through the host --------------------------------------

def test_outgoing_image_is_flushed_before_unmount(tmp_path: Path) -> None:
    m = _fdc_machine()
    files = DiskFiles()
    a = _dsk(tmp_path / "a.dsk")
    swap_disk(m, files, 0, a)
    m.fdc.drives[0].image.write_sector(5, b"\xAB" * SECTOR_SIZE)
    swap_disk(m, files, 0, _dsk(tmp_path / "b.dsk"))
    assert a.read_bytes()[5 * SECTOR_SIZE:6 * SECTOR_SIZE] == b"\xAB" * SECTOR_SIZE


def test_eject_flushes_the_outgoing_image(tmp_path: Path) -> None:
    m = _fdc_machine()
    files = DiskFiles()
    a = _dsk(tmp_path / "a.dsk")
    swap_disk(m, files, 0, a)
    m.fdc.drives[0].image.write_sector(0, b"\x11" * SECTOR_SIZE)
    swap_disk(m, files, 0, None)
    assert m.fdc.drives[0].image is None
    assert a.read_bytes()[:SECTOR_SIZE] == b"\x11" * SECTOR_SIZE


def test_a_failed_write_back_keeps_the_current_disk(tmp_path: Path) -> None:
    # fdc-interface "A failed write-back keeps the current disk".
    m = _fdc_machine()
    files = DiskFiles()
    a = _dsk(tmp_path / "a.dsk")
    swap_disk(m, files, 0, a)
    before = m.fdc.drives[0].image
    before.write_sector(5, b"\xAB" * SECTOR_SIZE)
    a.unlink()
    a.mkdir()                                   # the file can no longer be written
    with pytest.raises(OSError):
        swap_disk(m, files, 0, _dsk(tmp_path / "b.dsk"))
    assert m.fdc.drives[0].image is before
    assert files.path(0) == a
    assert MediaId.DRIVE_A in m.dirty_media()


def test_nonexistent_file_keeps_the_current_disk(tmp_path: Path) -> None:
    m = _fdc_machine()
    files = DiskFiles()
    swap_disk(m, files, 0, _dsk(tmp_path / "a.dsk"))
    before = m.fdc.drives[0].image
    with pytest.raises(OSError):
        swap_disk(m, files, 0, tmp_path / "missing.dsk")
    assert m.fdc.drives[0].image is before


def test_invalid_image_size_keeps_the_current_disk(tmp_path: Path) -> None:
    m = _fdc_machine()
    files = DiskFiles()
    swap_disk(m, files, 0, _dsk(tmp_path / "a.dsk"))
    before = m.fdc.drives[0].image
    bad = tmp_path / "bad.dsk"
    bad.write_bytes(bytes(100))
    with pytest.raises(ValueError) as exc_info:
        swap_disk(m, files, 0, bad)
    assert str(exc_info.value) == f"{bad}: size 100 is not a positive multiple of 512"
    assert m.fdc.drives[0].image is before


def test_swap_of_a_missing_drive_keeps_everything(tmp_path: Path) -> None:
    m = _fdc_machine()
    files = DiskFiles()
    with pytest.raises(ValueError, match="no floppy drive 1 on this machine$"):
        swap_disk(m, files, 1, _dsk(tmp_path / "a.dsk"))
    assert m.fdc.drives[0].image is None


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root can write a 0o444 file",
)
def test_readonly_file_is_read_write_protected(tmp_path: Path) -> None:
    p = _dsk(tmp_path / "ro.dsk")
    os.chmod(p, 0o444)
    try:
        assert read_disk_medium(p).write_protected is True
    finally:
        os.chmod(p, 0o644)


def test_writable_file_is_read_writable(tmp_path: Path) -> None:
    p = _dsk(tmp_path / "rw.dsk")
    medium = read_disk_medium(p)
    assert (medium.write_protected, medium.data) == (False, p.read_bytes())


# --- machine-core "The host keeps the file of each disk" ----------------------

def test_a_swap_records_the_new_file(tmp_path: Path) -> None:
    m = _fdc_machine()
    a, b = _dsk(tmp_path / "a.dsk"), _dsk(tmp_path / "b.dsk", fill=1)
    files = DiskFiles()
    swap_disk(m, files, 0, a)
    swap_disk(m, files, 0, b)
    assert files.path(0) == b
    swap_disk(m, files, 0, None)
    assert files.path(0) is None


def test_a_failed_swap_keeps_the_old_file(tmp_path: Path) -> None:
    m = _fdc_machine()
    a = _dsk(tmp_path / "a.dsk")
    bad = tmp_path / "bad.dsk"
    bad.write_bytes(bytes(1000))
    files = DiskFiles()
    swap_disk(m, files, 0, a)
    with pytest.raises(ValueError):
        swap_disk(m, files, 0, bad)
    assert files.path(0) == a
    with pytest.raises(ValueError):
        swap_disk(m, files, 1, bad)              # no drive B
    assert files.path(1) is None


def test_a_dirty_disk_is_written_to_its_own_file(tmp_path: Path) -> None:
    m = _fdc_machine()
    a = _dsk(tmp_path / "a.dsk")
    copy = _dsk(tmp_path / "copy.dsk")          # same content, another file
    files = DiskFiles({0: a})
    assert m.mount_disk(0, a.read_bytes(), False) == 0
    m.fdc.drives[0].image.write_sector(3, b"\x5A" * SECTOR_SIZE)
    persist_dirty_media(m, None, files)
    assert a.read_bytes()[3 * SECTOR_SIZE:4 * SECTOR_SIZE] == b"\x5A" * SECTOR_SIZE
    assert copy.read_bytes() == bytes(len(_2DD))
    assert MediaId.DRIVE_A not in m.dirty_media()


def test_the_host_releases_the_machine_after_the_media(monkeypatch) -> None:
    # machine-core "The host releases the machine after the media".
    import importlib.util

    import host.media
    import msx.machine_loader

    main_path = Path(__file__).parent.parent / "__main__.py"
    spec = importlib.util.spec_from_file_location("_emulator_main_cleanup", main_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls: list[str] = []
    monkeypatch.setattr(host.media, "persist_dirty_media", lambda *_a: calls.append("media"))
    monkeypatch.setattr(msx.machine_loader, "release_machine", lambda _m: calls.append("release"))
    module._cleanup(object(), None, None, None, None, {}, DiskFiles(), None)
    assert calls == ["media", "release"]


def test_a_swap_makes_the_directory_of_the_outgoing_file(tmp_path: Path) -> None:
    # host.media._write_back: a dirty disk goes back even when its directory
    # is gone.
    m = _fdc_machine()
    files = DiskFiles()
    (tmp_path / "gone").mkdir()
    a = _dsk(tmp_path / "gone" / "a.dsk")
    swap_disk(m, files, 0, a)
    m.fdc.drives[0].image.write_sector(5, b"\xAB" * SECTOR_SIZE)
    a.unlink()
    a.parent.rmdir()
    swap_disk(m, files, 0, None)
    assert a.read_bytes()[5 * SECTOR_SIZE:6 * SECTOR_SIZE] == b"\xAB" * SECTOR_SIZE


# --- machine-core "The host loads CRC-error sectors from a sidecar file" -----

def _sidecar_lsns(image_path: Path, num_sectors: int) -> list[int]:
    return [sector.lsn for sector in read_sidecar(image_path, num_sectors)]


def _crc_errors(m: Machine) -> tuple[int, ...]:
    assert m.fdc is not None
    image = m.fdc.drives[0].image
    assert image is not None
    return image.crc_error_sectors()


def test_the_sidecar_marks_the_sectors(tmp_path: Path) -> None:
    m = _fdc_machine()
    dsk = _dsk(tmp_path / "disk.dsk")
    (tmp_path / "disk.dsk.bad").write_text("# dskdd read\n14, 20-21\n")
    swap_disk(m, DiskFiles(), 0, dsk)
    assert _crc_errors(m) == (14, 20, 21)


def test_no_sidecar_means_no_crc_error_sectors(tmp_path: Path) -> None:
    m = _fdc_machine()
    swap_disk(m, DiskFiles(), 0, _dsk(tmp_path / "disk.dsk"))
    assert _crc_errors(m) == ()


def test_an_invalid_sidecar_fails_the_swap_and_keeps_the_drive(tmp_path: Path) -> None:
    m = _fdc_machine()
    files = DiskFiles()
    disk_a = _dsk(tmp_path / "a.dsk", fill=0x11)
    swap_disk(m, files, 0, disk_a)
    disk = _dsk(tmp_path / "disk.dsk", fill=0x22)
    (tmp_path / "disk.dsk.bad").write_text("14, x\n")
    with pytest.raises(ValueError, match=r"disk\.dsk\.bad"):
        swap_disk(m, files, 0, disk)
    assert m.read_media(MediaId.DRIVE_A)[:1] == b"\x11"
    assert files.path(0) == disk_a


def test_a_sector_outside_the_image_fails_the_startup(tmp_path: Path) -> None:
    from host.machine_config import load_machine_config
    from msx.machine_spec import MachineLoadError
    from tests.test_fdc_wiring import _fdc_spec, _make_roms

    _make_roms(tmp_path)
    dsk = _dsk(tmp_path / "disk.dsk")
    (tmp_path / "disk.dsk.bad").write_text("1440\n")
    with pytest.raises(MachineLoadError, match=r"disk\.dsk\.bad"):
        load_machine_config(_fdc_spec(tmp_path), fdd1=dsk)


def test_a_startup_sidecar_reaches_the_disk_mount(tmp_path: Path) -> None:
    from host.machine_config import load_machine_config
    from tests.test_fdc_wiring import _fdc_spec, _make_roms

    _make_roms(tmp_path)
    dsk = _dsk(tmp_path / "disk.dsk")
    (tmp_path / "disk.dsk.bad").write_text("14\n")
    config = load_machine_config(_fdc_spec(tmp_path), fdd1=dsk).config
    assert config.disks[0].crc_error_sectors == (14,)


@pytest.mark.parametrize(
    "text",
    ["21-20", "-1", "1-2-3", "0x0E", "14,", " , 14", "1 4", "\uff11\uff14"],
    ids=["reversed", "negative", "three-part", "hex", "trailing-comma",
         "empty-entry", "space", "fullwidth-digits"],
)
def test_an_invalid_sidecar_entry_is_rejected(tmp_path: Path, text: str) -> None:
    (tmp_path / "d.dsk.bad").write_text(text + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"d\.dsk\.bad:1"):
        _sidecar_lsns(tmp_path / "d.dsk", 1440)


def test_a_comment_only_sidecar_lists_nothing(tmp_path: Path) -> None:
    (tmp_path / "d.dsk.bad").write_text("# nothing\n\n   # still nothing\n")
    assert _sidecar_lsns(tmp_path / "d.dsk", 1440) == []


def test_sidecar_lines_and_ranges_merge(tmp_path: Path) -> None:
    (tmp_path / "d.dsk.bad").write_text("20-21, 14\n14  # again\n1439\n")
    assert _sidecar_lsns(tmp_path / "d.dsk", 1440) == [14, 20, 21, 1439]


def test_a_sidecar_that_is_not_utf8_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "d.dsk.bad").write_bytes(b"\xff\xfe14\n")
    with pytest.raises(ValueError, match=r"d\.dsk\.bad"):
        _sidecar_lsns(tmp_path / "d.dsk", 1440)


# --- machine-core "A sidecar sector reads as its data file or as 0xE5" -------

_HPR = bytes([0xE5]) * 240 + b"HPR-0006" + bytes([0xE5]) * (SECTOR_SIZE - 248)


def _secdump(sector: bytes, reads: tuple[bytes, ...] | None = None) -> bytes:
    """A SECDMP.BIN of tools/SECDUMP.BAS: the BSAVE header and three reads."""
    body = reads if reads is not None else (sector, sector, sector)
    return bytes([0xFE, 0x00, 0xD0, 0xFF, 0xD5, 0x00, 0xD0]) + b"".join(body)


def _sector(m: Machine, lsn: int) -> bytes:
    assert m.fdc is not None
    image = m.fdc.drives[0].image
    assert image is not None
    return image.read_sector(lsn)


def _swap_with_sidecar(tmp_path: Path, text: str) -> Machine:
    m = _fdc_machine()
    dsk = _dsk(tmp_path / "disk.dsk")
    (tmp_path / "disk.dsk.bad").write_text(text)
    swap_disk(m, DiskFiles(), 0, dsk)
    return m


def test_a_data_file_gives_the_sector_its_bytes(tmp_path: Path) -> None:
    (tmp_path / "hpr.bin").write_bytes(_secdump(_HPR))
    m = _swap_with_sidecar(tmp_path, "# dskdd read\n14 hpr.bin\n")
    assert _crc_errors(m) == (14,)
    assert _sector(m, 14) == _HPR


def test_a_raw_512_byte_data_file(tmp_path: Path) -> None:
    raw = bytes(range(256)) * 2
    (tmp_path / "sector.bin").write_bytes(raw)
    m = _swap_with_sidecar(tmp_path, "14 sector.bin\n")
    assert _crc_errors(m) == (14,)
    assert _sector(m, 14) == raw


def test_a_listed_sector_with_no_data_file_reads_as_e5(tmp_path: Path) -> None:
    m = _swap_with_sidecar(tmp_path, "14\n")
    assert _crc_errors(m) == (14,)
    assert _sector(m, 14) == b"\xE5" * SECTOR_SIZE
    assert _sector(m, 15) == bytes(SECTOR_SIZE)


def test_a_data_file_read_by_a_wd2793_ends_with_a_crc_error(tmp_path: Path) -> None:
    """A READ SECTOR of the sector transfers the file's bytes, then sets
    STATUS bit 3 (CRC ERROR)."""
    (tmp_path / "hpr.bin").write_bytes(_secdump(_HPR))
    m = _swap_with_sidecar(tmp_path, "14 hpr.bin\n")
    assert m.fdc is not None
    drive = m.fdc.drives[0]
    # LSN 14 of a 2DD disk: cylinder 0, side 1, sector 6.
    assert drive.read_sector(0, 1, 6) == _HPR
    assert drive.sector_has_crc_error(0, 1, 6)


def _rejected(tmp_path: Path, text: str) -> None:
    m = _fdc_machine()
    files = DiskFiles()
    disk_a = _dsk(tmp_path / "a.dsk", fill=0x11)
    swap_disk(m, files, 0, disk_a)
    dsk = _dsk(tmp_path / "disk.dsk")
    (tmp_path / "disk.dsk.bad").write_text(text)
    with pytest.raises(ValueError, match=r"disk\.dsk\.bad"):
        swap_disk(m, files, 0, dsk)
    assert files.path(0) == disk_a


def test_reads_that_differ_fail_the_mount(tmp_path: Path) -> None:
    other = bytearray(_HPR)
    other[100] ^= 0x01
    (tmp_path / "dump.bin").write_bytes(_secdump(_HPR, (_HPR, bytes(other), _HPR)))
    _rejected(tmp_path, "14 dump.bin\n")


def test_a_data_file_after_a_range_fails_the_mount(tmp_path: Path) -> None:
    (tmp_path / "dump.bin").write_bytes(_secdump(_HPR))
    _rejected(tmp_path, "14-17 dump.bin\n")


def test_a_missing_data_file_fails_the_mount(tmp_path: Path) -> None:
    _rejected(tmp_path, "14 none.bin\n")


@pytest.mark.parametrize(
    "content",
    [bytes(511), bytes(1543), bytes([0xFE]) + bytes(1542)],
    ids=["short", "no-header", "wrong-addresses"],
)
def test_an_invalid_data_file_fails_the_mount(tmp_path: Path, content: bytes) -> None:
    (tmp_path / "dump.bin").write_bytes(content)
    _rejected(tmp_path, "14 dump.bin\n")


def test_a_listed_sector_with_a_data_file_takes_the_file_bytes(tmp_path: Path) -> None:
    (tmp_path / "hpr.bin").write_bytes(_secdump(_HPR))
    m = _swap_with_sidecar(tmp_path, "13-15\n14 hpr.bin\n")
    assert _crc_errors(m) == (13, 14, 15)
    assert _sector(m, 13) == b"\xE5" * SECTOR_SIZE
    assert _sector(m, 14) == _HPR


def test_two_data_files_with_different_bytes_fail_the_mount(tmp_path: Path) -> None:
    (tmp_path / "a.bin").write_bytes(_HPR)
    (tmp_path / "b.bin").write_bytes(b"\xE5" * SECTOR_SIZE)
    _rejected(tmp_path, "14 a.bin\n14 b.bin\n")


def test_two_data_files_with_the_same_bytes_are_accepted(tmp_path: Path) -> None:
    (tmp_path / "a.bin").write_bytes(_HPR)
    (tmp_path / "b.bin").write_bytes(_secdump(_HPR))
    m = _swap_with_sidecar(tmp_path, "14 a.bin\n14 b.bin\n")
    assert _sector(m, 14) == _HPR


def test_a_data_file_in_a_comma_list_fails_the_mount(tmp_path: Path) -> None:
    (tmp_path / "hpr.bin").write_bytes(_HPR)
    _rejected(tmp_path, "14 hpr.bin, 20\n")


def test_several_sectors_take_their_own_data_files(tmp_path: Path) -> None:
    raw = bytes(range(256)) * 2
    (tmp_path / "hpr.bin").write_bytes(_secdump(_HPR))
    (tmp_path / "s17.bin").write_bytes(raw)
    m = _swap_with_sidecar(tmp_path, "14 hpr.bin\n17 s17.bin\n20-21\n")
    assert _crc_errors(m) == (14, 17, 20, 21)
    assert _sector(m, 14) == _HPR
    assert _sector(m, 17) == raw
    assert _sector(m, 20) == b"\xE5" * SECTOR_SIZE


def test_a_startup_data_file_reaches_the_disk_mount(tmp_path: Path) -> None:
    from host.machine_config import load_machine_config
    from tests.test_fdc_wiring import _fdc_spec, _make_roms

    _make_roms(tmp_path)
    dsk = _dsk(tmp_path / "disk.dsk")
    (tmp_path / "hpr.bin").write_bytes(_secdump(_HPR))
    (tmp_path / "disk.dsk.bad").write_text("14 hpr.bin\n")
    config = load_machine_config(_fdc_spec(tmp_path), fdd1=dsk).config
    assert config.disks[0].crc_error_sectors == (14,)
    assert config.disks[0].data[14 * SECTOR_SIZE:15 * SECTOR_SIZE] == _HPR


# --- machine-core "Writing an image back keeps the dumped bytes of sidecar
# sectors" ----------------------------------------------------------------------

def _write(m: Machine, lsn: int, fill: int) -> None:
    assert m.fdc is not None
    image = m.fdc.drives[0].image
    assert image is not None
    image.write_sector(lsn, bytes([fill]) * SECTOR_SIZE)


def _file_sector(path: Path, lsn: int) -> bytes:
    return path.read_bytes()[lsn * SECTOR_SIZE:(lsn + 1) * SECTOR_SIZE]


@pytest.mark.parametrize("via", ["persist", "swap"])
def test_an_unchanged_sidecar_sector_keeps_the_file_bytes(tmp_path: Path, via: str) -> None:
    m = _fdc_machine()
    files = DiskFiles()
    dsk = _dsk(tmp_path / "disk.dsk")
    (tmp_path / "hpr.bin").write_bytes(_secdump(_HPR))
    (tmp_path / "disk.dsk.bad").write_text("14\n15 hpr.bin\n")
    swap_disk(m, files, 0, dsk)
    _write(m, 20, 0x5A)
    if via == "persist":
        persist_dirty_media(m, disk_files=files)
    else:
        swap_disk(m, files, 0, None)
    assert _file_sector(dsk, 20) == b"\x5A" * SECTOR_SIZE
    assert _file_sector(dsk, 14) == bytes(SECTOR_SIZE)
    assert _file_sector(dsk, 15) == bytes(SECTOR_SIZE)


@pytest.mark.parametrize("via", ["persist", "swap"])
def test_a_written_sidecar_sector_keeps_the_written_bytes(tmp_path: Path, via: str) -> None:
    m = _fdc_machine()
    files = DiskFiles()
    dsk = _dsk(tmp_path / "disk.dsk")
    (tmp_path / "disk.dsk.bad").write_text("14\n")
    swap_disk(m, files, 0, dsk)
    _write(m, 14, 0x11)
    if via == "persist":
        persist_dirty_media(m, disk_files=files)
    else:
        swap_disk(m, files, 0, None)
    assert _file_sector(dsk, 14) == b"\x11" * SECTOR_SIZE


def test_a_write_back_with_no_sidecar_writes_the_image(tmp_path: Path) -> None:
    m = _fdc_machine()
    files = DiskFiles()
    dsk = _dsk(tmp_path / "disk.dsk")
    swap_disk(m, files, 0, dsk)
    _write(m, 14, 0xE5)
    persist_dirty_media(m, disk_files=files)
    assert _file_sector(dsk, 14) == b"\xE5" * SECTOR_SIZE


def test_two_numbers_separated_by_a_space_are_an_invalid_entry(tmp_path: Path) -> None:
    """`14 15` is not sector 14 with a data file `15`."""
    (tmp_path / "d.dsk.bad").write_text("14 15\n")
    with pytest.raises(ValueError, match=r"d\.dsk\.bad:1: invalid entry '14 15'"):
        _sidecar_lsns(tmp_path / "d.dsk", 1440)
