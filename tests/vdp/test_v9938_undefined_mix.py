"""vdp-tile-modes "V9938 undefined M1/M2/M3 mixes show palette colour 15":
with M4 and M5 clear and two or three of M1, M2, M3 set, the V9938 shows
palette colour 15 over 256 dots, keeps the R#7 border and has no sprite plane
(real SONY HB-F1XD, MIXED4/MIXED5 2026-12-07 and MIXED6 2026-12-08; openMSX
CharacterConverter renderBlank and DisplayMode::getSpriteMode)."""

import pytest

from msx.vdp.v9938 import V9938
from msx.vdp.v9938_renderer import render_frame

_W = 256
_SAT = 0x1B00               # R#5 = 0x36 (sprite mode 1)
_PAT = 0x3800               # R#6 = 0x07

_M3M2 = (0x02, 0x48)
_M1_MIXES = [(0x02, 0x50), (0x00, 0x58), (0x02, 0x58)]   # M3+M1, M2+M1, M3+M2+M1


def _vdp(r0: int, r1: int, r9: int = 0x80) -> V9938:
    """A VDP with R#0/R#1 given, R#7 = 0x04 and non-zero tables in VRAM."""
    vdp = V9938()
    vdp.regs[0] = r0
    vdp.regs[1] = r1
    vdp.regs[2] = 0x06      # name table 0x1800
    vdp.regs[3] = 0xFF      # colour table 0x2000 (GRAPHIC2 mask all ones)
    vdp.regs[4] = 0x03      # pattern table 0x0000
    vdp.regs[7] = 0x04
    vdp.regs[9] = r9
    for i in range(0x4000):
        vdp.vram[i] = 0xAA
    return vdp


def _place_sprites(vdp: V9938) -> None:
    """Five 8x8 sprites on display line 10; sprites 0 and 1 overlap at dot 40."""
    vdp.regs[5] = 0x36
    vdp.regs[6] = 0x07
    vdp.vram[_PAT:_PAT + 8] = bytes([0x80, 0, 0, 0, 0, 0, 0, 0])
    xs = (40, 40, 80, 120, 160)
    for idx, x in enumerate(xs):
        sat = _SAT + idx * 4
        vdp.vram[sat:sat + 4] = bytes([9, x, 0, 3 + idx])   # SAT Y 9 -> line 10
    vdp.vram[_SAT + len(xs) * 4] = 0xD0


def test_m3_m2_shows_palette_colour_15() -> None:
    vdp = _vdp(*_M3M2)
    buf = render_frame(vdp)
    assert set(buf) == {15}


@pytest.mark.parametrize(("r0", "r1"), _M1_MIXES)
def test_m1_mixes_show_palette_colour_15_over_256_dots(r0: int, r1: int) -> None:
    vdp = _vdp(r0, r1)
    buf = render_frame(vdp)
    assert vdp.display_width == _W
    assert len(buf) % _W == 0
    for y in range(len(buf) // _W):
        row = buf[y * _W:(y + 1) * _W]
        assert set(row) == {15}, y      # no 8-dot border strip on either side


@pytest.mark.parametrize(("r0", "r1"), [_M3M2] + _M1_MIXES)
def test_fill_follows_palette_15_and_border_keeps_r7(r0: int, r1: int) -> None:
    vdp = _vdp(r0, r1, r9=0x00)          # 192 lines: rows below are border
    vdp.palette[4] = 0b000_000_111       # border colour: blue
    for value, rgb in ((0b000_000_000, (0, 0, 0)), (0b011_011_011, None)):
        vdp.palette[15] = value
        buf = render_frame(vdp)
        out = vdp.to_rgb24(buf)
        mid = (len(buf) // _W // 2) * _W
        area = tuple(out[mid * 3:mid * 3 + 3])
        border = tuple(out[0:3])          # a 192-line frame is centred: row 0 is border
        if rgb is not None:
            assert area == rgb
        else:
            assert area[0] == area[1] == area[2] and 0 < area[0] < 255   # dark grey
        assert buf[mid] == 15
        assert buf[0] == 4 and buf[-1] == 4   # border rows are R#7 bits 3:0
        assert border == (0, 0, 255)


def test_mix_has_no_sprite_plane() -> None:
    vdp = _vdp(*_M3M2)
    _place_sprites(vdp)
    buf = render_frame(vdp)
    vdp.check_sprite_lines(192)
    assert set(buf) == {15}
    assert not vdp.status & 0x60          # no 5S, no C
    assert vdp.collision_x == 0 and vdp.collision_y == 0


@pytest.mark.parametrize(("r0", "r1"), [(0x00, 0x50), (0x00, 0x48), (0x02, 0x40), (0x00, 0x40)])
def test_defined_modes_keep_their_drawing(r0: int, r1: int) -> None:
    vdp = _vdp(r0, r1)
    buf = render_frame(vdp)
    assert set(buf) != {15}


def test_graphic2_keeps_its_sprites() -> None:
    vdp = _vdp(0x02, 0x40)
    _place_sprites(vdp)
    buf = render_frame(vdp)
    vdp.check_sprite_lines(192)
    assert buf[10 * _W + 40] == 3
    assert vdp.status & 0x20              # C from sprites 0 and 1
    assert vdp.status & 0x40              # 5S: five sprites on line 10
