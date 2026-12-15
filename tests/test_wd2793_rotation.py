"""WD2793 sector search on a turning disk (fdc-wd2793 "Sector ID fields on
a turning disk", "READ ADDRESS waits for the next ID field", "READ SECTOR
and WRITE SECTOR wait for their sector", "A sector search with no match
ends at the 6th index pulse", "Sector search in a save state", "READ
ADDRESS reports the next ID field").

Real HB-F1XD (RADDR3.BAS, 2026-12-14): IDs 1-9 about 20 ms apart, 39 ms
from ID 9 to ID 1 (RADDR4.BAS, 2026-12-15: ID 1 at 4.54 ms, a step of 20.08
ms); ID CRCs 00 01 08 02 47C7 and 00 01 01 02 FD5F. RADDR2.BAS:
record not found after 1.05-1.07 s.
"""
from __future__ import annotations

from pathlib import Path

from msx.clock import CoreClock
from msx.fdc.disk_drive import DiskDrive
from msx.fdc.wd2793 import (
    BUSY,
    INDEX_NEVER,
    INDEX_PERIOD_CYCLES,
    RECORD_NOT_FOUND,
    S_DRQ,
    SECTOR_SIZE,
    WD2793,
)
from tests.disk_factories import dsk_image
from tests.wd2793_helpers import finish_type1, ms

_2DD = 737280
_SPT = 9  # a 2DD image: 9 sectors a track, 2 sides


def _drive(tmp_path: Path) -> DiskDrive:
    data = bytearray(_2DD)
    for lsn in range(_2DD // SECTOR_SIZE):
        data[lsn * SECTOR_SIZE] = lsn & 0xFF  # each sector starts with its LSN
    path = tmp_path / "d.dsk"
    path.write_bytes(bytes(data))
    return DiskDrive(dsk_image(path))


def _wd(tmp_path: Path, side: int = 1) -> WD2793:
    wd = WD2793(drive=_drive(tmp_path))
    finish_type1(wd)  # the power-on RESTORE: head and TRACK at 0
    wd.get_status()
    wd.index_input = True
    assert wd.drive is not None
    wd.drive.side = side
    return wd


def _turn(wd: WD2793, past_index_ms: float, stop_ms: float | None = None) -> None:
    """Index window from now: the disk is `past_index_ms` past an index
    edge, and turns until `stop_ms` from now (None: no stop)."""
    now = wd._clock.cycle
    end = INDEX_NEVER if stop_ms is None else now + ms(stop_ms)
    wd.set_index_window(now, ms(past_index_ms) % INDEX_PERIOD_CYCLES, end)


def _at(wd: WD2793, start: int, milliseconds: float) -> None:
    wd._clock.cycle = start + ms(milliseconds)


def _waiting(wd: WD2793) -> bool:
    return wd.get_status() & (BUSY | S_DRQ) == BUSY


def _first_drq(wd: WD2793, limit_ms: float = 250.0) -> float:
    """Move the clock in 0.05 ms steps to the first DRQ; return the ms
    from the start."""
    start = wd._clock.cycle
    steps = 0
    while not wd.get_drq():
        steps += 1
        assert steps * 0.05 <= limit_ms, "no DRQ"
        _at(wd, start, steps * 0.05)
    return (wd._clock.cycle - start) / ms(1)


# --- READ ADDRESS reports the next ID field ----------------------------------


def test_read_address_with_no_index_input_gives_sector_1(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    wd.index_input = False
    wd.set_track(7)
    wd.set_command(0xC0)
    assert [wd.get_data() for _ in range(6)] == [0x00, 0x01, 0x01, 0x02, 0xFD, 0x5F]
    assert wd.get_sector() == 0
    assert wd.get_irq() is True


def test_a_track_with_no_sectors_gives_record_not_found(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    assert wd.drive is not None
    wd.drive.track = 90  # past the last track of the image
    _turn(wd, 0)
    wd.set_command(0xC0)
    status = wd.get_status()
    assert status & RECORD_NOT_FOUND
    assert not status & S_DRQ


# --- Sector ID fields on a turning disk --------------------------------------


def test_the_id_fields_keep_their_step(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn(wd, 10)  # past ID 1 (4.54 ms): ID 2 comes next
    sectors: list[int] = []
    gaps: list[float] = []
    for _ in range(9):
        wd.set_command(0xC0)
        gaps.append(_first_drq(wd))
        sectors.append([wd.get_data() for _ in range(6)][2])
    assert sectors == [2, 3, 4, 5, 6, 7, 8, 9, 1]
    for gap in gaps[1:8]:
        assert abs(gap - 20.08) <= 0.1
    assert abs(gaps[8] - 39.36) <= 0.1


# --- READ ADDRESS waits for the next ID field --------------------------------


def test_read_address_gives_the_id_that_comes_next(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn(wd, 140)
    start = wd._clock.cycle
    wd.set_command(0xC0)
    _at(wd, start, 5.0)
    assert _waiting(wd)
    _at(wd, start, 5.2)
    assert wd.get_drq()
    assert [wd.get_data() for _ in range(6)] == [0x00, 0x01, 0x08, 0x02, 0x47, 0xC7]
    assert wd.get_sector() == 0


# --- READ SECTOR and WRITE SECTOR wait for their sector ----------------------


def test_read_sector_waits_for_the_data_field(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn(wd, 140)
    start = wd._clock.cycle
    wd.set_sector(1)
    wd.set_command(0x80)
    _at(wd, start, 65.9)
    assert _waiting(wd)
    _at(wd, start, 66.0)
    assert wd.get_drq()
    data = [wd.get_data() for _ in range(SECTOR_SIZE)]
    assert data[0] == _SPT  # track 0, side 1, sector 1: LSN 9
    assert wd.get_irq() is True


def test_write_sector_waits_for_the_data_field(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn(wd, 140)
    start = wd._clock.cycle
    wd.set_sector(1)
    wd.set_command(0xA0)
    _at(wd, start, 65.9)
    assert _waiting(wd)
    _at(wd, start, 66.0)
    assert wd.get_drq()


# --- A sector search with no match ends at the 6th index pulse ---------------


def test_a_missing_sector_ends_at_the_6th_index_pulse(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn(wd, 100)  # the first pulse 100 ms after the write
    start = wd._clock.cycle
    wd.set_sector(10)
    wd.set_command(0x80)
    _at(wd, start, 1099)
    assert _waiting(wd)
    _at(wd, start, 1101)
    assert wd.get_irq() is True
    status = wd.get_status()
    assert not status & BUSY
    assert status & RECORD_NOT_FOUND


def test_a_track_mismatch_ends_at_the_6th_index_pulse(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    assert wd.drive is not None and wd.drive.image is not None
    before = wd.drive.image.data()
    _turn(wd, 100)
    start = wd._clock.cycle
    wd.set_track(1)
    wd.set_sector(1)
    wd.set_command(0xA0)
    _at(wd, start, 1099)
    assert _waiting(wd)
    _at(wd, start, 1101)
    status = wd.get_status()
    assert not status & BUSY
    assert status & RECORD_NOT_FOUND
    for _ in range(SECTOR_SIZE):
        wd.set_data(0x55)
    assert wd.drive.image.data() == before


def test_a_search_on_a_stopped_drive_waits(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn(wd, 140, stop_ms=10)  # stops before sector 1's ID field
    start = wd._clock.cycle
    wd.set_sector(1)
    wd.set_command(0x80)
    _at(wd, start, 10_000)
    assert _waiting(wd)


def test_a_search_continues_when_the_drive_turns_again(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn(wd, 140, stop_ms=10)
    start = wd._clock.cycle
    wd.set_sector(1)
    wd.set_command(0x80)
    _at(wd, start, 5000)
    wd.catch_up()
    wd.set_index_window(wd._clock.cycle, ms(150), INDEX_NEVER)  # stopped at 150 ms
    restart = wd._clock.cycle
    _at(wd, restart, 55.9)  # 50 ms to the index, then 5.98 ms to the data
    assert _waiting(wd)
    _at(wd, restart, 56.0)
    assert wd.get_drq()


# --- Sector search in a save state -------------------------------------------


def test_a_save_during_the_search_keeps_the_wait(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn(wd, 140)
    start = wd._clock.cycle
    wd.set_sector(1)
    wd.set_command(0x80)
    _at(wd, start, 30)
    wd.catch_up()
    saved = wd.snapshot()

    other = WD2793(drive=wd.drive)
    clock = CoreClock()
    clock.cycle = 12345678
    other.attach_clock(clock)
    other.index_input = True
    other.apply_state(other.parse_state(saved, "wd"))
    load = clock.cycle
    # The connection style sets the window again at a load: 170 ms past.
    other.set_index_window(load, ms(170), INDEX_NEVER)
    clock.cycle = load + ms(35.9)
    assert _waiting(other)
    clock.cycle = load + ms(36.0)
    assert other.get_drq()
