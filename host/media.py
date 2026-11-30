"""Host side of the machine's writable media: files <-> media bytes.

The core exposes SRAM, RTC CMOS RAM and mounted disk images as bytes with
dirty flags (CoreApi.dirty_media/read_media/mark_persisted/mount_disk/eject_disk); this
module reads disk files, keeps the file of each drive's disk (DiskFiles),
writes dirty media back to their files and resolves swap paths.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from msx.boundary import STATUS_OK, drive_media_id

if TYPE_CHECKING:
    from msx.core_api import CoreApi


@dataclass(frozen=True)
class DiskMedium:
    """A disk image the host read from a .dsk file, with the CRC-error
    sectors of its `.bad` sidecar file (ascending; empty with no sidecar)."""

    data: bytes
    write_protected: bool = False
    crc_error_sectors: tuple[int, ...] = ()


# The size of one sector of a .dsk image (the core's SECTOR_SIZE).
_SECTOR_SIZE = 512


def read_disk_medium(path: Path) -> DiskMedium:
    """Read a .dsk file, write-protected when the file is not writable, and
    its `.bad` sidecar file when there is one. Raises OSError when the image
    cannot be read, and ValueError naming the sidecar when the sidecar cannot
    be read, is not valid, or names a sector outside the image."""
    data = path.read_bytes()
    sectors = read_crc_error_sidecar(path, len(data) // _SECTOR_SIZE)
    return DiskMedium(data, not os.access(path, os.W_OK), tuple(sectors))


def crc_error_sidecar_path(image_path: Path) -> Path:
    """The sidecar file of `image_path`: the same name with `.bad` added."""
    return image_path.with_name(image_path.name + ".bad")


def read_crc_error_sidecar(image_path: Path, num_sectors: int) -> list[int]:
    """The CRC-error sectors that `image_path`'s `.bad` sidecar lists,
    ascending and without duplicates, or [] when there is no sidecar.

    The sidecar is UTF-8 text. Text after `#` is a comment. Each line holds
    decimal sector numbers `N` and ranges `N-M` (N <= M), separated by commas;
    blank lines are ignored. This is the form that tools/dskdd.py prints and
    writes.

    Raises:
        ValueError: The message names the sidecar. The sidecar cannot be
            read, an entry is not valid, or a sector is not below
            `num_sectors`.
    """
    sidecar = crc_error_sidecar_path(image_path)
    try:
        text = sidecar.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"{sidecar}: cannot read: {exc}") from exc
    sectors: set[int] = set()
    for line_number, line in enumerate(text.splitlines(), start=1):
        content = line.split("#", 1)[0].strip()
        if content == "":
            continue
        for entry in content.split(","):
            first, last = _parse_sector_range(entry.strip())
            if first < 0 or last < first:
                raise ValueError(f"{sidecar}:{line_number}: invalid entry {entry.strip()!r}")
            if last >= num_sectors:
                raise ValueError(
                    f"{sidecar}:{line_number}: sector {last} outside the image "
                    f"(0..{num_sectors - 1})"
                )
            for lsn in range(first, last + 1):
                sectors.add(lsn)
    return sorted(sectors)


def _parse_sector_range(entry: str) -> tuple[int, int]:
    """`N` or `N-M` as (first, last); (-1, -1) when the entry is not valid."""
    parts = entry.split("-")
    if len(parts) > 2:
        return -1, -1
    for part in parts:
        if part == "" or not all("0" <= ch <= "9" for ch in part):
            return -1, -1
    first = int(parts[0])
    last = int(parts[-1])
    return first, last


class DiskFiles:
    """The file of the disk image in each floppy drive (0 = A), by drive
    index. The core keeps no file name for a disk: the host writes a dirty
    image back to the file named here and shows it in the window title and
    the debugger's fdd command. One table is shared by everything that
    swaps or persists disks in a run."""

    def __init__(self, paths: Mapping[int, Path] | None = None) -> None:
        self._paths: dict[int, Path] = dict(paths) if paths is not None else {}

    def path(self, drive: int) -> Path | None:
        """The file of the image in `drive`, or None when the drive is
        empty or its image has no file."""
        return self._paths.get(drive)

    def set(self, drive: int, path: Path | None) -> None:
        """Record `path` (None: no file) as the file of `drive`."""
        if path is None:
            self._paths.pop(drive, None)
        else:
            self._paths[drive] = path

    def items(self) -> list[tuple[int, Path]]:
        """(drive, file) pairs, ascending by drive."""
        return sorted(self._paths.items())


def media_paths(
    machine: CoreApi, sram_paths: Mapping[int, Path], disk_files: DiskFiles
) -> dict[int, Path]:
    """The file each persisted medium is written to, by media id: the SRAM
    files `sram_paths` names (host.machine_config.sram_paths of the
    machine's config) plus the file `disk_files` records for each mounted
    disk."""
    paths: dict[int, Path] = dict(sram_paths)
    for drive, path in disk_files.items():
        if machine.disk_mounted(drive):
            paths[int(drive_media_id(drive))] = path
    return paths


def _write_back(machine: CoreApi, media_id: int, path: Path) -> None:
    """Write a dirty medium to its file and clear its dirty flag. The id came
    from dirty_media(), so the bytes are there."""
    data = machine.read_media(media_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    machine.mark_persisted(media_id)


def persist_dirty_media(
    machine: CoreApi,
    sram_paths: Mapping[int, Path] | None = None,
    disk_files: DiskFiles | None = None,
) -> None:
    """Write every dirty medium that has a file back to it. Without
    `sram_paths` no SRAM is written, and without `disk_files` no disk."""
    paths = media_paths(
        machine,
        sram_paths if sram_paths is not None else {},
        disk_files if disk_files is not None else DiskFiles(),
    )
    for media_id in machine.dirty_media():
        path = paths.get(media_id)
        if path is None:
            continue
        _write_back(machine, media_id, path)


def swap_disk(
    machine: CoreApi, disk_files: DiskFiles, drive: int, path: Path | None
) -> None:
    """Mount the .dsk at `path` (None ejects) in `drive` (0 = A), writing the
    outgoing image back to its file in `disk_files` first when it is dirty,
    and record `path` as the drive's file. `path` is taken relative to the
    working directory, with `~` expanded. Raises OSError or ValueError,
    leaving the drive and its recorded file as they were, when the file
    cannot be read, is not a valid image, the drive does not exist, or the
    outgoing image cannot be written back (it then stays dirty). The image's
    `.bad` sidecar gives its CRC-error sectors (read_disk_medium); a bad
    sidecar fails the swap before anything changes."""
    full_path = path.expanduser() if path is not None else None
    medium = read_disk_medium(full_path) if full_path is not None else None
    outgoing_path = disk_files.path(drive)
    if outgoing_path is not None:
        media_id = int(drive_media_id(drive))
        if media_id in machine.dirty_media():
            _write_back(machine, media_id, outgoing_path)
    if medium is None:
        status = machine.eject_disk(drive)
    else:
        status = machine.mount_disk(drive, medium.data, medium.write_protected)
        if status == STATUS_OK and medium.crc_error_sectors:
            # read_disk_medium checked the sectors against the image size.
            status = machine.set_disk_crc_errors(drive, list(medium.crc_error_sectors))
    if status != STATUS_OK:
        message = machine.last_error_text().decode("utf-8")
        name = path if path is not None else f"drive {drive}"
        raise ValueError(f"{name}: {message}")
    disk_files.set(drive, full_path)
