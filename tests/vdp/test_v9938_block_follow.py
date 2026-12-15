"""LMMV and HMMM across a mode switch (openspec vdp-command-engine "Block
fills and copies follow a mode switch"; HMMV: test_v9938_hmmv_mode_switch.py).

An LMMV or HMMM dispatched in GRAPHIC 4 or 5 writes in order as its CE time
passes. Outside the bitmap modes each line's writes go to
((Y >> 1) << 8) | L, L the low address byte of the last write before the
switch, at the command's character or text cost for NX dots per line. Real
SONY HB-F1XD: CMDG1F (2026-12-11).
"""
from __future__ import annotations

import pytest

from msx.vdp.v9938 import V9938, parse_v9938_state
from tests.planar_vram import phys

_G1 = 0x00
_G4 = 0x06
_G7 = 0x0E
_R1_BASE = 0x60  # display on, IE0 on
_CE = 0x01
_LMMV = 0x8
_LMMM = 0x9
_HMMM = 0xD
_YMMM = 0xE


def _write_reg(vdp: V9938, reg: int, value: int) -> None:
    vdp.write_port(0x99, value & 0xFF)
    vdp.write_port(0x99, 0x80 | (reg & 0x3F))


def _command(vdp: V9938, cmd: int, sx: int = 0, sy: int = 0, dx: int = 0,
             dy: int = 0, nx: int = 0, ny: int = 0, clr: int = 0) -> None:
    """Write R#32-R#45 with auto-increment, then R#46 (LOG IMP)."""
    _write_reg(vdp, 17, 32)
    for value in (sx & 0xFF, sx >> 8, sy & 0xFF, sy >> 8, dx & 0xFF, dx >> 8,
                  dy & 0xFF, dy >> 8, nx & 0xFF, nx >> 8, ny & 0xFF, ny >> 8,
                  clr, 0x00, cmd << 4):
        vdp.write_port(0x9B, value)


def _make_vdp(r0: int = _G4) -> V9938:
    vdp = V9938()
    _write_reg(vdp, 0, r0)
    _write_reg(vdp, 1, _R1_BASE)
    return vdp


def _tick_to(vdp: V9938, total: int, done: int) -> None:
    """Tick until the followed command has reached `done` of its `total`
    units (the line kind does not change)."""
    cols = vdp._follow.p_cols[0]
    target = (total - done) * vdp._cmd_line_total() // (16 * cols)
    vdp.tick(vdp._cmd_remaining - target)


def _finish(vdp: V9938) -> None:
    vdp.tick(1 << 28)
    assert vdp._status2 & _CE == 0


def _written(vdp: V9938) -> dict[int, int]:
    return {addr: value for addr, value in enumerate(vdp.vram) if value}


def _pairs(first: int, last: int, low: int) -> list[int]:
    return [(page << 8) | low for page in range(first, last + 1)]


# --- VRAM ------------------------------------------------------------------

def test_lmmv_writes_one_dot_per_line_pair() -> None:
    # CMDG1F case 4: 12 dots in SCREEN 5, then one dot of colour 5 per pair.
    vdp = _make_vdp()
    _command(vdp, _LMMV, dx=0, dy=300, nx=256, ny=40, clr=5)
    _tick_to(vdp, 10240, 12)
    _write_reg(vdp, 0, _G1)
    _finish(vdp)
    expected = {addr: 0x55 for addr in range(0x09600, 0x09606)}
    for addr in _pairs(0x97, 0xA9, 0x05):
        expected[addr] = 0x05
    assert len(expected) == 25
    assert _written(vdp) == expected


def _source_lines(vdp: V9938, value_of_line: list[int]) -> dict[int, int]:
    """Fill GRAPHIC 4 lines 984-1023 with one value per line."""
    written = {}
    for r, value in enumerate(value_of_line):
        for col in range(128):
            addr = (984 + r) * 128 + col
            vdp.vram[addr] = value
            if value:
                written[addr] = value
    return written


def test_hmmm_writes_one_byte_per_line_pair() -> None:
    # CMDG1F case 6: 11 bytes in SCREEN 5, then one byte per pair.
    vdp = _make_vdp()
    source = _source_lines(vdp, [0x55] * 40)
    _command(vdp, _HMMM, sx=0, sy=984, dx=0, dy=300, nx=256, ny=40)
    _tick_to(vdp, 5120, 11)
    _write_reg(vdp, 0, _G1)
    _finish(vdp)
    expected = dict(source)
    for addr in list(range(0x09600, 0x0960B)) + _pairs(0x97, 0xA9, 0x0A):
        expected[addr] = 0x55
    assert len(expected) - len(source) == 30
    assert _written(vdp) == expected


def test_hmmm_copies_the_source_byte_its_walk_reaches() -> None:
    # Not measured (CMDG1F used one source value).
    vdp = _make_vdp()
    _source_lines(vdp, list(range(40)))
    _command(vdp, _HMMM, sx=0, sy=984, dx=0, dy=300, nx=256, ny=40)
    _tick_to(vdp, 5120, 11)
    _write_reg(vdp, 0, _G1)
    _finish(vdp)
    for k in range(1, 20):
        assert vdp.vram[((150 + k) << 8) | 0x0A] == 2 * k + 1
    assert vdp.vram[0x0960A] == 1  # line 301 wrote last into line 300's pair byte
    for r in range(40):
        assert vdp.vram[(984 + r) * 128 + 5] == r  # the source is unchanged


# --- Time ------------------------------------------------------------------

_CHAR_TOTAL = {_LMMV: 256 * 367 + 264, _HMMM: 256 * 359 - 110}
_BITMAP_TOTAL = {_LMMV: 256 * 367 + 276, _HMMM: 128 * 364 + 192}


def _started(cmd: int) -> V9938:
    """An LMMV or HMMM with NX 256 in GRAPHIC 4 on a sprites-on line."""
    vdp = _make_vdp()
    vdp.begin_scanline(0)
    _command(vdp, cmd, sx=0, sy=512, dx=0, dy=0, nx=256, ny=100, clr=5)
    vdp.tick(1000)
    return vdp


@pytest.mark.parametrize("cmd", [_LMMV, _HMMM])
def test_the_time_is_the_character_mode_cost(cmd: int) -> None:
    vdp = _started(cmd)
    left = vdp._cmd_remaining
    _write_reg(vdp, 0, _G1)
    old = _BITMAP_TOTAL[cmd]
    assert vdp._cmd_remaining == (left * _CHAR_TOTAL[cmd] + old - 1) // old


@pytest.mark.parametrize("cmd", [_LMMV, _HMMM])
def test_back_in_a_bitmap_mode_the_normal_time_returns(cmd: int) -> None:
    vdp = _started(cmd)
    left = vdp._cmd_remaining
    _write_reg(vdp, 0, _G1)
    _write_reg(vdp, 0, _G4)
    assert abs(vdp._cmd_remaining - left) <= 1


@pytest.mark.parametrize("cmd", [_LMMV, _HMMM])
def test_a_command_started_in_graphic_7_does_not_follow(cmd: int) -> None:
    vdp = _make_vdp(_G7)
    for row in range(4):
        for col in range(16):
            vdp.vram[phys(_G7, (500 + row) * 256 + col)] = 0x25
    _command(vdp, cmd, sx=0, sy=500, dx=0, dy=0, nx=16, ny=4, clr=0x25)
    left = vdp._cmd_remaining
    _write_reg(vdp, 0, _G1)
    assert vdp._cmd_remaining == left
    _finish(vdp)
    expected = {phys(_G7, (y + row) * 256 + col)  # the rectangle and the source
                for y in (0, 500) for row in range(4) for col in range(16)}
    assert set(_written(vdp)) == expected


@pytest.mark.parametrize("cmd", [_YMMM, _LMMM])
def test_ymmm_and_lmmm_do_not_follow(cmd: int) -> None:
    # Not measured.
    vdp = _make_vdp()
    for addr in range(512 * 128, 516 * 128):
        vdp.vram[addr] = 0x77
    _command(vdp, cmd, sx=0, sy=512, dx=0, dy=0, nx=16, ny=4)
    left = vdp._cmd_remaining
    _write_reg(vdp, 0, _G1)
    assert vdp._cmd_remaining == left
    _finish(vdp)
    for row in range(4):
        assert vdp.vram[row * 128] == 0x77


def test_a_save_state_keeps_an_lmmv_switch() -> None:
    vdp = _make_vdp()
    _command(vdp, _LMMV, dx=0, dy=300, nx=256, ny=40, clr=5)
    _tick_to(vdp, 10240, 12)
    _write_reg(vdp, 0, _G1)
    state = parse_v9938_state(vdp.snapshot_state())
    loaded = V9938()
    loaded.vram[:] = vdp.vram
    loaded.regs[:] = vdp.regs
    loaded._line_kind = vdp._line_kind
    loaded.restore_state(state)
    _tick_to(loaded, 10240, 2000)
    _write_reg(loaded, 0, _G4)
    _finish(loaded)
    _tick_to(vdp, 10240, 2000)
    _write_reg(vdp, 0, _G4)
    _finish(vdp)
    assert _written(loaded) == _written(vdp)
    assert vdp.vram[0x0A700] == 0x55  # full lines again after the switch back


# --- GRAPHIC 5 -------------------------------------------------------------

_G5 = 0x08
_HMMV = 0xC


@pytest.mark.parametrize("cmd", [_HMMV, _LMMV, _HMMM])
def test_a_graphic_5_command_counts_4_dots_a_byte(cmd: int) -> None:
    # 128 bytes a line in GRAPHIC 5 are 512 dots: outside the bitmap modes
    # the command's cost is for 512 dots a line (LMMV counts dots already).
    vdp = _make_vdp(_G5)
    _command(vdp, cmd, sy=600, dx=0, dy=300, nx=512, ny=8, clr=0x1B)
    vdp.tick(1000)
    assert vdp._follow.ppb == 4
    _write_reg(vdp, 0, _G1)
    assert vdp._cmd_line_units == 512


# --- Past line 1023 (openspec "A followed block command wraps past line
# 1023"; openMSX clips NY only upward) ------------------------------------

_WRAPPED = {addr: 0x55 for addr in list(range(0x1F400, 0x20000)) + list(range(0x2600))}


def _wrapped_fill() -> V9938:
    vdp = _make_vdp()
    _command(vdp, _HMMV, dx=0, dy=1000, nx=256, ny=100, clr=0x55)
    _tick_to(vdp, 12800, 10)
    _write_reg(vdp, 0, _G1)
    return vdp


def test_a_switch_and_back_does_not_change_the_wrapped_fill() -> None:
    vdp = _wrapped_fill()
    _write_reg(vdp, 0, _G4)
    _finish(vdp)
    assert len(vdp.vram) == 0x20000
    assert _written(vdp) == _WRAPPED


def test_a_save_state_during_the_wrapped_fill_loads() -> None:
    vdp = _wrapped_fill()
    state = parse_v9938_state(vdp.snapshot_state())
    loaded = V9938()
    loaded.vram[:] = vdp.vram
    loaded.regs[:] = vdp.regs
    loaded._line_kind = vdp._line_kind
    loaded.restore_state(state)
    for machine in (vdp, loaded):
        _write_reg(machine, 0, _G4)
        _finish(machine)
    assert len(loaded.vram) == 0x20000
    assert _written(loaded) == _written(vdp)


def test_an_ny_write_past_1024_lines_keeps_vram_and_the_save_state() -> None:
    # 500 lines done, then NY 1000: 1500 lines in all, the last 476 of
    # them a second pass over lines 0-475.
    vdp = _make_vdp()
    _command(vdp, _HMMV, dx=0, dy=0, nx=256, ny=600, clr=0x55)
    _tick_to(vdp, 128 * 600, 128 * 500)
    _write_reg(vdp, 0, _G1)
    _write_reg(vdp, 42, 1000 & 0xFF)
    _write_reg(vdp, 43, 1000 >> 8)
    assert vdp._follow.rows == 1500
    parse_v9938_state(vdp.snapshot_state())
    _write_reg(vdp, 0, _G4)
    _finish(vdp)
    assert len(vdp.vram) == 0x20000
    assert all(value == 0x55 for value in vdp.vram)
