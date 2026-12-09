"""vdp-bitmap-renderer "M5 and M4 without M3 show palette colour 15": R#0 =
0x0C draws palette colour 15 over the display area, 256 dots wide, with no
sprite plane (real SONY HB-F1XD, R0UNDEF.BAS 2026-11-25; openMSX
renderBogus). R#0 = 0x0E stays GRAPHIC 7."""

from msx.vdp.v9938 import V9938
from msx.vdp.v9938_renderer import render_frame
from msx.vdp.vdp import FramebufferFormat
from tests.planar_vram import planar_from_linear

_W = 256
_LINES = 212
_SAT_BASE = 0x3A00          # R#5 = 0x77, R#11 = 0
_COL_BASE = _SAT_BASE - 0x200


def _vdp(r0: int, r1: int = 0x40) -> V9938:
    """A VDP with R#0/R#1 given, 212 lines and a non-zero bitmap in VRAM."""
    vdp = V9938()
    vdp.regs[0] = r0
    vdp.regs[1] = r1
    vdp.regs[9] = 0x80          # LN: 212 lines, no padding rows
    for i in range(0x8000):
        vdp.vram[i] = 0xAA
    return vdp


def _place_collision(vdp: V9938) -> None:
    """Two opaque one-dot sprites at dot 40 of display line 10."""
    vdp.regs[5] = 0x77
    vdp.regs[6] = 0x08          # pattern table 0x4000
    vdp.regs[11] = 0x00
    vdp.vram[0x4000:0x4008] = bytes([0x80, 0, 0, 0, 0, 0, 0, 0])
    for idx, colour in ((0, 3), (1, 4)):
        sat = _SAT_BASE + idx * 4
        vdp.vram[sat:sat + 4] = bytes([9, 40, 0, 0])    # SAT Y 9 -> line 10
        vdp.vram[_COL_BASE + idx * 16] = colour
    vdp.vram[_SAT_BASE + 8] = 0xD8                       # end of the list


def test_r0_0x0c_shows_palette_colour_15() -> None:
    vdp = _vdp(0x0C)
    buf = render_frame(vdp)
    assert len(buf) == _W * _LINES
    assert set(buf) == {15}
    assert vdp.framebuffer_format is FramebufferFormat.PALETTE_INDEX4


def test_r0_0x0c_has_no_sprite_plane() -> None:
    vdp = _vdp(0x0C)
    _place_collision(vdp)
    buf = render_frame(vdp)
    assert set(buf) == {15}
    assert not vdp.status & 0x20                 # no C
    assert vdp.collision_x == 0 and vdp.collision_y == 0


def test_r0_0x0c_with_m1_is_256_dots_wide() -> None:
    vdp = _vdp(0x0C, r1=0x50)
    buf = render_frame(vdp)
    assert vdp.display_width == 256
    assert len(buf) == _W * _LINES
    assert set(buf) == {15}


def test_r0_0x0c_border_is_the_palette_colour_of_r7_low_bits() -> None:
    vdp = _vdp(0x0C)
    vdp.regs[9] = 0x00          # 192 lines: border rows pad the frame
    vdp.regs[7] = 0x34
    buf = render_frame(vdp)
    assert buf[0] == 4 and buf[-1] == 4
    top = (_LINES - 192) // 2
    assert set(buf[top * _W:(top + 192) * _W]) == {15}


def test_r0_0x0e_is_still_graphic7_with_sprites() -> None:
    vdp = _vdp(0x0E)
    vdp.regs[2] = 0x1F          # page 0
    _place_collision(vdp)
    planar_from_linear(vdp)  # built at linear addresses
    buf = render_frame(vdp)
    assert vdp.framebuffer_format is FramebufferFormat.GRB332
    assert buf[0] == 0xAA                        # the GRB332 bitmap byte
    assert vdp.status & 0x20                     # C set
    assert (vdp.collision_x, vdp.collision_y) == (40 + 12, 10 + 8)
