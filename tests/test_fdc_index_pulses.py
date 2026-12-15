"""WD2793 index pulses (fdc-wd2793 "Index pulse input and its waits", "STATUS read
composition", "FORCE INTERRUPT command", "Index wait count in a save state";
fdc-interface "Sony/Philips drive rotation gives index pulses" and "Instant
motor timing keeps READY without the motor").

Real HB-F1XD (FDCIDX.BAS, 2026-12-11): INDEX every 200 ms, about 1 ms wide;
HLD falls 3060 ms after a RESTORE with h; a verify miss ends at 1103 ms.
FDCIDX2.BAS (2026-12-15), waits started at known angles: HLD falls at the
15th index rise, a verify miss ends at the 6th after the search start.
"""
from __future__ import annotations

from pathlib import Path

from msx.clock import CoreClock
from msx.fdc.disk_drive import DiskDrive
from msx.fdc.interface import SonyPhilipsInterface
from msx.fdc.wd2793 import (
    BUSY,
    HEAD_LOADED,
    INDEX,
    INDEX_NEVER,
    INDEX_PERIOD_CYCLES,
    SEEK_ERROR,
    WD2793,
)
from tests.disk_factories import dsk_image
from tests.wd2793_helpers import at_ms, finish_type1, ms

_2DD = 737280
_STATUS = 0x7FF8
_DRIVE = 0x7FFD


def _disk(tmp_path: Path, name: str = "d.dsk") -> DiskDrive:
    path = tmp_path / name
    path.write_bytes(bytes(_2DD))
    return DiskDrive(dsk_image(path))


# --- WD2793 with a test-driven index window ---------------------------------


def _wd(tmp_path: Path) -> WD2793:
    wd = WD2793(drive=_disk(tmp_path))
    finish_type1(wd)  # the power-on RESTORE
    wd.get_status()
    wd.index_input = True
    _stop(wd)
    return wd


def _turn_next_pulse_in(wd: WD2793, first_pulse_ms: float, stop_ms: float | None = None) -> None:
    """Index window from now: the next pulse `first_pulse_ms` from now (0:
    in a pulse now), then every 200 ms, until `stop_ms` from now."""
    now = wd._clock.cycle
    angle = (INDEX_PERIOD_CYCLES - ms(first_pulse_ms)) % INDEX_PERIOD_CYCLES
    end = INDEX_NEVER if stop_ms is None else now + ms(stop_ms)
    wd.set_index_window(now, angle, end)


def _stop(wd: WD2793) -> None:
    now = wd._clock.cycle
    wd.set_index_window(now, 0, now)


def _restore_with_h(wd: WD2793) -> int:
    wd.set_command(0x08)  # RESTORE with h, head at 0: ends at once
    finish_type1(wd)
    assert wd.get_status() & HEAD_LOADED
    return wd._clock.cycle


def test_index_reads_the_index_pulse(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    start = wd._clock.cycle
    _turn_next_pulse_in(wd, 0)
    wd.set_command(0xD0)
    at_ms(wd, start, 0.5)
    assert wd.get_status() & INDEX
    at_ms(wd, start, 1.5)
    assert not (wd.get_status() & INDEX)


def test_index_reads_0_with_no_index_input(tmp_path: Path) -> None:
    wd = WD2793(drive=_disk(tmp_path))
    finish_type1(wd)
    wd.set_command(0xD0)
    start = wd._clock.cycle
    for step in range(800):
        at_ms(wd, start, step * 0.5)
        assert not (wd.get_status() & INDEX)


def test_the_head_unloads_at_the_15th_index_pulse(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    end = _restore_with_h(wd)
    _turn_next_pulse_in(wd, 50)
    at_ms(wd, end, 2849)
    assert wd.get_status() & HEAD_LOADED
    at_ms(wd, end, 2851)
    assert not (wd.get_status() & HEAD_LOADED)


def test_with_no_index_pulses_the_head_stays_loaded(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    end = _restore_with_h(wd)
    at_ms(wd, end, 10000)
    assert wd.get_status() & HEAD_LOADED


def test_the_unload_count_holds_while_the_pulses_stop(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    end = _restore_with_h(wd)
    _turn_next_pulse_in(wd, 100, stop_ms=2000)  # 10 pulses: 100, 300, ..., 1900 ms
    at_ms(wd, end, 7000)
    assert wd.get_status() & HEAD_LOADED  # catch up before the new window
    _turn_next_pulse_in(wd, 100)  # pulses again from 7100 ms: the 5th at 7900 ms
    at_ms(wd, end, 7899)
    assert wd.get_status() & HEAD_LOADED
    at_ms(wd, end, 7901)
    assert not (wd.get_status() & HEAD_LOADED)


def _verify_miss(wd: WD2793) -> int:
    wd.set_track(3)
    wd.set_data(3)
    start = wd._clock.cycle
    wd.set_command(0x14)  # SEEK with V: no step, then a verify of track 3
    return start


def test_a_verify_miss_ends_at_the_6th_index_pulse(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    _turn_next_pulse_in(wd, 100)
    start = _verify_miss(wd)
    at_ms(wd, start, 1099)
    assert wd.get_irq() is False
    assert wd.get_status() & BUSY
    at_ms(wd, start, 1101)
    assert wd.get_irq() is True
    status = wd.get_status()
    assert not (status & BUSY)
    assert status & SEEK_ERROR


def test_a_verify_with_no_index_pulses_stays_busy(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    start = _verify_miss(wd)
    at_ms(wd, start, 10000)
    assert wd.get_status() & BUSY


def test_0xd4_raises_intrq_at_the_next_index_pulse(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    start = wd._clock.cycle
    _turn_next_pulse_in(wd, 120)
    wd.set_command(0xD4)
    at_ms(wd, start, 119)
    assert wd.get_irq() is False
    at_ms(wd, start, 121)
    assert wd.get_irq() is True


def test_0xd4_with_no_index_pulse_raises_no_intrq(tmp_path: Path) -> None:
    stopped = _wd(tmp_path)
    no_input = WD2793(drive=_disk(tmp_path, "e.dsk"))
    finish_type1(no_input)
    no_input.get_status()
    for wd in (stopped, no_input):
        start = wd._clock.cycle
        wd.set_command(0xD4)
        at_ms(wd, start, 10000)
        assert wd.get_irq() is False


def test_a_save_during_the_unload_count_keeps_the_count(tmp_path: Path) -> None:
    wd = _wd(tmp_path)
    end = _restore_with_h(wd)
    _turn_next_pulse_in(wd, 100)
    at_ms(wd, end, 2050)  # 10 pulses: 100, 300, ..., 1900 ms
    wd.catch_up()
    saved = wd.snapshot()

    other = WD2793(drive=_disk(tmp_path, "e.dsk"))
    clock = CoreClock()
    clock.cycle = 12345678  # a different clock count
    other.attach_clock(clock)
    other.index_input = True
    other.apply_state(other.parse_state(saved, "wd"))
    load = clock.cycle
    _turn_next_pulse_in(other, 100)  # the 5th pulse after the load at 900 ms
    at_ms(other, load, 899)
    assert other.get_status() & HEAD_LOADED
    at_ms(other, load, 901)
    assert not (other.get_status() & HEAD_LOADED)


# --- Sony/Philips rotation ---------------------------------------------------


def _iface(drive: DiskDrive, *, instant: bool = False) -> SonyPhilipsInterface:
    iface = SonyPhilipsInterface(WD2793(), [drive], disk_rom=bytes(16384), instant=instant)
    iface.attach_clock(CoreClock())
    iface.reset()
    return iface


def _set_ms(iface: SonyPhilipsInterface, start: int, milliseconds: float) -> None:
    iface._clock.cycle = start + ms(milliseconds)


def _index(iface: SonyPhilipsInterface) -> bool:
    return bool(iface.read_mem(_STATUS) & INDEX)


def _index_seen(iface: SonyPhilipsInterface, start: int, from_ms: float, to_ms: float) -> bool:
    """INDEX read 1 in a STATUS read every 0.5 ms from `from_ms` to `to_ms`."""
    step = 0
    while from_ms + step * 0.5 < to_ms:
        _set_ms(iface, start, from_ms + step * 0.5)
        if _index(iface):
            return True
        step += 1
    return False


def test_a_turning_drive_gives_an_index_pulse_every_200_ms(tmp_path: Path) -> None:
    iface = _iface(_disk(tmp_path))
    start = iface._clock.cycle
    iface.write_mem(_DRIVE, 0x80)
    iface.write_mem(_STATUS, 0xD0)
    reads = []
    for t in (0.5, 1.5, 200.5, 201.5):
        _set_ms(iface, start, t)
        reads.append(_index(iface))
    assert reads == [True, False, True, False]


def test_a_stopped_drive_gives_no_index_pulse(tmp_path: Path) -> None:
    iface = _iface(_disk(tmp_path))
    start = iface._clock.cycle
    iface.write_mem(_DRIVE, 0x80)
    iface.write_mem(_DRIVE, 0x00)
    _set_ms(iface, start, 5000)  # the motor-off delay has ended
    iface.write_mem(_STATUS, 0xD0)
    assert not _index_seen(iface, start, 5000, 6000)


def test_the_pulses_go_on_during_the_motor_off_delay(tmp_path: Path) -> None:
    iface = _iface(_disk(tmp_path))
    start = iface._clock.cycle
    iface.write_mem(_DRIVE, 0x80)
    iface.write_mem(_STATUS, 0xD0)
    iface.write_mem(_DRIVE, 0x00)
    assert _index_seen(iface, start, 3900, 4040)  # the pulse at 4000 ms
    assert not _index_seen(iface, start, 4040, 5000)


def test_the_angle_holds_while_the_drive_is_stopped(tmp_path: Path) -> None:
    iface = _iface(_disk(tmp_path))
    start = iface._clock.cycle
    iface.write_mem(_DRIVE, 0x80)
    _set_ms(iface, start, 50)
    iface.write_mem(_DRIVE, 0x00)  # stops at 4090 ms: angle 90 ms
    _set_ms(iface, start, 5050)
    restart = iface._clock.cycle
    iface.write_mem(_DRIVE, 0x80)
    iface.write_mem(_STATUS, 0xD0)
    _set_ms(iface, restart, 109)
    assert not _index(iface)
    _set_ms(iface, restart, 110.5)
    assert _index(iface)


def test_motor_off_writes_to_a_stopped_drive_keep_its_angle(tmp_path: Path) -> None:
    # Motor-off writes after the stop rebase the window; the angle where the
    # drive stopped must not move (review 2026-12-15: it drifted each write).
    iface = _iface(_disk(tmp_path))
    start = iface._clock.cycle
    iface.write_mem(_DRIVE, 0x80)
    _set_ms(iface, start, 50)
    iface.write_mem(_DRIVE, 0x00)  # stops at 4090 ms: angle 90 ms
    _set_ms(iface, start, 5000)
    iface.write_mem(_DRIVE, 0x00)
    held = iface._index_angle
    _set_ms(iface, start, 6000)
    iface.write_mem(_DRIVE, 0x00)
    _set_ms(iface, start, 9000)
    iface.write_mem(_DRIVE, 0x00)
    assert iface._index_angle == held
    assert abs(held - ms(90)) <= 1


def test_an_empty_drive_gives_no_index_pulse() -> None:
    iface = _iface(DiskDrive())
    start = iface._clock.cycle
    iface.write_mem(_DRIVE, 0x80)
    iface.write_mem(_STATUS, 0xD0)
    assert not _index_seen(iface, start, 0, 400)


def test_the_angle_survives_a_save_state(tmp_path: Path) -> None:
    iface = _iface(_disk(tmp_path))
    start = iface._clock.cycle
    iface.write_mem(_DRIVE, 0x80)  # a pulse at 0 ms
    iface.write_mem(_STATUS, 0xD0)
    _set_ms(iface, start, 230)  # 30 ms after the pulse at 200 ms
    saved = iface.snapshot()

    other = SonyPhilipsInterface(WD2793(), [_disk(tmp_path, "e.dsk")], disk_rom=bytes(16384))
    clock = CoreClock()
    clock.cycle = 12345678  # a different clock count
    other.attach_clock(clock)
    other.apply_state(other.parse_state(saved, "fdc"))
    load = clock.cycle
    _set_ms(other, load, 169)
    assert not _index(other)
    _set_ms(other, load, 170.5)
    assert _index(other)


def test_instant_timing_gives_no_index_pulses(tmp_path: Path) -> None:
    iface = _iface(_disk(tmp_path), instant=True)
    start = iface._clock.cycle
    iface.write_mem(_DRIVE, 0x80)
    iface.write_mem(_STATUS, 0x08)  # RESTORE with h: head at 0, ends at once
    assert not _index_seen(iface, start, 0, 400)
    _set_ms(iface, start, 2900)
    assert iface.read_mem(_STATUS) & HEAD_LOADED
    _set_ms(iface, start, 3100)
    assert not (iface.read_mem(_STATUS) & HEAD_LOADED)
