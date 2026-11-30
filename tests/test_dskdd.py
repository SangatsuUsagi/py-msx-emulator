"""tools/dskdd.py: the read path zero-fills only the sectors that fail, and
reads exact sector ranges."""
from __future__ import annotations

import importlib.util
import io
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest


def _load_tool(name: str) -> ModuleType:
    path = Path(__file__).parent.parent / "tools" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dskdd = _load_tool("dskdd")
SECTOR = dskdd.SECTOR_SIZE


def _image(sectors: int) -> bytes:
    data = bytearray()
    for s in range(sectors):
        data += bytes([s & 0xFF]) * SECTOR
    return bytes(data)


def test_read_sectors_returns_the_exact_range(tmp_path: Path) -> None:
    path = tmp_path / "disk.dsk"
    path.write_bytes(_image(20))
    fd = os.open(path, os.O_RDONLY)
    try:
        data = dskdd.read_sectors(fd, 14 * SECTOR, 2 * SECTOR)
    finally:
        os.close(fd)
    assert data == bytes([14]) * SECTOR + bytes([15]) * SECTOR


def test_read_sectors_reports_a_short_read(tmp_path: Path) -> None:
    path = tmp_path / "disk.dsk"
    path.write_bytes(_image(2))
    fd = os.open(path, os.O_RDONLY)
    try:
        assert dskdd.read_sectors(fd, 1 * SECTOR, 2 * SECTOR) is None
    finally:
        os.close(fd)


def test_read_disk_zero_fills_only_the_failing_sector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A protected disk with one CRC-error sector (14): the cylinder read fails,
    # and the per-sector retries recover every other sector of that cylinder.
    image = _image(36)
    bad_sector = 14

    def fake_read(fd: int, offset: int, length: int) -> bytes | None:
        first = offset // SECTOR
        last = (offset + length) // SECTOR - 1
        if first <= bad_sector <= last:
            return None
        return image[offset:offset + length]

    monkeypatch.setattr(dskdd, "read_sectors", fake_read)
    out = io.BytesIO()
    bad = dskdd.read_disk(-1, 36, 2, out)
    assert bad == [bad_sector]
    want = bytearray(image)
    want[bad_sector * SECTOR:(bad_sector + 1) * SECTOR] = bytes(SECTOR)
    assert out.getvalue() == bytes(want)


def test_first_difference_equal_images(tmp_path: Path) -> None:
    image = tmp_path / "img.dsk"
    device = tmp_path / "dev.dsk"
    image.write_bytes(_image(160))
    device.write_bytes(_image(160))
    assert dskdd.first_difference(str(image), str(device), 160 * SECTOR) is None


def test_first_difference_finds_the_first_changed_byte(tmp_path: Path) -> None:
    image = tmp_path / "img.dsk"
    device = tmp_path / "dev.dsk"
    data = _image(160)
    image.write_bytes(data)
    changed = bytearray(data)
    changed[150 * SECTOR + 7] ^= 0xFF
    device.write_bytes(bytes(changed))
    assert dskdd.first_difference(str(image), str(device), 160 * SECTOR) == 150 * SECTOR + 7


def test_first_difference_counts_an_unreadable_chunk_as_a_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    image = tmp_path / "img.dsk"
    device = tmp_path / "dev.dsk"
    image.write_bytes(_image(160))
    device.write_bytes(_image(160))
    chunk = dskdd.WRITE_CHUNK_SIZE

    def fake_read(fd: int, offset: int, length: int) -> bytes | None:
        if offset == chunk:
            return None
        return _image(160)[offset:offset + length]

    monkeypatch.setattr(dskdd, "read_sectors", fake_read)
    assert dskdd.first_difference(str(image), str(device), 160 * SECTOR) == chunk


# --- the .bad sidecar (openspec emulate-crc-error-sectors) -------------------

def test_write_sidecar_lists_the_ranges(tmp_path: Path) -> None:
    from host.media import read_crc_error_sidecar

    image = tmp_path / "disk.dsk"
    image.write_bytes(_image(1440))
    path = dskdd.write_sidecar(str(image), "/dev/sdb", [14, 20, 21])
    assert path == str(image) + ".bad"
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("# dskdd.py read of /dev/sdb")
    assert lines[1] == "14, 20-21"
    assert read_crc_error_sidecar(image, 1440) == [14, 20, 21]


def test_remove_stale_sidecar_deletes_it(tmp_path: Path) -> None:
    image = tmp_path / "disk.dsk"
    (tmp_path / "disk.dsk.bad").write_text("14\n")
    assert dskdd.remove_stale_sidecar(str(image)) == str(image) + ".bad"
    assert not (tmp_path / "disk.dsk.bad").exists()
    assert dskdd.remove_stale_sidecar(str(image)) is None
