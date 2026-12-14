"""NY writes and S#8/S#9 while a followed block command runs (openspec
vdp-command-engine "An NY write steers a running block fill or copy", "S#8
and S#9 follow a running HMMM"; real SONY HB-F1XD CMDREG2 case N and
CMDSCAN10 case 1, 2026-12-11)."""
from __future__ import annotations

import pytest

from msx.vdp.v9938 import V9938

_G4 = 0x06
_R1_BASE = 0x60
_CE = 0x01
_HMMV = 0xC0
_LMMV = 0x80
_HMMM = 0xD0


def _write_reg(vdp: V9938, reg: int, value: int) -> None:
    vdp.write_port(0x99, value & 0xFF)
    vdp.write_port(0x99, 0x80 | (reg & 0x3F))


def _command(vdp: V9938, cmd: int, sx: int = 0, sy: int = 0, dx: int = 0,
             dy: int = 0, nx: int = 0, ny: int = 0, clr: int = 0) -> None:
    _write_reg(vdp, 17, 32)  # R#17 at R#32, auto-increment on
    for value in (sx & 0xFF, sx >> 8, sy & 0xFF, sy >> 8, dx & 0xFF, dx >> 8,
                  dy & 0xFF, dy >> 8, nx & 0xFF, nx >> 8, ny & 0xFF, ny >> 8,
                  clr, 0x00, cmd):
        vdp.write_port(0x9B, value)


def _make_vdp() -> V9938:
    vdp = V9938()
    _write_reg(vdp, 0, _G4)
    _write_reg(vdp, 1, _R1_BASE)
    return vdp


def _tick_to(vdp: V9938, lines: int, units: int) -> None:
    """Tick until the followed command has done `lines` lines and `units`
    units of the next one (the line kind does not change)."""
    follow = vdp._follow
    done = lines * follow.p_cols[0] + units
    total = follow.p_cols[0] * follow.rows
    target = (total - done) * vdp._cmd_line_total() // (16 * follow.p_cols[0])
    vdp.tick(vdp._cmd_remaining - target)
    assert vdp._follow_units_done() == done


def _reg10(vdp: V9938, lo: int) -> int:
    return vdp.cmd_regs[lo] | ((vdp.cmd_regs[lo + 1] & 0x03) << 8)


def _finish(vdp: V9938) -> int:
    """Run the command to its end; return the T-states it still took."""
    taken = 0
    while vdp._status2 & _CE:
        vdp.tick(64)
        taken += 64
    return taken


def _filled_lines(vdp: V9938, first: int, last: int) -> list[int]:
    return [y for y in range(first, last + 1)
            if all(vdp.vram[y * 128 + c] for c in range(128))]


def _blank_lines(vdp: V9938, first: int, last: int) -> list[int]:
    return [y for y in range(first, last + 1)
            if not any(vdp.vram[y * 128 + c] for c in range(128))]


def test_a_smaller_ny_ends_the_fill_early() -> None:
    vdp = _make_vdp()
    _command(vdp, _HMMV, dy=100, nx=256, ny=100, clr=0xFF)
    full = vdp._cmd_remaining
    line = vdp._cmd_line_total() / 16
    _tick_to(vdp, 33, 98)
    spent = full - vdp._cmd_remaining
    _write_reg(vdp, 42, 10)
    taken = _finish(vdp)
    assert _filled_lines(vdp, 100, 142) == list(range(100, 143))
    assert _blank_lines(vdp, 143, 199) == list(range(143, 200))
    assert _reg10(vdp, 6) == 143
    assert _reg10(vdp, 10) == 0
    assert abs(spent + taken - 43 * line) <= 64 + 1


def test_a_larger_ny_extends_the_fill() -> None:
    vdp = _make_vdp()
    _command(vdp, _HMMV, dy=100, nx=256, ny=10, clr=0xFF)
    _tick_to(vdp, 2, 5)
    _write_reg(vdp, 42, 20)
    _finish(vdp)
    assert _filled_lines(vdp, 100, 121) == list(range(100, 122))
    assert _blank_lines(vdp, 122, 122) == [122]
    assert _reg10(vdp, 6) == 122
    assert _reg10(vdp, 10) == 0


def test_the_live_ny_keeps_the_other_registers_bits() -> None:
    vdp = _make_vdp()
    _command(vdp, _HMMV, dy=0, nx=256, ny=300, clr=0xFF)
    _tick_to(vdp, 5, 0)
    _write_reg(vdp, 42, 10)
    _finish(vdp)
    assert len(_filled_lines(vdp, 0, 300)) == 271
    assert _reg10(vdp, 6) == 271
    assert _reg10(vdp, 10) == 0


@pytest.mark.parametrize("cmd", [_LMMV, _HMMM])
def test_lmmv_and_hmmm_take_the_write_too(cmd: int) -> None:
    vdp = _make_vdp()
    if cmd == _HMMM:
        for y in range(300, 400):
            vdp.vram[y * 128:y * 128 + 128] = b"\x77" * 128
    _command(vdp, cmd, sy=300, dy=100, nx=256, ny=100, clr=0x07)
    _tick_to(vdp, 33, 98)
    _write_reg(vdp, 42, 10)
    _finish(vdp)
    assert _filled_lines(vdp, 100, 142) == list(range(100, 143))
    assert _blank_lines(vdp, 143, 199) == list(range(143, 200))
    assert _reg10(vdp, 6) == 143
    assert _reg10(vdp, 10) == 0
    if cmd == _HMMM:
        assert _reg10(vdp, 2) == 343


def _read_status(vdp: V9938, reg: int) -> int:
    _write_reg(vdp, 15, reg)
    value = vdp.read_port(0x99)
    _write_reg(vdp, 15, 0)
    return value


def test_s8_shows_the_source_x_during_the_copy() -> None:
    vdp = _make_vdp()
    _command(vdp, _HMMM, sx=100, sy=0, dx=0, dy=512, nx=156, ny=200)
    _tick_to(vdp, 13, 68)
    assert _read_status(vdp, 8) == 0xEC
    assert _read_status(vdp, 9) == 0xFE


def test_s8_reads_sx_after_the_end() -> None:
    vdp = _make_vdp()
    _command(vdp, _HMMM, sx=100, sy=0, dx=0, dy=512, nx=156, ny=200)
    _tick_to(vdp, 13, 68)
    _finish(vdp)
    assert _read_status(vdp, 8) == 0x64
    assert _read_status(vdp, 9) == 0xFE


def test_a_command_dispatched_next_keeps_the_registers_written() -> None:
    vdp = _make_vdp()
    _command(vdp, _HMMV, dy=0, nx=256, ny=100, clr=0xFF)
    lines_done = 3
    _tick_to(vdp, lines_done, 10)
    _command(vdp, _LMMV, dx=0, dy=50, nx=4, ny=8, clr=0x0F)
    _finish(vdp)
    for y in range(50, 58):
        assert vdp.vram[y * 128] == 0xFF and vdp.vram[y * 128 + 1] == 0xFF
    assert vdp.vram[58 * 128] == 0x00
    # The R#38-R#42 writes steered the HMMV from its line in progress (as
    # openMSX; real HB-F1XD CMDREG3 for DY, NX and NY): the rest of line 3
    # went to line 50 (DY 50), lines 51-57 got 2 bytes (NX 4), and NY 8
    # ended it at line 57.
    assert _filled_lines(vdp, 0, 2) == [0, 1, 2]
    assert all(vdp.vram[3 * 128 + c] == 0xFF for c in range(10))
    assert not any(vdp.vram[3 * 128 + c] for c in range(10, 128))
    assert all(vdp.vram[50 * 128 + c] == 0xFF for c in range(10, 128))
    assert not any(vdp.vram[50 * 128 + c] for c in range(2, 10))
    for y in range(51, 58):
        assert not any(vdp.vram[y * 128 + c] for c in range(2, 128))
    assert _blank_lines(vdp, 4, 49) == list(range(4, 50))


def test_the_live_ny_survives_a_save_state() -> None:
    vdp = _make_vdp()
    _command(vdp, _HMMV, dy=100, nx=256, ny=100, clr=0xFF)
    _tick_to(vdp, 33, 98)
    _write_reg(vdp, 42, 10)
    saved = vdp.snapshot_state()
    assert saved["cmd_engine"]["follow"]["steered"]
    other = _make_vdp()
    other.vram[:] = vdp.vram
    other.restore_state(saved)
    _finish(other)
    assert _reg10(other, 6) == 143
    assert _reg10(other, 10) == 0
