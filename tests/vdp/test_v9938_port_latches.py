"""Port 0x9B and R#16 against the V9938 write latches (openspec vdp-v9938
"Port 0x9B and R#16 act on the write latches"; real SONY HB-F1XD
PALLAT.BAS, 2026-12-11)."""
from __future__ import annotations

from msx.vdp.v9938 import V9938


def _set_reg(vdp: V9938, reg: int, value: int) -> None:
    vdp.write_port(0x99, value)
    vdp.write_port(0x99, 0x80 | reg)


def _rgb(vdp: V9938, index: int) -> tuple[int, int, int]:
    entry = vdp.palette[index]
    return (entry >> 6) & 7, entry & 7, (entry >> 3) & 7  # R, B, G


def test_port_9b_replaces_the_first_byte_of_an_address_pair() -> None:
    vdp = V9938()
    _set_reg(vdp, 17, 0x80 | 44)
    vdp.write_port(0x99, 0x00)
    vdp.write_port(0x9B, 0x10)
    vdp.write_port(0x99, 0x72)
    vdp.write_port(0x98, 0xA5)
    assert vdp.vram[0x3210] == 0xA5
    assert vdp.vram[0x3200] == 0


def test_without_the_port_9b_write_the_address_is_the_pairs_own() -> None:
    vdp = V9938()
    vdp.write_port(0x99, 0x00)
    vdp.write_port(0x99, 0x72)
    vdp.write_port(0x98, 0xA5)
    assert vdp.vram[0x3200] == 0xA5


def _palette_pair_split_by_r16(vdp: V9938, through_9b: bool) -> None:
    _set_reg(vdp, 16, 2)
    vdp.write_port(0x9A, 0x77)
    if through_9b:
        _set_reg(vdp, 17, 0x90)  # R#16, no auto-increment
        vdp.write_port(0x9B, 4)
    else:
        _set_reg(vdp, 16, 4)
    vdp.write_port(0x9A, 0x07)


def test_an_r16_write_through_port_9b_drops_a_palette_pair() -> None:
    vdp = V9938()
    before = list(vdp.palette)
    _palette_pair_split_by_r16(vdp, through_9b=True)
    assert vdp.palette == before
    assert vdp.regs[16] == 4


def test_the_byte_after_the_dropped_pair_starts_a_new_pair() -> None:
    vdp = V9938()
    _palette_pair_split_by_r16(vdp, through_9b=True)
    vdp.write_port(0x9A, 0x03)
    assert _rgb(vdp, 4) == (0, 7, 3)
    assert vdp.regs[16] == 5


def test_an_r16_write_through_port_99_drops_a_palette_pair() -> None:
    vdp = V9938()
    before = list(vdp.palette)
    _palette_pair_split_by_r16(vdp, through_9b=False)
    assert vdp.palette == before


def test_port_9b_completes_a_pending_palette_pair_as_its_first_byte() -> None:
    vdp = V9938()
    _set_reg(vdp, 17, 0x80 | 44)
    _set_reg(vdp, 16, 0)
    vdp.write_port(0x9A, 0x77)
    vdp.write_port(0x9B, 0x52)
    vdp.write_port(0x9A, 0x01)
    assert _rgb(vdp, 0) == (5, 2, 1)
