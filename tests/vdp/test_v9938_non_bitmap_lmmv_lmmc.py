"""LMMV and LMMC outside GRAPHIC 4-7 (openspec vdp-command-engine "Dot and
byte commands outside the bitmap modes", "Read and CPU-transfer commands
outside the bitmap modes"; real SONY HB-F1XD CMDSCAN11, 2026-12-11)."""
from __future__ import annotations

import pytest

from msx.vdp.v9938 import V9938

_G1 = 0x00
_G4 = 0x06
_LMMV_XOR = 0x83
_LMMC = 0xB0


def _write_reg(vdp: V9938, reg: int, value: int) -> None:
    vdp.write_port(0x99, value & 0xFF)
    vdp.write_port(0x99, 0x80 | reg)


def _registers(vdp: V9938, dx: int, dy: int, nx: int, ny: int) -> None:
    """R#32-R#43 with auto-increment (SX = SY = 0)."""
    _write_reg(vdp, 17, 32)
    for value in (0, 0, 0, 0, dx & 0xFF, dx >> 8, dy & 0xFF, dy >> 8,
                  nx & 0xFF, nx >> 8, ny & 0xFF, ny >> 8):
        vdp.write_port(0x9B, value)


def _feed(vdp: V9938, value: int) -> None:
    """One R#44 write through the indirect port (R#17 = 44, no increment)."""
    _write_reg(vdp, 17, 0x80 | 44)
    vdp.write_port(0x9B, value)


def _make_vdp() -> V9938:
    vdp = V9938()
    _write_reg(vdp, 0, _G1)
    _write_reg(vdp, 1, 0x40)
    return vdp


@pytest.mark.parametrize(("nx", "expected"), [(1, 0x95), (2, 0x55), (3, 0x95)])
def test_lmmv_writes_nx_dots_of_a_line(nx: int, expected: int) -> None:
    vdp = _make_vdp()
    vdp.vram[0x000FF] = 0x55
    _registers(vdp, dx=0, dy=0, nx=nx, ny=1)
    vdp.write_port(0x9B, 0x03)        # R#44 CLR
    vdp.write_port(0x9B, 0x00)        # R#45 ARG
    vdp.write_port(0x9B, _LMMV_XOR)   # R#46
    assert vdp.vram[0x000FF] == expected


def test_lmmc_follows_a_switch_to_graphic_4() -> None:
    vdp = _make_vdp()
    # A one-dot LMMC with CLR 9 empties the transfer latch (CMDLATCH).
    _registers(vdp, dx=0, dy=24, nx=1, ny=1)
    for value in (9, 0, _LMMC):
        vdp.write_port(0x9B, value)
    assert vdp._status2 & 0x01 == 0
    vdp.vram[0x00BFF] = 0xA5
    vdp.vram[0x00B08] = 0x00
    vdp.vram[0x00B09] = 0x00
    _registers(vdp, dx=16, dy=22, nx=4, ny=1)
    _write_reg(vdp, 17, 45)
    vdp.write_port(0x9B, 0x00)
    vdp.write_port(0x9B, _LMMC)
    _feed(vdp, 1)
    _feed(vdp, 2)
    _write_reg(vdp, 0, _G4)
    _feed(vdp, 3)
    _feed(vdp, 4)
    assert vdp.vram[0x00BFF] == 0x85
    assert vdp.vram[0x00B08] == 0x00
    assert vdp.vram[0x00B09] == 0x34
    assert vdp._status2 & 0x01 == 0
