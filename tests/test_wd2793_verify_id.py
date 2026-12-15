"""WD2793 verify on a turning disk (fdc-wd2793 "A verify waits for an ID
field of TRACK", "Type I verify"). The model: after the settle time a
matching verify ends when the next ID field's CRC bytes have passed (ID
angle + 0.26 ms). Real HB-F1XD RADDR4.BAS (2026-12-15) part B ends each
verify at an ID field."""
from __future__ import annotations

from pathlib import Path

from msx.clock import CoreClock
from msx.fdc.disk_drive import DiskDrive
from msx.fdc.wd2793 import (
    BUSY,
    INDEX_NEVER,
    INDEX_PERIOD_CYCLES,
    SEEK_ERROR,
    WD2793,
)
from tests.disk_factories import dsk_image
from tests.wd2793_helpers import finish_type1, ms


def _wd(tmp_path: Path) -> WD2793:
    path = tmp_path / "d.dsk"
    path.write_bytes(bytes(737280))
    wd = WD2793(drive=DiskDrive(dsk_image(path)))
    finish_type1(wd)  # the power-on RESTORE: head and TRACK at 0
    wd.get_status()
    wd.index_input = True
    return wd


def _turn(wd: WD2793, past_index_ms: float, stop_ms: float | None = None) -> None:
    now = wd._clock.cycle
    end = INDEX_NEVER if stop_ms is None else now + ms(stop_ms)
    wd.set_index_window(now, ms(past_index_ms) % INDEX_PERIOD_CYCLES, end)


def _verify(wd: WD2793) -> int:
    """SEEK with V (0x14) to the current track; return the write cycle."""
    wd.set_data(0)
    wd.set_command(0x14)
    return wd._clock.cycle


def test_a_verify_waits_for_the_next_id_field(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn(wd, 0)
    start = _verify(wd)
    wd._clock.cycle = start + ms(44.9)
    assert wd.get_status() & BUSY
    wd._clock.cycle = start + ms(45.0)
    assert wd.get_irq() is True
    status = wd.get_status()
    assert not status & BUSY
    assert not status & SEEK_ERROR


def test_a_verify_on_a_stopped_drive_waits(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn(wd, 0, stop_ms=20)
    start = _verify(wd)
    wd._clock.cycle = start + ms(10_000)
    assert wd.get_status() & BUSY


def test_a_save_during_the_verify_wait_keeps_it(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn(wd, 0)
    start = _verify(wd)
    wd._clock.cycle = start + ms(40)
    wd.catch_up()
    saved = wd.snapshot()

    other = WD2793(drive=wd.drive)
    clock = CoreClock()
    clock.cycle = 12345678
    other.attach_clock(clock)
    other.index_input = True
    other.apply_state(other.parse_state(saved, "wd"))
    load = clock.cycle
    other.set_index_window(load, ms(40), INDEX_NEVER)
    clock.cycle = load + ms(4.9)
    assert other.get_status() & BUSY
    clock.cycle = load + ms(5.0)
    assert not other.get_status() & BUSY


def test_a_verify_with_no_index_input_ends_at_the_settle_end(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    wd.index_input = False
    start = _verify(wd)
    wd._clock.cycle = start + ms(29.9)
    assert wd.get_status() & BUSY
    wd._clock.cycle = start + ms(30.1)
    assert not wd.get_status() & BUSY
