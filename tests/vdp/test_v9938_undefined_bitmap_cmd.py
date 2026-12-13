"""Command writes with R#0 = 0x0C (M5 and M4, no M3) and the DX/DY a command
leaves (openspec vdp-command-engine "The engine keeps the DX and DY a command
leaves", "Dot and fill writes with R#0 = 0x0C"; real SONY HB-F1XD R0CMD2.BAS
2026-12-08 and R0CMD3.BAS 2026-12-11)."""
from __future__ import annotations

import pytest

from msx.vdp.v9938 import V9938, parse_v9938_state

_G4 = 0x06
_G7 = 0x0E
_R0C = 0x0C
_PSET = 0x5
_LMMV = 0x8
_LMMM = 0x9
_HMMV = 0xC
_HMMM = 0xD


def _make_vdp(r0: int = _G4) -> V9938:
    vdp = V9938()
    vdp.regs[0] = r0
    vdp.regs[1] = 0x60
    return vdp


def _run(vdp: V9938, r0: int, cmd: int, *, sx: int = 0, sy: int = 0,
         dx: int = 0, dy: int = 0, nx: int = 0, ny: int = 0,
         clr: int = 0) -> None:
    """Set R#0, load R#32-R#45 and dispatch `cmd` (LOG IMP) through R#46."""
    vdp.regs[0] = r0
    vdp.write_port(0x99, 32)
    vdp.write_port(0x99, 0x80 | 17)  # R#17 at R#32, auto-increment
    for value in (sx & 0xFF, sx >> 8, sy & 0xFF, sy >> 8,
                  dx & 0xFF, dx >> 8, dy & 0xFF, dy >> 8,
                  nx & 0xFF, nx >> 8, ny & 0xFF, ny >> 8, clr, 0, cmd << 4):
        vdp.write_port(0x9B, value)


def _clear(vdp: V9938) -> None:
    vdp.vram[:] = bytes(len(vdp.vram))


def _written(vdp: V9938) -> list[tuple[int, int]]:
    return [(addr, value) for addr, value in enumerate(vdp.vram) if value]


def _recorded(vdp: V9938) -> tuple[int, int]:
    return vdp._prev_dx, vdp._prev_dy


# --- The engine keeps the DX and DY a command leaves ---------------------

def test_a_block_command_leaves_dy_plus_ny() -> None:
    vdp = _make_vdp()
    _run(vdp, _G4, _HMMV, dx=0, dy=10, nx=2, ny=1)
    assert _recorded(vdp) == (0, 11)


def test_a_move_command_leaves_dx_and_dy_plus_ny() -> None:
    vdp = _make_vdp()
    _run(vdp, _G4, _HMMM, sx=50, sy=31, dx=7, dy=10, nx=2, ny=1)
    assert _recorded(vdp) == (7, 11)


def test_pset_leaves_its_own_dx_and_dy() -> None:
    vdp = _make_vdp(_G7)
    _run(vdp, _G7, _PSET, dx=5, dy=13)
    assert _recorded(vdp) == (5, 13)


def test_reset_clears_the_recorded_values() -> None:
    vdp = _make_vdp()
    _run(vdp, _G4, _PSET, dx=33, dy=7)
    vdp.reset()
    assert _recorded(vdp) == (0, 0)


def test_stop_leaves_the_recorded_values() -> None:
    vdp = _make_vdp()
    _run(vdp, _G4, _PSET, dx=33, dy=7)
    _run(vdp, _G4, 0x0, dx=100, dy=100)
    assert _recorded(vdp) == (33, 7)


def test_an_lmmc_transfer_records_its_end_line() -> None:
    vdp = _make_vdp()
    _run(vdp, _G4, 0xB, dx=4, dy=10, nx=1, ny=2, clr=1)  # first dot from CLR
    vdp.write_port(0x99, 1)
    vdp.write_port(0x99, 0x80 | 44)  # second (last) dot
    assert _recorded(vdp) == (4, 12)


# --- Dot and fill writes with R#0 = 0x0C ---------------------------------

def test_pset_takes_x_from_the_previous_command() -> None:
    vdp = _make_vdp()
    _run(vdp, _G4, _PSET, dx=255, dy=10)
    _clear(vdp)
    _run(vdp, _R0C, _PSET, dx=100, dy=20, clr=0x7E)
    assert _written(vdp) == [(0x00A7F, 0x0E)]


def test_pset_takes_y_bit_0_from_the_previous_block_command() -> None:
    vdp = _make_vdp()
    _run(vdp, _G4, _HMMV, dx=0, dy=10, nx=2, ny=1)
    _clear(vdp)
    _run(vdp, _R0C, _PSET, dx=100, dy=20, clr=0x7E)
    assert _written(vdp) == [(0x00A80, 0xE0)]


def test_an_r0_0c_command_is_recorded_like_any_other() -> None:
    vdp = _make_vdp()
    _run(vdp, _R0C, _PSET, dx=100, dy=20, clr=0x7E)
    _clear(vdp)
    _run(vdp, _R0C, _PSET, dx=100, dy=20, clr=0x7E)
    assert _written(vdp) == [(0x00A32, 0xE0)]


def test_lmmv_writes_one_nibble_for_the_whole_line() -> None:
    vdp = _make_vdp()
    _run(vdp, _G4, _PSET, dx=3, dy=11)
    _clear(vdp)
    _run(vdp, _R0C, _LMMV, dx=100, dy=20, nx=4, ny=1, clr=0x5C)
    assert _written(vdp) == [(0x00A81, 0x0C)]


def test_hmmv_writes_the_whole_byte_once_per_line() -> None:
    vdp = _make_vdp()
    _run(vdp, _G4, _PSET, dx=3, dy=11)
    _clear(vdp)
    _run(vdp, _R0C, _HMMV, dx=100, dy=20, nx=4, ny=1, clr=0xAB)
    assert _written(vdp) == [(0x00A81, 0xAB)]


def test_lines_that_differ_only_in_bit_0_share_a_byte() -> None:
    vdp = _make_vdp()
    _run(vdp, _R0C, _LMMV, dx=17, dy=5, nx=1, ny=1, clr=0x5C)
    _clear(vdp)
    _run(vdp, _R0C, _LMMV, dx=17, dy=5, nx=3, ny=3, clr=0x5C)
    assert _written(vdp) == [(0x00208, 0x0C), (0x00308, 0x0C)]


def test_other_commands_keep_the_graphic_7_path() -> None:
    vdp = _make_vdp(_R0C)
    vdp.vram[0] = 0x7E
    _run(vdp, _R0C, _LMMM, sx=0, sy=0, dx=33, dy=7, nx=1, ny=1)
    vdp.vram[0] = 0
    assert _written(vdp) == [(0x00721, 0x7E)]


def test_the_write_back_and_ce_are_those_of_the_graphic_7_path() -> None:
    vdp = _make_vdp()
    _run(vdp, _R0C, _HMMV, dx=16, dy=2, nx=4, ny=2, clr=0xAB)
    assert vdp.cmd_regs[6] == 4 and vdp.cmd_regs[10] == 0  # DY + NY, NY 0
    assert vdp._cmd_active


def test_the_recorded_values_survive_a_save_state() -> None:
    vdp = _make_vdp()
    _run(vdp, _G4, _PSET, dx=255, dy=11)
    state = parse_v9938_state(vdp.snapshot_state())
    other = _make_vdp()
    other.restore_state(state)
    _clear(other)
    _run(other, _R0C, _PSET, dx=100, dy=20, clr=0x7E)
    assert _written(other) == [(0x00AFF, 0x0E)]


# --- Replays of the real HB-F1XD runs ------------------------------------

# R0CMD3: (prep R#0, prep command, SX, SY, DX, DY, NX, NY), then PSET 100,20
# 7Eh with R#0 = 0x0C (15: LMMV 5Ch, 16: HMMV ABh, 100,20 4x1), and the
# one byte the real machine wrote (2026-12-11).
_R0CMD3 = [
    ((_G4, _PSET, 0, 0, 0, 10, 0, 0), None, (0x00A00, 0xE0)),
    ((_G4, _PSET, 0, 0, 1, 10, 0, 0), None, (0x00A00, 0x0E)),
    ((_G4, _PSET, 0, 0, 254, 10, 0, 0), None, (0x00A7F, 0xE0)),
    ((_G4, _PSET, 0, 0, 255, 10, 0, 0), None, (0x00A7F, 0x0E)),
    ((_G4, _PSET, 0, 0, 0, 11, 0, 0), None, (0x00A80, 0xE0)),
    ((_G4, _PSET, 0, 0, 255, 11, 0, 0), None, (0x00AFF, 0x0E)),
    ((_G4, _PSET, 0, 0, 0, 511, 0, 0), None, (0x00A80, 0xE0)),
    ((_R0C, _PSET, 0, 0, 100, 20, 0, 0), None, (0x00A32, 0xE0)),
    ((_G4, _HMMV, 0, 0, 0, 10, 2, 1), None, (0x00A80, 0xE0)),
    ((_G4, _HMMV, 0, 0, 0, 10, 2, 2), None, (0x00A00, 0xE0)),
    ((_G4, _LMMV, 0, 0, 3, 10, 5, 3), None, (0x00A81, 0x0E)),
    ((_G4, _HMMM, 50, 31, 7, 10, 2, 1), None, (0x00A83, 0x0E)),
    ((_G4, _LMMM, 60, 41, 9, 10, 2, 2), None, (0x00A04, 0x0E)),
    ((_G7, _PSET, 0, 0, 5, 13, 0, 0), None, (0x00A82, 0x0E)),
    ((_G4, _PSET, 0, 0, 3, 11, 0, 0), (_LMMV, 4, 1, 0x5C), (0x00A81, 0x0C)),
    ((_G4, _PSET, 0, 0, 3, 11, 0, 0), (_HMMV, 4, 1, 0xAB), (0x00A81, 0xAB)),
]


@pytest.mark.parametrize(("prep", "command", "expected"), _R0CMD3,
                         ids=[str(k + 1) for k in range(len(_R0CMD3))])
def test_r0cmd3_cases(prep: tuple[int, ...], command: tuple[int, ...] | None,
                      expected: tuple[int, int]) -> None:
    r0, cmd, sx, sy, dx, dy, nx, ny = prep
    vdp = _make_vdp()
    _run(vdp, r0, cmd, sx=sx, sy=sy, dx=dx, dy=dy, nx=nx, ny=ny)
    _clear(vdp)
    cmd2, nx2, ny2, clr2 = command if command else (_PSET, 0, 0, 0x7E)
    _run(vdp, _R0C, cmd2, dx=100, dy=20, nx=nx2, ny=ny2, clr=clr2)
    assert _written(vdp) == [expected]


# R0CMD2: each case clears VRAM and runs one command; the cases run in this
# order, so each one follows the previous case's command (R#0, command, DX,
# DY, NX, NY, CLR, the bytes the real machine wrote, 2026-12-08). Case 1
# follows a command the program did not run; the reset values (0, 0) give
# the same byte.
_R0CMD2 = [
    (_R0C, _PSET, 0, 7, 0, 0, 0x7E, [(0x00300, 0xE0)]),
    (_R0C, _PSET, 1, 7, 0, 0, 0x7E, [(0x00380, 0xE0)]),
    (_R0C, _PSET, 2, 7, 0, 0, 0x7E, [(0x00380, 0x0E)]),
    (_R0C, _PSET, 3, 7, 0, 0, 0x7E, [(0x00381, 0xE0)]),
    (_R0C, _PSET, 16, 7, 0, 0, 0x7E, [(0x00381, 0x0E)]),
    (_R0C, _PSET, 17, 7, 0, 0, 0x7E, [(0x00388, 0xE0)]),
    (_R0C, _PSET, 32, 7, 0, 0, 0x7E, [(0x00388, 0x0E)]),
    (_R0C, _PSET, 33, 7, 0, 0, 0x7E, [(0x00390, 0xE0)]),
    (_R0C, _PSET, 128, 7, 0, 0, 0x7E, [(0x00390, 0x0E)]),
    (_R0C, _PSET, 255, 7, 0, 0, 0x7E, [(0x003C0, 0xE0)]),
    (_R0C, _PSET, 33, 0, 0, 0, 0x7E, [(0x000FF, 0x0E)]),
    (_R0C, _PSET, 33, 1, 0, 0, 0x7E, [(0x00010, 0x0E)]),
    (_R0C, _PSET, 33, 2, 0, 0, 0x7E, [(0x00190, 0x0E)]),
    (_R0C, _PSET, 33, 3, 0, 0, 0x7E, [(0x00110, 0x0E)]),
    (_R0C, _PSET, 33, 6, 0, 0, 0x7E, [(0x00390, 0x0E)]),
    (_R0C, _PSET, 33, 8, 0, 0, 0x7E, [(0x00410, 0x0E)]),
    (_R0C, _PSET, 33, 256, 0, 0, 0x7E, [(0x08010, 0x0E)]),
    (_R0C, _PSET, 33, 300, 0, 0, 0x7E, [(0x09610, 0x0E)]),
    (_R0C, _PSET, 33, 511, 0, 0, 0x7E, [(0x0FF10, 0x0E)]),
    (_R0C, _PSET, 33, 512, 0, 0, 0x7E, [(0x10090, 0x0E)]),
    (_R0C, _PSET, 33, 7, 0, 0, 0x5C, [(0x00310, 0x0C)]),
    (_G7, _PSET, 33, 7, 0, 0, 0x7E, [(0x10390, 0x7E)]),
    (_G4, _PSET, 33, 7, 0, 0, 0x7E, [(0x00390, 0x0E)]),
    (_R0C, _LMMV, 17, 5, 1, 1, 0x5C, [(0x00290, 0x0C)]),
    (_R0C, _LMMV, 17, 5, 2, 1, 0x5C, [(0x00208, 0x0C)]),
    (_R0C, _LMMV, 17, 5, 3, 1, 0x5C, [(0x00208, 0x0C)]),
    (_R0C, _LMMV, 17, 5, 8, 1, 0x5C, [(0x00208, 0x0C)]),
    (_R0C, _LMMV, 17, 5, 3, 3, 0x5C, [(0x00208, 0x0C), (0x00308, 0x0C)]),
    (_R0C, _HMMV, 16, 2, 2, 1, 0xAB, [(0x00108, 0xAB)]),
    (_R0C, _HMMV, 16, 2, 4, 2, 0xAB, [(0x00188, 0xAB)]),
    (_R0C, _HMMV, 16, 300, 2, 1, 0x3C, [(0x09608, 0x3C)]),
    (_R0C, _HMMV, 0, 0, 2, 1, 0x3C, [(0x00088, 0x3C)]),
]


def test_r0cmd2_cases_in_order() -> None:
    vdp = _make_vdp()
    results = []
    for r0, cmd, dx, dy, nx, ny, clr, _ in _R0CMD2:
        _clear(vdp)
        _run(vdp, r0, cmd, dx=dx, dy=dy, nx=nx, ny=ny, clr=clr)
        results.append(_written(vdp))
    assert results == [case[7] for case in _R0CMD2]
