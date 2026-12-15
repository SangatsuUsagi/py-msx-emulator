"""Tests for the Sony/Philips FDC connection-style interface."""
from __future__ import annotations

from pathlib import Path

from msx.clock import CPU_CLOCK_HZ, CoreClock
from msx.fdc.disk_drive import DiskDrive
from msx.fdc.disk_image import SECTOR_SIZE
from msx.fdc.interface import SonyPhilipsInterface
from msx.fdc.wd2793 import WD2793
from tests.disk_factories import dsk_image

_2DD = 737280


def _iface(tmp_path: Path | None = None, *, with_disk: bool = True) -> SonyPhilipsInterface:
    disk_rom = bytes([0xC3, 0x00, 0x40] + [0x00] * (0x4000 - 3))  # 16 KB, byte0=0xC3
    image = None
    if with_disk and tmp_path is not None:
        p = tmp_path / "d.dsk"
        p.write_bytes(bytes(_2DD))
        image = dsk_image(p)
    drive = DiskDrive(image)
    iface = SonyPhilipsInterface(WD2793(), [drive], disk_rom=disk_rom)
    iface.attach_clock(CoreClock())
    iface.reset()
    return iface


def _advance(iface: SonyPhilipsInterface, seconds: float) -> None:
    iface._clock.cycle += int(CPU_CLOCK_HZ * seconds)


def test_disk_rom_read_at_0x4000(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    assert iface.read_mem(0x4000) == 0xC3  # first DISK ROM byte


def test_data_register_routed_to_controller(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)  # motor on, drive A
    _advance(iface, 0.48)          # past the spin-up
    # Put a known sector, RESTORE + READ SECTOR via the register window, then
    # read the DATA register at 0x7FFB.
    iface.drives[0].image.write_sector(0, b"\x99" + b"\x00" * (SECTOR_SIZE - 1))
    iface.write_mem(0x7FF9, 0)     # TRACK = 0
    iface.write_mem(0x7FFA, 1)     # SECTOR = 1
    iface.write_mem(0x7FF8, 0x80)  # COMMAND = READ SECTOR
    _advance(iface, 0.25)          # one turn: the sector's data field passes
    assert iface.read_mem(0x7FFB) == 0x99


def test_drive_and_motor_select(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)  # bit7 motor on, bits1:0=00 -> drive A
    assert iface.controller.drive is iface.drives[0]


def test_side_select(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFC, 0x01)  # side 1
    assert iface.drives[0].side == 1


def test_drive_register_keeps_bits_7_and_1_0(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    reads = []
    for value in (0x00, 0x03, 0x83):
        iface.write_mem(0x7FFD, value)
        reads.append(iface.read_mem(0x7FFD))
    assert reads == [0x3C, 0x3F, 0xBF]  # real HB-F1XD (FDCLATCH)


def test_side_register_keeps_bit_0_only(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)
    iface.write_mem(0x7FFC, 0xFF)
    assert iface.read_mem(0x7FFC) == 0xFD  # real HB-F1XD, no disk (FDCLATCH)


def test_side_register_shows_the_drive_register_bit_1(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x02)
    iface.write_mem(0x7FFC, 0x00)
    assert iface.read_mem(0x7FFC) == 0xFE


def test_irq_status_byte_active_low(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FF8, 0x00)  # RESTORE -> raises INTRQ
    value = iface.read_mem(0x7FFF)
    assert value & 0x40 == 0        # bit 6 low == INTRQ asserted


def test_drq_status_byte_active_low_during_a_search(tmp_path: Path) -> None:
    # 0x7FFF shows DRQ low once the searched sector's data field passes,
    # and high (with INTRQ high) while the search still waits.
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)  # motor on, drive A
    _advance(iface, 0.48)          # past the spin-up
    iface.write_mem(0x7FF9, 0)     # TRACK = 0
    iface.write_mem(0x7FFA, 1)     # SECTOR = 1
    iface.write_mem(0x7FF8, 0x80)  # COMMAND = READ SECTOR
    assert iface.read_mem(0x7FFF) & 0xC0 == 0xC0  # waiting: neither line
    _advance(iface, 0.25)          # one turn: the sector's data field passes
    assert iface.read_mem(0x7FFF) & 0xC0 == 0x40  # DRQ (bit 7) low


def test_unmounted_register_read_is_open_bus_safe() -> None:
    iface = _iface(with_disk=False)
    iface.write_mem(0x7FF8, 0x80)  # READ SECTOR with no disk
    status = iface.read_mem(0x7FF8)
    assert status & 0x80  # NOT_READY, no crash


def test_rom_write_is_ignored(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x4000, 0x55)
    assert iface.read_mem(0x4000) == 0xC3


def test_page_2_register_read_reaches_the_controller(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0xBFFB, 0x5A)  # DATA register through the page-2 mirror
    assert iface.read_mem(0xBFFB) == 0x5A
    assert iface.read_mem(0x7FFB) == 0x5A


def test_page_2_outside_the_registers_reads_0xff(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    assert iface.read_mem(0x8000) == 0xFF  # not DISK ROM byte 0 (0xC3)
    assert iface.read_mem(0xBFF7) == 0xFF


# --- A swap sets disk_changed, which no connection style reads -------------

def test_swap_sets_disk_changed(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.drives[0].disk_changed = False
    iface.swap(0, None)
    assert iface.drives[0].disk_changed


def test_swap_does_not_change_bit_2(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)
    iface.write_mem(0x7FFD, 0x80)
    assert iface.read_mem(0x7FFD) == 0xBC
    p = tmp_path / "e.dsk"
    p.write_bytes(bytes(_2DD))
    iface.swap(0, dsk_image(p))
    assert iface.read_mem(0x7FFD) == 0xBC
    assert iface.read_mem(0x7FFD) == 0xBC


# --- Sony/Philips drive register two-stage motor-off delay ------------------
# (real HB-F1XD: DSKCHG4/5, FDCLATCH, FDCSTOP to FDCSTOP4)

def test_bit_2_falls_at_1_96_s_and_bit_7_at_4_04_s(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)
    iface.write_mem(0x7FFD, 0x00)
    reads = []
    for step in (1.9, 0.1, 2.0, 0.1):
        _advance(iface, step)
        reads.append(iface.read_mem(0x7FFD))
    assert reads == [0xBC, 0xB8, 0xB8, 0x38]


def test_a_motor_on_write_cancels_the_delay(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)
    iface.write_mem(0x7FFD, 0x00)
    iface.write_mem(0x7FFD, 0x80)
    _advance(iface, 2.0)
    first = iface.read_mem(0x7FFD)
    _advance(iface, 2.1)
    assert (first, iface.read_mem(0x7FFD)) == (0xBC, 0xBC)


def test_a_write_with_no_drive_selected_keeps_the_flag(tmp_path: Path) -> None:
    # As after the disk ROM's motor-off sequence (3C, 3D, 3F).
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)
    iface.write_mem(0x7FFD, 0x00)
    iface.write_mem(0x7FFD, 0x03)
    _advance(iface, 2.1)
    iface.write_mem(0x7FFD, 0x00)
    first = iface.read_mem(0x7FFD)
    iface.write_mem(0x7FFD, 0x00)
    assert (first, iface.read_mem(0x7FFD)) == (0xB8, 0xBC)


def test_a_motor_off_write_with_no_drive_selected_sets_no_flag(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)
    iface.write_mem(0x7FFD, 0x03)
    _advance(iface, 2.1)
    iface.write_mem(0x7FFD, 0x00)
    first = iface.read_mem(0x7FFD)
    iface.write_mem(0x7FFD, 0x00)
    assert (first, iface.read_mem(0x7FFD)) == (0xBC, 0xBC)  # real HB-F1XD (FDCSTOP S1)


def test_selecting_a_drive_before_the_delay_ends_gives_bit_2_1(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x03)
    iface.write_mem(0x7FFD, 0x80)
    assert iface.read_mem(0x7FFD) == 0xBC  # real HB-F1XD (FDCLATCH)


def test_bit_2_reads_1_while_no_drive_is_selected(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)
    iface.write_mem(0x7FFD, 0x03)
    _advance(iface, 2.1)
    first = iface.read_mem(0x7FFD)
    _advance(iface, 2.0)
    assert (first, iface.read_mem(0x7FFD)) == (0xBF, 0x3F)


def test_bit_2_reads_the_written_bit_2_inverted(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x04)
    first = iface.read_mem(0x7FFD)
    iface.write_mem(0x7FFD, 0x84)
    assert (first, iface.read_mem(0x7FFD)) == (0x38, 0xB8)


def test_side_register_shows_the_same_bit_2(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)
    iface.write_mem(0x7FFD, 0x00)
    _advance(iface, 2.0)
    assert iface.read_mem(0x7FFC) & 0x04 == 0


def test_reads_do_not_clear_bit_2(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x80)
    iface.write_mem(0x7FFD, 0x00)
    _advance(iface, 2.0)
    assert [iface.read_mem(0x7FFD) for _ in range(3)] == [0xB8] * 3


def test_reset_clears_the_delay_and_the_flag(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(0x7FFD, 0x83)
    iface.write_mem(0x7FFD, 0x00)
    iface.reset()
    _advance(iface, 2.0)
    assert iface.read_mem(0x7FFD) == 0x3C
