"""TMS9918A graphic 2 sprite copies (openspec vdp-tms9918a, "Graphic 2
sprites 8-31 match Y on a line masked by R#4").

Real SONY HB-10 results, extras/HB-10/SPRCLON2.BAS to SPRCLON5.BAS
(2026-12-11): sprites 8-31 test Y on line L - 1 with bits 7-6 ANDed with
(R#4 bits 1-0 OR the sprite's Y bits 7-6), and with R#4 bits 1-0 alone.
"""

from msx.vdp.renderer import render_frame
from msx.vdp.vdp import VDP
from tests.render_geometry import active_region

_SAT = 0x1B00  # R#5 = 0x36
_SPT = 0x3800  # R#6 = 0x07
_WHITE = 15
_OFF_Y = 0xC0  # below the screen, no terminator


def _vdp(r4: int, graphic2: bool = True) -> VDP:
    """Graphic 2 (or graphic 1), 16x16 magnified sprites, all 32 sprites
    off screen, sprite pattern 0 solid. The background is the backdrop."""
    vdp = VDP()
    vdp.regs[0] = 0x02 if graphic2 else 0x00
    vdp.regs[1] = 0x43  # BL, SI, MAG
    vdp.regs[4] = r4
    vdp.regs[5] = 0x36
    vdp.regs[6] = 0x07
    vdp.regs[7] = 0x01
    for i in range(32):
        _sprite(vdp, i, _OFF_Y, 0, 0)
    for k in range(32):
        vdp.vram[_SPT + k] = 0xFF
    return vdp


def _sprite(vdp: VDP, i: int, y: int, x: int, colour: int) -> None:
    vdp.vram[_SAT + i * 4] = y
    vdp.vram[_SAT + i * 4 + 1] = x
    vdp.vram[_SAT + i * 4 + 2] = 0
    vdp.vram[_SAT + i * 4 + 3] = colour


def _lines(vdp: VDP, x: int = 0) -> list[int]:
    """Display lines whose pixel at column x is the sprite colour."""
    buf = active_region(render_frame(vdp), vdp.display_height)
    return [line for line in range(192) if buf[line * 256 + x] == _WHITE]


def _span(*ranges: tuple[int, int]) -> list[int]:
    out: list[int] = []
    for first, last in ranges:
        out.extend(range(first, last + 1))
    return out


def test_top_third_sprite_copied_into_both_lower_thirds() -> None:
    vdp = _vdp(0x00)
    _sprite(vdp, 31, 0, 0, _WHITE)
    assert _lines(vdp) == _span((1, 32), (65, 96), (129, 160))


def test_r4_bit0_set_keeps_middle_third() -> None:
    vdp = _vdp(0x01)
    _sprite(vdp, 31, 0, 0, _WHITE)
    assert _lines(vdp) == _span((1, 32), (129, 160))


def test_r4_bit1_set_keeps_bottom_third() -> None:
    vdp = _vdp(0x02)
    _sprite(vdp, 31, 0, 0, _WHITE)
    assert _lines(vdp) == _span((1, 32), (65, 96))


def test_r4_bits_set_give_no_copies() -> None:
    vdp = _vdp(0x03)
    _sprite(vdp, 31, 0, 0, _WHITE)
    assert _lines(vdp) == _span((1, 32))


def test_sprites_0_to_7_not_copied() -> None:
    vdp = _vdp(0x00)
    _sprite(vdp, 7, 0, 0, _WHITE)
    assert _lines(vdp) == _span((1, 32))


def test_middle_third_sprite_not_copied() -> None:
    vdp = _vdp(0x00)
    _sprite(vdp, 31, 0x4F, 0, _WHITE)
    assert _lines(vdp) == _span((80, 111))


def test_sprite_crossing_line_64_is_cut() -> None:
    vdp = _vdp(0x00)
    _sprite(vdp, 31, 0x28, 0, _WHITE)
    lines = [line for line in _lines(vdp) if line > 0]
    assert lines == _span((41, 64), (105, 128), (169, 191))


def test_line_0_shows_row_23_of_top_third_sprite() -> None:
    vdp = _vdp(0x00)
    _sprite(vdp, 31, 0x28, 0, _WHITE)
    # Magnified rows 22-23 come from pattern row 11 (left half, bytes 0-15):
    # make it 0x0F so only dots 8-15 are lit on those rows.
    vdp.vram[_SPT + 11] = 0x0F
    buf = active_region(render_frame(vdp), vdp.display_height)
    assert buf[0] != _WHITE
    assert buf[8] == _WHITE
    assert buf[64 * 256 + 8] == _WHITE  # row 23 on its own line too


def test_sprite_above_top_edge_is_copied() -> None:
    vdp = _vdp(0x00)
    _sprite(vdp, 31, 0xFF, 0, _WHITE)
    assert _lines(vdp) == _span((0, 31), (65, 95), (129, 159))


def test_copy_sets_coincidence_flag() -> None:
    vdp = _vdp(0x00)
    _sprite(vdp, 31, 0, 0, _WHITE)
    _sprite(vdp, 0, 0x50, 16, _WHITE)
    render_frame(vdp)
    assert vdp.status & 0x20


def test_no_coincidence_without_the_copy() -> None:
    vdp = _vdp(0x03)
    _sprite(vdp, 31, 0, 0, _WHITE)
    _sprite(vdp, 0, 0x50, 16, _WHITE)
    render_frame(vdp)
    assert not vdp.status & 0x20


def test_graphic1_unchanged() -> None:
    vdp = _vdp(0x00, graphic2=False)
    _sprite(vdp, 31, 0, 0, _WHITE)
    assert _lines(vdp) == _span((1, 32))
