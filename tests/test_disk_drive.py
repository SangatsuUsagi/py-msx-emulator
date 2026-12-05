"""Tests for DiskDrive's own mount/state/format_track behaviour, in isolation
from any chip core (WD2793/TC8566AF) or connection-style interface.

tests/test_disk_image.py already covers lsn() arithmetic, side-select-changes-
LSN, empty-drive read/write rejection, write-protected write rejection, and
out-of-geometry read rejection directly against DiskDrive -- this file covers
what that one and the chip-core/interface test files leave untested: mount()/
unmount() as DiskDrive's own methods (elsewhere only reached via
SonyPhilipsInterface.mount()/swap() or TC8566AF's own interface), write_sector
out-of-range rejection (only read_sector's out-of-range case was covered
before), and format_track's no-disk/write-protected rejection and full-track
(not just single-sector) blanking scope.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from msx.fdc.disk_drive import DiskDrive
from msx.fdc.disk_image import SECTOR_SIZE
from msx.snapshot_schema import SchemaError
from tests.disk_factories import dsk_image
from tests.disk_factories import make_dsk as _make_dsk
from tests.factories import restore_state

# --- mount / unmount / has_disk / write_protected, in isolation ----------

def test_new_drive_has_no_disk() -> None:
    drive = DiskDrive()
    assert drive.has_disk is False
    assert drive.write_protected is False
    # Power-on: openMSX's DiskChanger starts with an eject, which flags it.
    assert drive.disk_changed is True


def test_mount_sets_has_disk_and_write_protected(tmp_path: Path) -> None:
    img = dsk_image(_make_dsk(tmp_path / "d.dsk"), write_protected=True)
    drive = DiskDrive()
    drive.mount(img)
    assert drive.has_disk is True
    assert drive.write_protected is True


def test_unmount_clears_disk(tmp_path: Path) -> None:
    drive = DiskDrive(dsk_image(_make_dsk(tmp_path / "d.dsk")))
    drive.mount(None)
    assert drive.has_disk is False
    assert drive.read_sector(0, 0, 1) is None
    assert drive.write_sector(0, 0, 1, b"\x00" * SECTOR_SIZE) is False


def test_restore_with_missing_key_does_not_partially_mutate(tmp_path: Path) -> None:
    """restore() reads track/side/disk_changed before assigning any of
    them, so a missing key fails before track/side are touched."""
    drive = DiskDrive(dsk_image(_make_dsk(tmp_path / "d.dsk")))
    drive.track = 5
    drive.side = 1
    drive.disk_changed = True
    snap = dict(drive.snapshot())

    del snap["disk_changed"]
    with pytest.raises(SchemaError, match="missing keys"):
        restore_state(drive, snap)

    assert drive.track == 5
    assert drive.side == 1
    assert drive.disk_changed is True


def test_mount_flags_disk_changed_but_does_not_flush_outgoing_image(tmp_path: Path) -> None:
    # DiskMounted/mount() sets disk_changed (openMSX DiskChanger::changeDisk)
    # but does not flush the previous image -- a connection style's own
    # SwapDisk hands the dirty outgoing image to the host one layer up.
    p_a = tmp_path / "a.dsk"
    img_a = dsk_image(_make_dsk(p_a))
    img_a.write_sector(0, b"\xAB" * SECTOR_SIZE)  # dirty, never flushed

    drive = DiskDrive(img_a)
    drive.disk_changed = False
    drive.mount(dsk_image(_make_dsk(tmp_path / "b.dsk")))

    assert dsk_image(p_a).read_sector(0) != b"\xAB" * SECTOR_SIZE  # not flushed
    assert drive.disk_changed is True


# --- write_sector out-of-range ---------------------------------------------

def test_write_sector_out_of_range_returns_false(tmp_path: Path) -> None:
    drive = DiskDrive(dsk_image(_make_dsk(tmp_path / "d.dsk")))
    # sector 99 does not exist on a 9-sector track -> LSN beyond the disk end
    assert drive.write_sector(79, 1, 99, b"\x00" * SECTOR_SIZE) is False


# --- format_track -----------------------------------------------------------

def test_format_track_no_disk_returns_false() -> None:
    drive = DiskDrive()
    assert drive.format_track(0, 0) is False


def test_format_track_write_protected_returns_false(tmp_path: Path) -> None:
    img = dsk_image(_make_dsk(tmp_path / "d.dsk"), write_protected=True)
    drive = DiskDrive(img)
    assert drive.format_track(0, 0) is False


def test_format_track_blanks_whole_track_leaves_others_untouched(tmp_path: Path) -> None:
    drive = DiskDrive(dsk_image(_make_dsk(tmp_path / "d.dsk", fill=0x00)))
    assert drive.format_track(2, 1) is True

    # Every sector of track 2 side 1 (9 sectors/track on 2DD) is blanked.
    for sector in range(1, 10):
        assert drive.read_sector(2, 1, sector) == b"\xe5" * SECTOR_SIZE

    # A different side of the same track, and a different track entirely,
    # are left untouched.
    assert drive.read_sector(2, 0, 1) == b"\x00" * SECTOR_SIZE
    assert drive.read_sector(1, 1, 1) == b"\x00" * SECTOR_SIZE


def test_format_track_custom_fill_byte(tmp_path: Path) -> None:
    drive = DiskDrive(dsk_image(_make_dsk(tmp_path / "d.dsk", fill=0x00)))
    assert drive.format_track(0, 0, fill=0x33) is True
    assert drive.read_sector(0, 0, 1) == b"\x33" * SECTOR_SIZE


def test_track_format_clears_the_crc_error_marks_on_that_track(tmp_path: Path) -> None:
    # LSN 14 is track 0, side 1, sector 6 on 2DD (9 sectors, 2 sides).
    image = dsk_image(_make_dsk(tmp_path / "d.dsk"))
    image.set_crc_error_sectors([14, 20])
    drive = DiskDrive(image)
    assert drive.sector_has_crc_error(0, 1, 6)
    assert drive.format_track(0, 1) is True
    assert not drive.sector_has_crc_error(0, 1, 6)
    # LSN 20 is track 1, side 0, sector 3: another track keeps its mark.
    assert drive.sector_has_crc_error(1, 0, 3)


def test_sector_has_crc_error_with_no_disk_or_no_sector(tmp_path: Path) -> None:
    assert DiskDrive().sector_has_crc_error(0, 1, 6) is False
    image = dsk_image(_make_dsk(tmp_path / "d.dsk"))
    image.set_crc_error_sectors([14])
    drive = DiskDrive(image)
    assert drive.sector_has_crc_error(0, 1, 10) is False
    assert drive.sector_has_crc_error(80, 1, 6) is False
