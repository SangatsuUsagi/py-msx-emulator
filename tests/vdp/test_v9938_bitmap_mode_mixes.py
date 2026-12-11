"""M4 or M5 (R#0) with M1 or M2 (R#1): openspec vdp-bitmap-renderer "M4 or
M5 with M1 or M2 show palette colour 15", vdp-v9938 "V9938 display width"
and vdp-command-engine "M1 or M2 makes a command run outside the bitmap
modes" (real SONY HB-F1XD MIXED8.BAS, 2026-12-11)."""
from __future__ import annotations

import pytest

from msx.vdp.v9938 import V9938
from msx.vdp.v9938_renderer import render_frame
from msx.vdp.vdp import FramebufferFormat

_W = 256
_LINES = 212
_SAT_BASE = 0x3A00          # R#5 = 0x77, R#11 = 0
_COL_BASE = _SAT_BASE - 0x200
_M1 = 0x50                  # BL, M1
_M2 = 0x48                  # BL, M2
_HMMV = 0xC


def _vdp(r0: int, r1: int) -> V9938:
    """A VDP with R#0/R#1 given, 212 lines and non-zero bytes in VRAM."""
    vdp = V9938()
    vdp.regs[0] = r0
    vdp.regs[1] = r1
    vdp.regs[9] = 0x80          # LN: 212 lines, no padding rows
    for i in range(0x8000):
        vdp.vram[i] = 0xAA
    return vdp


@pytest.mark.parametrize("r1", [_M1, _M2])
def test_screen5_with_m1_or_m2_shows_palette_colour_15(r1: int) -> None:
    vdp = _vdp(0x06, r1)
    buf = render_frame(vdp)
    assert vdp.display_width == 256
    assert len(buf) == _W * _LINES
    assert set(buf) == {15}


def test_screen4_with_m2_shows_palette_colour_15() -> None:
    vdp = _vdp(0x04, _M2)
    assert set(render_frame(vdp)) == {15}


@pytest.mark.parametrize("r0", [0x08, 0x0A])
@pytest.mark.parametrize("r1", [_M1, _M2])
def test_screen6_and_7_with_m1_or_m2_are_256_dots_wide(r0: int, r1: int) -> None:
    vdp = _vdp(r0, r1)
    buf = render_frame(vdp)
    assert vdp.display_width == 256
    assert len(buf) == _W * _LINES
    assert set(buf) == {15}


@pytest.mark.parametrize("r1", [_M1, _M2])
def test_screen8_with_m1_or_m2_uses_palette_indices(r1: int) -> None:
    vdp = _vdp(0x0E, r1)
    vdp.regs[9] = 0x00          # 192 lines: border rows pad the frame
    vdp.regs[7] = 0x92
    buf = render_frame(vdp)
    assert vdp.framebuffer_format is FramebufferFormat.PALETTE_INDEX4
    assert buf[0] == 2 and buf[-1] == 2
    top = (_LINES - 192) // 2
    assert set(buf[top * _W:(top + 192) * _W]) == {15}


def test_the_screen6_border_is_one_colour_in_the_mix() -> None:
    vdp = _vdp(0x08, _M1)
    vdp.regs[9] = 0x00
    vdp.regs[7] = 0x0A          # what BASIC writes for SCREEN 6 COLOR ,2,2
    buf = render_frame(vdp)
    assert buf[0] == 10 and buf[1] == 10 and buf[-1] == 10


def _place_nine_sprites(vdp: V9938) -> None:
    """Nine opaque 8x8 sprites on display line 140; 0 and 1 overlap."""
    vdp.regs[5] = 0x77
    vdp.regs[6] = 0x08          # pattern table 0x4000
    vdp.regs[11] = 0x00
    vdp.vram[0x4000:0x4008] = bytes([0xFF] * 8)
    for idx in range(9):
        sat = _SAT_BASE + idx * 4
        x = 20 + idx * 10 if idx > 1 else 20 + idx * 4
        vdp.vram[sat:sat + 4] = bytes([139, x, 0, 0])
        vdp.vram[_COL_BASE + idx * 16:_COL_BASE + idx * 16 + 16] = bytes([1] * 16)
    vdp.vram[_SAT_BASE + 36] = 0xD8


@pytest.mark.parametrize(("r1", "drawn"), [(_M2, False), (0x40, True)])
def test_the_mixes_have_no_sprite_plane(r1: int, drawn: bool) -> None:
    vdp = _vdp(0x06, r1)
    _place_nine_sprites(vdp)
    buf = render_frame(vdp)
    vdp.check_sprite_lines(212)
    assert (1 in set(buf)) is drawn
    assert bool(vdp.status & 0x40) is drawn      # 5S
    assert bool(vdp.status & 0x20) is drawn      # C
    if not drawn:
        assert vdp.collision_x == 0 and vdp.collision_y == 0


@pytest.mark.parametrize(("r9", "lines"), [(0x00, 192), (0x80, 212)])
def test_the_base_mode_sets_the_number_of_lines(r9: int, lines: int) -> None:
    vdp = _vdp(0x06, _M1)
    vdp.regs[9] = r9
    assert vdp.display_height == lines


@pytest.mark.parametrize(("r0", "r1"), [
    (0x04, 0x40), (0x06, 0x40), (0x08, 0x40), (0x0A, 0x40), (0x0E, 0x40),
    (0x04, _M1),
])
def test_defined_modes_keep_their_drawing(r0: int, r1: int) -> None:
    vdp = _vdp(r0, r1)
    assert set(render_frame(vdp)) != {15}


# --- display_width -------------------------------------------------------

@pytest.mark.parametrize("r0", [0x08, 0x0A])
@pytest.mark.parametrize("r1", [_M1, _M2])
def test_display_width_is_256_in_g5_or_g6_with_m1_or_m2(r0: int, r1: int) -> None:
    assert _vdp(r0, r1).display_width == 256


def test_display_width_is_256_in_text2_with_m2() -> None:
    assert _vdp(0x04, 0x58).display_width == 256


# --- Commands ------------------------------------------------------------

def _hmmv(vdp: V9938) -> None:
    """HMMV DX 16, DY 2, NX 4, NY 2, CLR 0xAB through R#32-R#46."""
    vdp.write_port(0x99, 32)
    vdp.write_port(0x99, 0x80 | 17)  # R#17 at R#32, auto-increment
    for value in (0, 0, 0, 0, 16, 0, 2, 0, 4, 0, 2, 0, 0xAB, 0, _HMMV << 4):
        vdp.write_port(0x9B, value)


def _written(vdp: V9938) -> list[tuple[int, int]]:
    return [(addr, value) for addr, value in enumerate(vdp.vram) if value]


@pytest.mark.parametrize(("r0", "r1"), [
    (0x06, _M1), (0x06, _M2), (0x0A, _M2), (0x0E, _M1),
])
def test_hmmv_with_m1_or_m2_writes_one_byte_per_line(r0: int, r1: int) -> None:
    vdp = V9938()
    vdp.regs[0] = r0
    vdp.regs[1] = r1
    _hmmv(vdp)
    assert _written(vdp) == [(0x001FF, 0xAB)]


def test_without_m1_and_m2_the_bitmap_rule_stays() -> None:
    vdp = V9938()
    vdp.regs[0] = 0x06
    vdp.regs[1] = 0x40
    _hmmv(vdp)
    assert _written(vdp) == [
        (0x00108, 0xAB), (0x00109, 0xAB), (0x00188, 0xAB), (0x00189, 0xAB)]
