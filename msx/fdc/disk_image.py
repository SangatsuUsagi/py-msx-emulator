"""Sector-based ``*.dsk`` disk image.

A ``.dsk`` file is a linear dump of 512-byte sectors; sector count is the file
size divided by 512. The image is built from the bytes the host read and held
in memory; a sector write marks it dirty, and the host writes ``data()`` back
to the file (see host/media.py). This module opens no files.

The image also holds a set of CRC-error sectors: sectors whose data field
fails its CRC on the real disk (a copy-protection sector). The host gives the
set (host/media.py reads it from the ``<image>.bad`` file); a mark leaves the
sector's bytes as they are, and a write of the sector clears it.
"""
from __future__ import annotations

import hashlib
from collections.abc import Sequence

SECTOR_SIZE: int = 512

# Geometry assumed with no image mounted: 720 KB 2DD, 9 sectors/track,
# 2 sides.
FALLBACK_SECTORS_PER_TRACK: int = 9
FALLBACK_SIDES: int = 2
# A 720 KB (2DD) image is always read as 9 sectors, 2 sides, whatever its
# boot sector says (openMSX SectorBasedDisk::detectGeometry).
_SECTORS_2DD: int = 1440
# A 360 KB image with no usable boot sector or FAT media byte is 1 side.
_SECTORS_1DD: int = 720
# The default geometry: 9 sectors/track, 2 sides (1 side for a 360 KB image).
_DEFAULT_SECTORS_PER_TRACK: int = 9
_DEFAULT_SIDES: int = 2
# A boot sector that starts with an 8086 JMP (0xE9 or 0xEB) carries a BPB.
_JMP_NEAR: int = 0xE9
_JMP_SHORT: int = 0xEB
_BPB_SECTORS_PER_TRACK: int = 0x18  # 16-bit little-endian
_BPB_HEADS: int = 0x1A              # 16-bit little-endian
# FAT media byte (LSN 1, byte 0): 0xF8-0xFF is valid; bit 1 set = 8
# sectors/track, bit 0 set = 2 sides.
_MEDIA_MIN: int = 0xF8


class DskDiskImage:
    """Linear 512-byte-sector disk image built from a ``*.dsk`` file's bytes.

    Args:
        data: The image bytes.
        write_protected: Reject sector writes (the host passes True when the
            file is not writable). The image holds no file name: the host
            keeps that (host/media.py DiskFiles).

    Raises:
        ValueError: If the size is not a positive multiple of 512.
    """

    def __init__(self, data: bytes, *, write_protected: bool = False) -> None:
        if len(data) == 0 or (len(data) % SECTOR_SIZE) != 0:
            raise ValueError(
                f"size {len(data)} is not a positive multiple of {SECTOR_SIZE}"
            )
        self._data = bytearray(data)
        self._dirty = False
        # PORT-NOTE: a set of LSNs; a port keeps a sorted array or a bitset
        #   of num_sectors bits.
        self._crc_errors: set[int] = set()
        self._write_protected = write_protected
        self.sectors_per_track, self.sides = self._read_geometry()

    def _read_geometry(self) -> tuple[int, int]:
        """Derive (sectors_per_track, sides) as openMSX's Disk::detectGeometry
        does (the MSX Red Book method): a 720 KB image is always 9/2; else a
        boot sector starting with an 8086 jump (0xE9/0xEB) gives the BPB's
        0x18 sectors/track and 0x1A heads (both little-endian, each 1-255);
        else a FAT media byte (LSN 1, byte 0) of 0xF8 or more gives 8 or 9
        sectors (bit 1) and 1 or 2 sides (bit 0); else 9 sectors, and 1 side
        only for a 360 KB image.
        """
        if self.num_sectors == _SECTORS_2DD:
            return _DEFAULT_SECTORS_PER_TRACK, _DEFAULT_SIDES
        d = self._data
        if d[0] == _JMP_NEAR or d[0] == _JMP_SHORT:
            spt = d[_BPB_SECTORS_PER_TRACK] | (d[_BPB_SECTORS_PER_TRACK + 1] << 8)
            heads = d[_BPB_HEADS] | (d[_BPB_HEADS + 1] << 8)
            if 1 <= spt <= 255 and 1 <= heads <= 255:
                return spt, heads
            # An invalid BPB takes the default, without the FAT media byte
            # (openMSX Disk::detectGeometry falls back the same way).
            return self._default_geometry()
        if self.num_sectors > 1:
            media = d[SECTOR_SIZE]
            if media >= _MEDIA_MIN:
                spt = 8 if media & 0x02 else 9
                sides = 2 if media & 0x01 else 1
                return spt, sides
        return self._default_geometry()

    def _default_geometry(self) -> tuple[int, int]:
        """9 sectors/track; 1 side for a 360 KB image, else 2."""
        sides = 1 if self.num_sectors == _SECTORS_1DD else _DEFAULT_SIDES
        return _DEFAULT_SECTORS_PER_TRACK, sides

    @property
    def num_sectors(self) -> int:
        """Number of 512-byte sectors in the image."""
        return len(self._data) // SECTOR_SIZE

    @property
    def write_protected(self) -> bool:
        """True if sector writes are rejected."""
        return self._write_protected

    def read_sector(self, lsn: int) -> bytes:
        """Return the 512 bytes of logical sector ``lsn`` (0-based).

        Raises:
            IndexError: If ``lsn`` is outside the image.
        """
        if lsn < 0 or lsn >= self.num_sectors:
            raise IndexError(f"sector {lsn} out of range (0..{self.num_sectors - 1})")
        off = lsn * SECTOR_SIZE
        return bytes(self._data[off:off + SECTOR_SIZE])

    def crc_error_sectors(self) -> tuple[int, ...]:
        """The CRC-error sectors (LSNs), ascending."""
        return tuple(sorted(self._crc_errors))

    def set_crc_error_sectors(self, lsns: Sequence[int]) -> None:
        """Replace the CRC-error sectors with ``lsns``.

        Raises:
            ValueError: If an LSN is outside the image; the set is then
                unchanged.
        """
        for lsn in lsns:
            if lsn < 0 or lsn >= self.num_sectors:
                raise ValueError(
                    f"CRC-error sector {lsn} out of range (0..{self.num_sectors - 1})"
                )
        self._crc_errors = set(lsns)

    def has_crc_error(self, lsn: int) -> bool:
        """True when the data field of sector ``lsn`` fails its CRC."""
        return lsn in self._crc_errors

    def write_sector(self, lsn: int, data: bytes) -> None:
        """Write 512 bytes to logical sector ``lsn`` (0-based), and clear
        its CRC-error mark.

        Raises:
            PermissionError: If the image is write-protected.
            IndexError: If ``lsn`` is outside the image.
            ValueError: If ``data`` is not exactly 512 bytes.
        """
        if self._write_protected:
            raise PermissionError("disk image is write-protected")
        if lsn < 0 or lsn >= self.num_sectors:
            raise IndexError(f"sector {lsn} out of range (0..{self.num_sectors - 1})")
        if len(data) != SECTOR_SIZE:
            raise ValueError(f"sector data must be {SECTOR_SIZE} bytes, got {len(data)}")
        off = lsn * SECTOR_SIZE
        self._data[off:off + SECTOR_SIZE] = data
        self._dirty = True
        # The controller writes the data field with a correct CRC.
        self._crc_errors.discard(lsn)

    @property
    def dirty(self) -> bool:
        """True after a sector write the host has not persisted yet."""
        return self._dirty

    def mark_persisted(self) -> None:
        """Clear the dirty flag once the host has written data() back."""
        self._dirty = False

    def data(self) -> bytes:
        """The image's current bytes."""
        return bytes(self._data)

    def content_sha1(self) -> str:
        """SHA1 hex digest of the image's current bytes (save-state disk
        identity check; same hashlib convention as host/romdb.py's ROM
        identity)."""
        return hashlib.sha1(bytes(self._data), usedforsecurity=False).hexdigest()
