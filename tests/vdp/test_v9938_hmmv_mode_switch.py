"""HMMV across a mode switch (openspec vdp-command-engine "Block fills and
copies follow a mode switch"; LMMV and HMMM: test_v9938_block_follow.py).

An HMMV dispatched in GRAPHIC 4 or 5 writes its bytes in order as its CE
time passes. Outside the bitmap modes the byte reached goes to
((Y >> 1) << 8) | L, L the low address byte of the last byte written, at the
character or text cost for NX dots per line. Real SONY HB-F1XD: CMDG1B,
CMDG1C, CMDG1D and CMDG1F (2026-12-07 to 2026-12-11).
"""
from __future__ import annotations

import pytest

from msx.vdp.v9938 import V9938, parse_v9938_state
from tests.planar_vram import phys

_G1 = 0x00
_G2 = 0x02
_G3 = 0x04
_G4 = 0x06
_G7 = 0x0E
_R1_BASE = 0x60  # display on, IE0 on
_M1 = 0x10  # R#1 bit 4
_M2 = 0x08  # R#1 bit 3
_CE = 0x01
_CLR = 0x55


def _write_reg(vdp: V9938, reg: int, value: int) -> None:
    vdp.write_port(0x99, value & 0xFF)
    vdp.write_port(0x99, 0x80 | (reg & 0x3F))


def _hmmv(vdp: V9938, dx: int, dy: int, nx: int, ny: int, clr: int) -> None:
    _write_reg(vdp, 17, 36)  # R#17 at R#36, auto-increment on
    for value in (dx & 0xFF, (dx >> 8) & 0x01, dy & 0xFF, (dy >> 8) & 0x03,
                  nx & 0xFF, (nx >> 8) & 0x03, ny & 0xFF, (ny >> 8) & 0x03,
                  clr, 0x00, 0xC0):
        vdp.write_port(0x9B, value)


def _make_vdp(r0: int = _G4) -> V9938:
    vdp = V9938()
    _write_reg(vdp, 0, r0)
    _write_reg(vdp, 1, _R1_BASE)
    return vdp


def _tick_to(vdp: V9938, total: int, done: int) -> None:
    """Tick until the followed command has reached `done` of its `total`
    units (the line kind does not change): a line's time (units x U + L) / 16
    of the cost set in force is spread over its units."""
    cols = vdp._follow.p_cols[0]
    target = (total - done) * vdp._cmd_line_total() // (16 * cols)
    vdp.tick(vdp._cmd_remaining - target)


def _finish(vdp: V9938) -> None:
    vdp.tick(1 << 28)
    assert vdp._status2 & _CE == 0


def _written(vdp: V9938) -> set[int]:
    return {addr for addr in range(len(vdp.vram)) if vdp.vram[addr]}


def _pairs(first: int, last: int, low: int) -> set[int]:
    return {(page << 8) | low for page in range(first, last + 1)}


def test_switch_to_graphic_1_holds_the_low_address_byte() -> None:
    # CMDG1D case 2: 31 bytes in SCREEN 5, then GRAPHIC 1.
    vdp = _make_vdp()
    _hmmv(vdp, 0, 300, 256, 40, _CLR)
    _tick_to(vdp, 5120, 31)
    _write_reg(vdp, 0, _G1)
    _finish(vdp)
    expected = set(range(0x09600, 0x0961F)) | _pairs(0x97, 0xA9, 0x1E)
    assert len(expected) == 50
    assert _written(vdp) == expected
    assert all(vdp.vram[addr] == _CLR for addr in expected)


def test_an_odd_start_line_shares_the_pair_byte() -> None:
    # CMDG1C case 3: DY 301, 17 bytes in SCREEN 5.
    vdp = _make_vdp()
    _hmmv(vdp, 0, 301, 256, 40, _CLR)
    _tick_to(vdp, 5120, 17)
    _write_reg(vdp, 0, _G1)
    _finish(vdp)
    expected = set(range(0x09680, 0x09691)) | _pairs(0x97, 0xAA, 0x90)
    assert len(expected) == 37
    assert _written(vdp) == expected


@pytest.mark.parametrize(("r1_bits", "r0"), [
    (0, _G2),       # GRAPHIC 2
    (0, _G3),       # GRAPHIC 3
    (_M2, _G1),     # MULTICOLOR
    (_M1, _G1),     # TEXT 1
    (_M1, _G3),     # TEXT 2
])
def test_the_other_non_bitmap_modes_use_the_same_rule(r1_bits: int, r0: int) -> None:
    vdp = _make_vdp()
    _hmmv(vdp, 0, 300, 256, 40, _CLR)
    _tick_to(vdp, 5120, 31)
    _write_reg(vdp, 0, r0)
    _write_reg(vdp, 1, _R1_BASE | r1_bits)
    _finish(vdp)
    assert _written(vdp) == set(range(0x09600, 0x0961F)) | _pairs(0x97, 0xA9, 0x1E)


def _switch_back(vdp: V9938) -> None:
    _hmmv(vdp, 0, 300, 256, 40, _CLR)
    _tick_to(vdp, 5120, 19)
    _write_reg(vdp, 0, _G1)


_SWITCH_BACK_BYTES = (set(range(0x09600, 0x09613)) | _pairs(0x97, 0xA0, 0x12)
                      | set(range(0x0A0E6, 0x0A100)) | set(range(0x0A100, 0x0AA00)))


def test_switch_back_to_screen_5() -> None:
    # CMDG1D case 8: back to SCREEN 5 at line 321, byte 0x66.
    vdp = _make_vdp()
    _switch_back(vdp)
    _tick_to(vdp, 5120, 2790)
    _write_reg(vdp, 0, _G4)
    _finish(vdp)
    assert len(_SWITCH_BACK_BYTES) == 2359
    assert _written(vdp) == _SWITCH_BACK_BYTES


def _time_after_switch(r0: int, r1_bits: int, line: int | None) -> tuple[int, int]:
    """(time left before, time left after) an HMMV (NX 256) goes from
    GRAPHIC 4 to R#0 `r0` with R#1 bits `r1_bits`, on a sprites-on line
    (`line` 0) or a blank one (None)."""
    vdp = _make_vdp()
    if line is not None:
        vdp.begin_scanline(line)
    _hmmv(vdp, 0, 0, 256, 100, _CLR)
    vdp.tick(1000)
    left = vdp._cmd_remaining
    if r1_bits:
        _write_reg(vdp, 1, _R1_BASE | r1_bits)
    _write_reg(vdp, 0, r0)
    return left, vdp._cmd_remaining


def _scaled(left: int, new: int, old: int) -> int:
    return (left * new + old - 1) // old


def test_the_time_is_the_character_mode_cost() -> None:
    left, after = _time_after_switch(_G1, 0, 0)
    assert after == _scaled(left, 256 * 174 + 1, 128 * 176 + 177)


def test_the_display_off_does_not_change_the_non_bitmap_time() -> None:
    left, after = _time_after_switch(_G1, 0, None)
    assert after == _scaled(left, 256 * 174 + 1, 128 * 129 + 167)


def test_text_modes_take_the_text_cost() -> None:
    # M1 in GRAPHIC 4 already runs outside the bitmap modes, at the text
    # speed (vdp-command-engine "M1 or M2 makes a command run outside the
    # bitmap modes"); the move to TEXT 1 then keeps that speed.
    left, after = _time_after_switch(_G1, _M1, 0)
    assert after == _scaled(left, 256 * 215 - 22, 128 * 176 + 177)


def test_m1_with_m2_takes_the_character_mode_time() -> None:
    # Not measured: the dispatch timing's rule (M1 is a text mode only with
    # M2 clear).
    left, after = _time_after_switch(_G1, _M1 | _M2, 0)
    assert after == _scaled(left, 256 * 174 + 1, 128 * 176 + 177)


def test_ce_clears_after_the_rescaled_time() -> None:
    vdp = _make_vdp()
    _hmmv(vdp, 0, 0, 256, 100, _CLR)
    vdp.tick(1000)
    _write_reg(vdp, 0, _G1)
    vdp.tick(vdp._cmd_remaining - 1)
    assert vdp._status2 & _CE
    vdp.tick(1)
    assert vdp._status2 & _CE == 0


def test_back_in_a_bitmap_mode_the_normal_time_returns() -> None:
    vdp = _make_vdp()
    _hmmv(vdp, 0, 0, 256, 100, _CLR)
    vdp.tick(1000)
    left = vdp._cmd_remaining
    _write_reg(vdp, 0, _G1)
    _write_reg(vdp, 0, _G4)
    assert abs(vdp._cmd_remaining - left) <= 1


def test_a_switch_before_the_first_byte() -> None:
    # Not measured: L is 0xFF, as for an HMMV started outside GRAPHIC 4-7.
    vdp = _make_vdp()
    _hmmv(vdp, 0, 0, 256, 4, _CLR)
    _write_reg(vdp, 0, _G1)
    _finish(vdp)
    assert _written(vdp) == {0x000FF, 0x001FF}


def test_an_hmmv_started_in_graphic_7_does_not_change() -> None:
    vdp = _make_vdp(_G7)
    _hmmv(vdp, 0, 0, 16, 4, _CLR)
    vdp.tick(100)
    _write_reg(vdp, 0, _G1)
    _finish(vdp)
    expected = {phys(_G7, row * 256 + col) for row in range(4) for col in range(16)}
    assert _written(vdp) == expected


def test_a_save_state_keeps_the_switch() -> None:
    vdp = _make_vdp()
    _switch_back(vdp)
    state = parse_v9938_state(vdp.snapshot_state())
    loaded = V9938()
    loaded.vram[:] = vdp.vram
    loaded.regs[:] = vdp.regs
    loaded._line_kind = vdp._line_kind
    loaded.restore_state(state)
    _tick_to(loaded, 5120, 2790)
    _write_reg(loaded, 0, _G4)
    _finish(loaded)
    assert _written(loaded) == _SWITCH_BACK_BYTES


def test_switches_with_no_byte_written_between_them_add_no_segment() -> None:
    # Repeated switches at one point keep one segment per run of bytes (each
    # rounded-up rescale can move the byte reached back by one).
    vdp = _make_vdp()
    _hmmv(vdp, 0, 300, 256, 40, _CLR)
    _tick_to(vdp, 5120, 31)
    for _ in range(10):
        _write_reg(vdp, 0, _G1)
        _write_reg(vdp, 0, _G4)
    _write_reg(vdp, 0, _G1)
    assert len(vdp._follow_seg_start) == 2
    assert vdp._follow_seg_rule == [0, 1]


def test_a_switch_back_before_a_byte_merges_the_segments() -> None:
    vdp = _make_vdp()
    _hmmv(vdp, 0, 300, 256, 40, _CLR)
    _tick_to(vdp, 5120, 31)
    _write_reg(vdp, 0, _G1)
    _write_reg(vdp, 0, _G4)
    assert vdp._follow_seg_start == [0]
    assert vdp._follow_seg_rule == [0]
