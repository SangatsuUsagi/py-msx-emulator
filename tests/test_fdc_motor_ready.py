"""The WD2793 READY input and the Sony/Philips spin model (fdc-wd2793
"READY input", fdc-interface "Sony/Philips motor bit drives the WD2793 READY
input" and "Instant motor timing keeps READY without the motor")."""
from __future__ import annotations

from pathlib import Path

from msx.clock import CPU_CLOCK_HZ, CoreClock
from msx.fdc.disk_drive import DiskDrive
from msx.fdc.interface import SonyPhilipsInterface
from msx.fdc.wd2793 import BUSY, NOT_READY, WD2793
from tests.disk_factories import dsk_image
from tests.wd2793_helpers import finish_type1

_2DD = bytearray(737280)
_STATUS = 0x7FF8
_DRIVE = 0x7FFD


def _disk(tmp_path: Path, name: str = "d.dsk") -> DiskDrive:
    path = tmp_path / name
    path.write_bytes(bytes(_2DD))
    return DiskDrive(dsk_image(path))


def _iface(tmp_path: Path, *, instant: bool = False) -> SonyPhilipsInterface:
    iface = SonyPhilipsInterface(
        WD2793(), [_disk(tmp_path)], disk_rom=bytes(16384), instant=instant
    )
    iface.attach_clock(CoreClock())
    iface.reset()
    return iface


def _advance_ms(iface: SonyPhilipsInterface, milliseconds: float) -> None:
    iface._clock.cycle += int(CPU_CLOCK_HZ * milliseconds / 1000)


def _not_ready(iface: SonyPhilipsInterface) -> bool:
    return bool(iface.read_mem(_STATUS) & NOT_READY)


def _up_to_speed(tmp_path: Path) -> SonyPhilipsInterface:
    iface = _iface(tmp_path)
    iface.write_mem(_DRIVE, 0x80)
    _advance_ms(iface, 500)
    iface.write_mem(_STATUS, 0xD0)  # FORCE INTERRUPT: no head move
    assert not _not_ready(iface)
    return iface


# --- fdc-wd2793 "READY input" ---------------------------------------------

def _bare_wd(tmp_path: Path) -> WD2793:
    wd = WD2793(drive=_disk(tmp_path))
    finish_type1(wd)  # the power-on RESTORE
    return wd


def test_an_unwired_wd2793_is_ready_with_a_disk(tmp_path: Path) -> None:
    wd = _bare_wd(tmp_path)
    assert wd.get_status() & NOT_READY == 0


def test_read_sector_while_the_drive_spins_up_ends_at_once(tmp_path: Path) -> None:
    wd = _bare_wd(tmp_path)
    wd.motor_ready = False
    wd.set_command(0x80)  # READ SECTOR
    assert wd.get_irq()
    assert not wd.get_drq()
    status = wd.get_status()
    assert status & BUSY == 0
    assert status & NOT_READY


def test_restore_runs_while_the_drive_spins_up(tmp_path: Path) -> None:
    wd = _bare_wd(tmp_path)
    assert wd.drive is not None
    wd.drive.track = 5
    wd.motor_ready = False
    wd.set_command(0x00)  # RESTORE
    finish_type1(wd)
    assert wd.drive.track == 0


def test_a_drive_not_up_to_speed_reports_not_ready(tmp_path: Path) -> None:
    wd = _bare_wd(tmp_path)
    wd.motor_ready = False
    wd.set_command(0xD0)  # FORCE INTERRUPT
    assert wd.get_status() & NOT_READY


# --- fdc-interface spin model ------------------------------------------------

def test_a_motor_on_write_from_a_stopped_drive_is_not_ready_for_479_ms(
    tmp_path: Path,
) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(_DRIVE, 0x80)
    iface.write_mem(_STATUS, 0xD0)
    _advance_ms(iface, 478)
    assert _not_ready(iface)
    _advance_ms(iface, 2)
    assert not _not_ready(iface)  # real HB-F1XD: 0:80 479:0


def test_the_drive_stays_ready_while_the_motor_off_delay_runs(tmp_path: Path) -> None:
    iface = _up_to_speed(tmp_path)
    iface.write_mem(_DRIVE, 0x00)
    _advance_ms(iface, 4039)
    assert not _not_ready(iface)
    assert iface.read_mem(_DRIVE) & 0x80  # bit 7 still held
    _advance_ms(iface, 2)
    assert _not_ready(iface)
    assert not iface.read_mem(_DRIVE) & 0x80  # READY and bit 7 fall together


def test_a_motor_on_write_within_the_hold_is_ready_at_once(tmp_path: Path) -> None:
    iface = _up_to_speed(tmp_path)
    iface.write_mem(_DRIVE, 0x00)
    _advance_ms(iface, 3000)
    iface.write_mem(_DRIVE, 0x80)
    assert not _not_ready(iface)  # real HB-F1XD FDCSPIN case 5 (about 3 s off)


def test_a_motor_on_write_after_the_hold_spins_up_again(tmp_path: Path) -> None:
    iface = _up_to_speed(tmp_path)
    iface.write_mem(_DRIVE, 0x00)
    _advance_ms(iface, 5000)
    iface.write_mem(_DRIVE, 0x80)
    assert _not_ready(iface)
    _advance_ms(iface, 480)
    assert not _not_ready(iface)  # real HB-F1XD FDCSPIN case 6 (about 5 s off)


def test_further_motor_off_writes_do_not_restart_the_hold(tmp_path: Path) -> None:
    iface = _up_to_speed(tmp_path)
    iface.write_mem(_DRIVE, 0x00)
    _advance_ms(iface, 1000)
    iface.write_mem(_DRIVE, 0x00)  # the disk ROM writes 3C, 3D, 3F in turn
    _advance_ms(iface, 3039)
    assert not _not_ready(iface)
    _advance_ms(iface, 2)
    assert _not_ready(iface)


def test_reset_leaves_the_drive_stopped(tmp_path: Path) -> None:
    iface = _up_to_speed(tmp_path)
    iface.reset()
    iface.write_mem(_DRIVE, 0x80)
    iface.write_mem(_STATUS, 0xD0)
    assert _not_ready(iface)


def test_a_motor_off_write_during_the_spin_up_keeps_the_spin_up(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(_DRIVE, 0x80)
    _advance_ms(iface, 100)
    iface.write_mem(_DRIVE, 0x00)
    iface.write_mem(_STATUS, 0xD0)
    _advance_ms(iface, 378)
    assert _not_ready(iface)
    _advance_ms(iface, 2)
    assert not _not_ready(iface)  # up to speed at 479 ms, still turning


def test_a_held_drive_survives_a_save_state(tmp_path: Path) -> None:
    iface = _up_to_speed(tmp_path)
    iface.write_mem(_DRIVE, 0x00)
    _advance_ms(iface, 4000)
    saved = iface.snapshot()

    other = SonyPhilipsInterface(
        WD2793(), [_disk(tmp_path, "d.dsk")], disk_rom=bytes(16384)
    )
    clock = CoreClock()
    clock.cycle = 12345678
    other.attach_clock(clock)
    other.apply_state(other.parse_state(saved, "fdc"))
    assert not _not_ready(other)
    _advance_ms(other, 41)
    assert _not_ready(other)


def test_the_spin_state_survives_a_save_state(tmp_path: Path) -> None:
    iface = _iface(tmp_path)
    iface.write_mem(_DRIVE, 0x80)
    _advance_ms(iface, 200)
    saved = iface.snapshot()

    other = SonyPhilipsInterface(
        WD2793(), [_disk(tmp_path, "d.dsk")], disk_rom=bytes(16384)
    )
    clock = CoreClock()
    clock.cycle = 12345678  # a different clock count
    other.attach_clock(clock)
    other.apply_state(other.parse_state(saved, "fdc"))
    other.write_mem(_STATUS, 0xD0)
    _advance_ms(other, 270)
    assert _not_ready(other)
    _advance_ms(other, 10)
    assert not _not_ready(other)


# --- instant motor timing ----------------------------------------------------

def test_a_motor_on_write_is_ready_at_once_with_instant_timing(tmp_path: Path) -> None:
    iface = _iface(tmp_path, instant=True)
    iface.write_mem(_DRIVE, 0x80)
    iface.write_mem(_STATUS, 0xD0)
    assert not _not_ready(iface)


def test_the_drive_stays_ready_with_the_motor_off_and_instant_timing(tmp_path: Path) -> None:
    iface = _iface(tmp_path, instant=True)
    iface.write_mem(_DRIVE, 0x00)
    _advance_ms(iface, 3000)
    iface.write_mem(_STATUS, 0xD0)
    assert not _not_ready(iface)
