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

from msx.boundary import DRIVE_MEDIA_IDS, STATUS_OK, drive_media_id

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


@dataclass(frozen=True)
class SidecarSector:
    """A CRC-error sector of a `.bad` sidecar and the 512 bytes it reads
    as: its data file's, or 0xE5 fill when the line names no file."""

    lsn: int
    data: bytes


# The bytes of a sidecar sector whose line names no data file: the format
# filler that a real drive returns for the CRC-error sector of a disk that
# checks only the error.
_FILL_BYTE = 0xE5

# tools/SECDUMP.BAS's SECDMP.BIN: BSAVE"SECDMP.BIN",&HD000,&HD5FF writes the
# header 0xFE, start, end, exec (16-bit little-endian) and three 512-byte reads.
_SECDUMP_HEADER = bytes([0xFE, 0x00, 0xD0, 0xFF, 0xD5, 0x00, 0xD0])
_SECDUMP_READS = 3


def read_disk_medium(path: Path) -> DiskMedium:
    """Read a .dsk file, write-protected when the file is not writable, and
    its `.bad` sidecar file when there is one. Each sidecar sector gets the
    bytes the sidecar gives it (read_sidecar). Raises OSError when the image
    cannot be read, and ValueError naming the sidecar when the sidecar or a
    data file it names cannot be read, is not valid, or names a sector
    outside the image."""
    data = path.read_bytes()
    sectors = read_sidecar(path, len(data) // _SECTOR_SIZE)
    if sectors:
        patched = bytearray(data)
        for sector in sectors:
            offset = sector.lsn * _SECTOR_SIZE
            patched[offset:offset + _SECTOR_SIZE] = sector.data
        data = bytes(patched)
    lsns = tuple(sector.lsn for sector in sectors)
    return DiskMedium(data, not os.access(path, os.W_OK), lsns)


def crc_error_sidecar_path(image_path: Path) -> Path:
    """The sidecar file of `image_path`: the same name with `.bad` added."""
    return image_path.with_name(image_path.name + ".bad")


def read_sidecar(image_path: Path, num_sectors: int) -> list[SidecarSector]:
    """The CRC-error sectors that `image_path`'s `.bad` sidecar lists, with
    the bytes each reads as, ascending and without duplicates, or [] when
    there is no sidecar.

    The sidecar is UTF-8 text. Text after `#` is a comment; blank lines are
    ignored. A line holds either decimal sector numbers `N` and ranges `N-M`
    (N <= M), separated by commas (the form that tools/dskdd.py prints and
    writes), or one sector and a data file name, separated by white space:
    `14 HPR-0006.bin`. The name is relative to the image's directory, has
    no white space, `,` or `#`, and is not all digits (`14 15` is an invalid
    entry, not sector 14 with a file `15`). A sector with a data file reads as the file's
    512 bytes (_read_sector_file); any other listed sector as 0xE5 fill.

    Raises:
        ValueError: The message names the sidecar. The sidecar cannot be
            read, an entry is not valid, a sector is not below
            `num_sectors`, a data file is not valid, or two data files give
            one sector different bytes.
    """
    sidecar = crc_error_sidecar_path(image_path)
    try:
        text = sidecar.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"{sidecar}: cannot read: {exc}") from exc
    listed: set[int] = set()
    file_data: dict[int, bytes] = {}
    for line_number, line in enumerate(text.splitlines(), start=1):
        where = f"{sidecar}:{line_number}"
        content = line.split("#", 1)[0].strip()
        if content == "":
            continue
        tokens = content.split()
        if _is_data_file_line(content, tokens):
            lsn, data = _parse_data_file_line(tokens, image_path.parent, where, num_sectors)
            if lsn in file_data and file_data[lsn] != data:
                raise ValueError(f"{where}: sector {lsn} has two data files with different bytes")
            file_data[lsn] = data
        else:
            for lsn in _parse_sector_list_line(content, where, num_sectors):
                listed.add(lsn)
    fill = bytes([_FILL_BYTE]) * _SECTOR_SIZE
    sectors: list[SidecarSector] = []
    for lsn in sorted(listed | set(file_data)):
        sectors.append(SidecarSector(lsn, file_data.get(lsn, fill)))
    return sectors


def _check_sector(lsn: int, where: str, num_sectors: int) -> None:
    """Raise ValueError when `lsn` is not below `num_sectors`."""
    if lsn >= num_sectors:
        raise ValueError(f"{where}: sector {lsn} outside the image (0..{num_sectors - 1})")


def _is_data_file_line(content: str, tokens: list[str]) -> bool:
    """True for a `N FILE` line: two tokens, no comma, and a second token
    that is not a decimal number."""
    if "," in content or len(tokens) != 2:
        return False
    return not _is_decimal(tokens[1])


def _parse_data_file_line(
    tokens: list[str], image_dir: Path, where: str, num_sectors: int
) -> tuple[int, bytes]:
    """The sector of a `N FILE` line (one number, not a range) and the 512
    bytes of its data file."""
    if "-" in tokens[0]:
        raise ValueError(f"{where}: a data file needs one sector, not the range {tokens[0]!r}")
    lsn, _ = _parse_sector_range(tokens[0], where)
    _check_sector(lsn, where, num_sectors)
    return lsn, _read_sector_file(image_dir / tokens[1], where)


def _parse_sector_list_line(content: str, where: str, num_sectors: int) -> list[int]:
    """The sectors of a line of numbers `N` and ranges `N-M`, separated by
    commas."""
    sectors: list[int] = []
    for entry in content.split(","):
        first, last = _parse_sector_range(entry.strip(), where)
        _check_sector(last, where, num_sectors)
        for lsn in range(first, last + 1):
            sectors.append(lsn)
    return sectors


def _read_sector_file(path: Path, where: str) -> bytes:
    """The 512 bytes of a sidecar data file: a raw 512-byte file, or the
    SECDMP.BIN of tools/SECDUMP.BAS (its header and three reads, which must
    be equal; the first read is used)."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"{where}: cannot read data file {path}: {exc}") from exc
    if len(data) == _SECTOR_SIZE:
        return data
    dump_size = len(_SECDUMP_HEADER) + _SECDUMP_READS * _SECTOR_SIZE
    if len(data) != dump_size:
        raise ValueError(
            f"{where}: data file {path} is {len(data)} bytes, not {_SECTOR_SIZE} "
            f"or a SECDMP.BIN ({dump_size})"
        )
    if data[:len(_SECDUMP_HEADER)] != _SECDUMP_HEADER:
        raise ValueError(f"{where}: data file {path} has no SECDMP.BIN header")
    body = data[len(_SECDUMP_HEADER):]
    first = body[:_SECTOR_SIZE]
    for index in range(1, _SECDUMP_READS):
        if body[index * _SECTOR_SIZE:(index + 1) * _SECTOR_SIZE] != first:
            raise ValueError(f"{where}: data file {path}: read {index + 1} differs from read 1")
    return first


def _parse_sector_range(entry: str, where: str) -> tuple[int, int]:
    """`N` or `N-M` (N <= M) as (first, last). Raises ValueError naming
    `where` when the entry is not valid."""
    parts = entry.split("-")
    valid = len(parts) <= 2
    for part in parts:
        if not _is_decimal(part):
            valid = False
    if valid:
        first = int(parts[0])
        last = int(parts[-1])
        if first <= last:
            return first, last
    raise ValueError(f"{where}: invalid entry {entry!r}")


def _is_decimal(text: str) -> bool:
    """True when `text` is one or more ASCII digits."""
    return text != "" and all("0" <= ch <= "9" for ch in text)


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
    from dirty_media(), so the bytes are there. A disk image keeps the
    file's own bytes in its unchanged sidecar sectors (restore_sidecar_bytes).
    """
    data = machine.read_media(media_id)
    if media_id in DRIVE_MEDIA_IDS:
        data = restore_sidecar_bytes(data, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    machine.mark_persisted(media_id)


def restore_sidecar_bytes(data: bytes, path: Path) -> bytes:
    """The image bytes to write back to `path`: `data`, except that each
    sidecar sector whose bytes are still the bytes the sidecar gives it
    (read_disk_medium put them there) gets the bytes of the file at `path`
    back. A sector the program wrote keeps the written bytes. With no
    sidecar, no file, or a sidecar or file that is no longer valid, `data`
    is returned as it is."""
    try:
        sectors = read_sidecar(path, len(data) // _SECTOR_SIZE)
        if not sectors:
            return data
        on_disk = path.read_bytes()
    except (OSError, ValueError):
        return data
    if len(on_disk) != len(data):
        return data
    restored = bytearray(data)
    for sector in sectors:
        offset = sector.lsn * _SECTOR_SIZE
        if data[offset:offset + _SECTOR_SIZE] == sector.data:
            restored[offset:offset + _SECTOR_SIZE] = on_disk[offset:offset + _SECTOR_SIZE]
    return bytes(restored)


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
    sidecar fails the swap before anything changes. Setting the sectors
    after the mount cannot fail: read_disk_medium has already checked them
    against the image size, and the drive exists (the mount succeeded)."""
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
