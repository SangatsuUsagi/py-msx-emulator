"""vdp-command-engine "S#8 and S#9 read the last command's SX" (real SONY
HB-F1XD, extras/HB-F1XD/CMDSCAN8.BAS and CMDSCAN9.BAS, 2026-12-07)."""
from __future__ import annotations

from msx.vdp.v9938 import V9938

_G4 = 0x06  # GRAPHIC 4 (SCREEN 5)
_BD = 0x10
_POINT, _PSET, _SRCH, _LINE, _LMCM = 0x4, 0x5, 0x6, 0x7, 0xA
_LMMM, _HMMV, _STOP = 0x9, 0xC, 0x0


def _make_vdp(r0: int = _G4) -> V9938:
    vdp = V9938()
    vdp.regs[0] = r0
    vdp.regs[1] = 0x60  # BL=1
    return vdp


def _write_reg(vdp: V9938, reg: int, value: int) -> None:
    vdp.write_port(0x99, value & 0xFF)
    vdp.write_port(0x99, 0x80 | (reg & 0x3F))


def _write_cmd_regs(vdp: V9938, values: list[int]) -> None:
    _write_reg(vdp, 17, 32)  # R#17 at R#32, auto-increment
    for value in values:
        vdp.write_port(0x9B, value & 0xFF)


def _dispatch(vdp: V9938, cmd: int, sx: int = 0, sy: int = 0, dx: int = 0,
              dy: int = 0, nx: int = 0, ny: int = 0, clr: int = 0,
              arg: int = 0) -> None:
    _write_cmd_regs(vdp, [
        sx, sx >> 8, sy, sy >> 8, dx, dx >> 8, dy, dy >> 8,
        nx, nx >> 8, ny, ny >> 8, clr, arg, cmd << 4,
    ])


def _read_status(vdp: V9938, reg: int) -> int:
    _write_reg(vdp, 15, reg)
    return vdp.read_port(0x99)


def _s8_s9(vdp: V9938) -> tuple[int, int]:
    return _read_status(vdp, 8), _read_status(vdp, 9)


def _lmcm_sx77(vdp: V9938) -> None:
    """The CMDSCAN8/9 preamble: LMCM with SX 77, one dot, read until CE 0."""
    _dispatch(vdp, _LMCM, sx=77, nx=1, ny=1)
    _read_status(vdp, 7)
    assert _read_status(vdp, 2) & 0x01 == 0


def test_a_dot_command_leaves_sx() -> None:
    vdp = _make_vdp()
    _lmcm_sx77(vdp)
    assert _s8_s9(vdp) == (0x4D, 0xFE)
    _dispatch(vdp, _PSET, sx=123, dx=200, dy=256, clr=5)
    assert _s8_s9(vdp) == (0x7B, 0xFE)


def test_a_byte_command_keeps_sx_bit_0() -> None:
    vdp = _make_vdp()
    _dispatch(vdp, _HMMV, sx=123, dx=10, dy=268, nx=10, ny=2, clr=0x55)
    assert _s8_s9(vdp) == (0x7B, 0xFE)


def test_a_copy_ends_with_sx() -> None:
    vdp = _make_vdp()
    _dispatch(vdp, _LMMM, sx=200, sy=0, dx=10, dy=264, nx=10, ny=2)
    assert _s8_s9(vdp) == (0xC8, 0xFE)


def test_line_leaves_sx() -> None:
    vdp = _make_vdp()
    _dispatch(vdp, _LINE, sx=123, dx=10, dy=256, nx=10, ny=4, clr=5)
    assert _s8_s9(vdp) == (0x7B, 0xFE)


def test_srch_stops_at_the_dot_it_finds() -> None:
    vdp = _make_vdp()
    vdp.vram[75] = 0x50  # dot (150, 0) = 5
    _dispatch(vdp, _SRCH, sx=123, sy=0, clr=5)
    assert _read_status(vdp, 2) & _BD
    assert _s8_s9(vdp) == (0x96, 0xFE)


def test_srch_that_finds_nothing_reads_256() -> None:
    vdp = _make_vdp()
    _dispatch(vdp, _SRCH, sx=200, sy=0, clr=15)
    assert _s8_s9(vdp) == (0x00, 0xFF)


def test_a_register_write_alone_leaves_x() -> None:
    vdp = _make_vdp()
    _lmcm_sx77(vdp)
    _write_cmd_regs(vdp, [123, 0])
    assert _s8_s9(vdp) == (0x4D, 0xFE)


def test_stop_leaves_x() -> None:
    vdp = _make_vdp()
    _lmcm_sx77(vdp)
    _dispatch(vdp, _STOP, sx=123)
    assert _s8_s9(vdp) == (0x4D, 0xFE)


def test_outside_the_bitmap_modes() -> None:
    vdp = _make_vdp(r0=0x00)  # GRAPHIC 1
    _dispatch(vdp, _POINT, sx=200, sy=0)
    assert _s8_s9(vdp) == (0xC8, 0xFE)


def test_s9_before_any_command_other_than_stop() -> None:
    # The R#15 = 9 scenario: 0xFE after power-on, also after a STOP.
    vdp = _make_vdp()
    assert _read_status(vdp, 9) == 0xFE
    _dispatch(vdp, _STOP, sx=300)
    assert _read_status(vdp, 9) == 0xFE
