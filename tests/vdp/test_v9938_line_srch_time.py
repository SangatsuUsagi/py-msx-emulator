"""LINE and SRCH CE time in GRAPHIC 4-7: openspec vdp-command-engine "LINE and
SRCH hold CE per dot" (real SONY HB-F1XD CMDTIME8.BAS, 2026-12-11)."""
from __future__ import annotations

import pytest

from msx.vdp.v9938 import V9938

_LINE = 0x7
_SRCH = 0x6
_CE = 0x01
_BD = 0x10
_ON = 0x40          # R#1 BL
_OFF = 0x00
_LINE_T = 228       # CPU T-states per scanline
_POLL_T = 37        # one S#2 read of the CMDTIME5 loop


def _vdp(r0: int = 0x06, r1: int = _ON, line: int = 0) -> V9938:
    """A VDP in the mode R#0/R#1 at the start of `line` (212 lines)."""
    vdp = V9938()
    vdp.regs[0] = r0
    vdp.regs[1] = r1
    vdp.regs[9] = 0x80
    vdp.begin_scanline(line)
    return vdp


def _run(vdp: V9938, cmd: int, sx: int = 0, sy: int = 0, dx: int = 0,
         dy: int = 0, nx: int = 0, ny: int = 0, clr: int = 0, arg: int = 0) -> None:
    """Write R#32-R#45 with auto-increment, then R#46."""
    vdp.write_port(0x99, 32)
    vdp.write_port(0x99, 0x80 | 17)
    for value in (sx & 0xFF, sx >> 8, sy & 0xFF, sy >> 8, dx & 0xFF, dx >> 8,
                  dy & 0xFF, dy >> 8, nx & 0xFF, nx >> 8, ny & 0xFF, ny >> 8,
                  clr, arg, cmd << 4):
        vdp.write_port(0x9B, value)


def _ce(vdp: V9938) -> int:
    return vdp._status2 & _CE


def test_a_horizontal_line_on_a_blank_line() -> None:
    vdp = _vdp(r1=_OFF)
    _run(vdp, _LINE, dx=0, dy=10, nx=255, ny=0, clr=3)
    assert _ce(vdp) == 1
    assert vdp.vram[10 * 128] == 0x33 and vdp.vram[10 * 128 + 127] == 0x33
    assert vdp._cmd_remaining == (256 * 305 + 278) // 16 == 4897


def test_minor_steps_add_their_cost() -> None:
    vdp = _vdp()
    _run(vdp, _LINE, dx=0, dy=10, nx=255, ny=127, clr=3)
    assert vdp._cmd_minor_steps == 127
    assert vdp._cmd_remaining == (256 * 365 + 127 * 178 + 308) // 16 == 7272


def test_maj_1_costs_the_same_per_dot() -> None:
    vdp = _vdp()
    _run(vdp, _LINE, dx=250, dy=0, nx=200, ny=0, clr=3, arg=0x01)
    assert vdp._cmd_remaining == (201 * 365 + 308) // 16 == 4604


def test_a_line_cut_at_the_edge_counts_the_dots_drawn() -> None:
    vdp = _vdp(r1=_OFF)
    _run(vdp, _LINE, dx=250, dy=0, nx=20, ny=0, clr=3)
    assert vdp._cmd_line_units == 6
    assert vdp._cmd_remaining == (6 * 305 + 278) // 16 == 131


@pytest.mark.parametrize(("r1", "expected"), [(_OFF, 3798), (_ON, 5332)])
def test_srch_that_runs_to_the_border(r1: int, expected: int) -> None:
    vdp = _vdp(r1=r1)
    _run(vdp, _SRCH, sx=0, sy=300, clr=5)
    assert vdp._status2 & _BD == 0
    assert vdp._cmd_line_units == 256
    assert vdp._cmd_remaining == expected


def test_srch_that_hits_at_the_origin() -> None:
    vdp = _vdp(r1=_OFF)
    _run(vdp, _SRCH, sx=0, sy=300, clr=0)
    assert vdp._status2 & _BD
    assert _ce(vdp) == 1
    assert vdp._cmd_remaining == (237 + 103) // 16 == 21


def test_sprites_off_takes_the_display_on_cost() -> None:
    vdp = V9938()
    vdp.regs[0] = 0x06
    vdp.regs[1] = _ON
    vdp.regs[8] = 0x02          # SPD
    vdp.begin_scanline(0)
    _run(vdp, _LINE, dx=0, dy=10, nx=255, ny=0, clr=3)
    assert vdp._cmd_remaining == (256 * 365 + 308) // 16
    _run(vdp, _SRCH, sx=0, sy=300, clr=5)
    assert vdp._cmd_remaining == (256 * 332 + 321) // 16


def test_a_line_kind_change_rescales_a_line() -> None:
    vdp = _vdp(line=200)
    _run(vdp, _LINE, dx=0, dy=300, nx=255, ny=127, clr=3)
    vdp.tick(1000)
    left = vdp._cmd_remaining
    vdp.begin_scanline(212)
    assert vdp._cmd_remaining == (left * 89153 + 116353) // 116354
    assert 89153 == 256 * 305 + 127 * 85 + 278
    assert 116354 == 256 * 365 + 127 * 178 + 308


@pytest.mark.parametrize("cmd", [_LINE, _SRCH])
def test_outside_the_bitmap_modes_line_and_srch_stay_untimed(cmd: int) -> None:
    vdp = _vdp(r0=0x00)         # GRAPHIC 1
    _run(vdp, cmd, sx=0, sy=0, dx=0, dy=0, nx=255, clr=5)
    assert _ce(vdp) == 0


def test_ce_clears_after_the_time() -> None:
    vdp = _vdp(r1=_OFF)
    _run(vdp, _SRCH, sx=0, sy=300, clr=5)
    vdp.tick(3797)
    assert _ce(vdp) == 1
    vdp.tick(1)
    assert _ce(vdp) == 0


# --- CMDTIME8 replay -------------------------------------------------------
# (command, registers, real counts: SCREEN 5 on, off, SCREEN 8 on, off)
_CMDTIME8 = [
    (_LINE, {"dx": 0, "dy": 256, "nx": 0, "clr": 3}, (2, 2, 2, 1)),
    (_LINE, {"dx": 0, "dy": 260, "nx": 63, "clr": 3}, (40, 34, 40, 34)),
    (_LINE, {"dx": 0, "dy": 264, "nx": 255, "clr": 3}, (159, 133, 159, 133)),
    (_LINE, {"dx": 0, "dy": 268, "nx": 255, "ny": 127, "clr": 3}, (197, 151, 197, 151)),
    (_LINE, {"dx": 250, "dy": 256, "nx": 200, "clr": 3, "arg": 0x01}, (125, 104, 125, 104)),
    (_SRCH, {"sx": 0, "sy": 300, "clr": 0}, (1, 1, 2, 1)),
    (_SRCH, {"sx": 0, "sy": 300, "clr": 5}, (145, 103, 144, 103)),
    (_SRCH, {"sx": 128, "sy": 300, "clr": 5}, (73, 52, 73, 52)),
    (_SRCH, {"sx": 255, "sy": 300, "clr": 5, "arg": 0x04}, (145, 103, 144, 103)),
]
_COLUMNS = [(0x06, _ON), (0x06, _OFF), (0x0E, _ON), (0x0E, _OFF)]


def _polled_count(vdp: V9938) -> int:
    """S#2 reads every 37 T-states until one reads CE 0, counting that read,
    with a new scanline every 228 T-states from line 0."""
    count = 0
    line = 0
    line_t = 0
    while True:
        vdp.tick(_POLL_T)
        line_t += _POLL_T
        if line_t >= _LINE_T:
            line_t -= _LINE_T
            line += 1
            vdp.begin_scanline(line)
        count += 1
        if not _ce(vdp):
            return count


@pytest.mark.parametrize(("cmd", "regs", "real"), _CMDTIME8)
@pytest.mark.parametrize("column", range(4))
def test_cmdtime8_counts(cmd: int, regs: dict[str, int],
                         real: tuple[int, int, int, int], column: int) -> None:
    r0, r1 = _COLUMNS[column]
    vdp = _vdp(r0=r0, r1=r1)
    _run(vdp, cmd, **regs)
    assert abs(_polled_count(vdp) - real[column]) <= 1
