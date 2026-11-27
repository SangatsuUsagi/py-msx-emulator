import random

import pytest

from tests.render_geometry import active_region
from tests.vdp.conftest import RendererFlavor


def _active(vdp: object, flavor: RendererFlavor) -> bytearray:
    """render_frame() output with the constant output-height border padding
    stripped, so pixel-position assertions use native scanline coordinates."""
    return active_region(flavor.render_frame(vdp), vdp.display_height)


# Layout:
#   name table   at 0x1800  (R2=0x06)
#   pattern gen  at 0x0000  (R4=0x03: base=0x0000, R4[1:0]=0b11 → no band aliasing)
#   colour table at 0x2000  (R3=0xFF: base=0x2000, R3[6:0]=0x7F → no band aliasing)
_NAME  = 0x1800
_PAT   = 0x0000
_COLOR = 0x2000


def make_g2_vdp(flavor: RendererFlavor) -> object:
    vdp = flavor.make_vdp()
    vdp.regs[0] = 0x02   # M3=1 → Graphic 2
    vdp.regs[1] = 0x40   # BL=1 (display on)
    vdp.regs[2] = 0x06   # name table at 0x1800
    vdp.regs[4] = 0x03   # pattern gen at 0x0000; R4[1:0]=0b11 → independent bands
    vdp.regs[3] = 0xFF   # colour table at 0x2000; R3[6:0]=0x7F → independent bands
    vdp.regs[7] = 0x01   # backdrop = colour 1
    return vdp


def test_g2_frame_dimensions(flavor: RendererFlavor) -> None:
    buf = flavor.render_frame(make_g2_vdp(flavor))
    assert len(buf) == 256 * 212


def test_g2_single_tile_colour_row(flavor: RendererFlavor) -> None:
    vdp = make_g2_vdp(flavor)
    # Put tile 0x00 at name table position (0,0)
    vdp.vram[_NAME + 0] = 0x00
    # Pattern row 0 for tile 0x00 in band 0: all bits set
    vdp.vram[_PAT + 0x00 * 8 + 0] = 0xFF
    # Colour row 0 for tile 0x00 in band 0: fg=15 (white), bg=1 (black)
    vdp.vram[_COLOR + 0x00 * 8 + 0] = 0xF1

    buf = _active(vdp, flavor)

    # All 8 pixels in top-left tile row 0 should be fg=15
    for px in range(8):
        assert buf[px] == 15, f"pixel {px} expected 15 got {buf[px]}"


def test_g2_per_row_colour(flavor: RendererFlavor) -> None:
    vdp = make_g2_vdp(flavor)
    vdp.vram[_NAME + 0] = 0x00
    # Row 0: all set, fg=15; Row 1: all clear → bg=2
    vdp.vram[_PAT + 0] = 0xFF
    vdp.vram[_COLOR + 0] = 0xF2   # fg=15, bg=2 for row 0
    vdp.vram[_PAT + 1] = 0x00
    vdp.vram[_COLOR + 1] = 0x32   # fg=3, bg=2 for row 1

    buf = _active(vdp, flavor)

    assert buf[0 * 256 + 0] == 15  # row 0, all fg
    assert buf[1 * 256 + 0] == 2   # row 1, all bg (clear bits)


def test_g2_band_boundary_row8(flavor: RendererFlavor) -> None:
    vdp = make_g2_vdp(flavor)
    # Name table row 8 → band 1
    # Put tile 0x01 at row 8, col 0
    vdp.vram[_NAME + 8 * 32 + 0] = 0x01
    # Band 1 offset = 0x800
    # Pattern for tile 0x01 in band 1, row 0:
    vdp.vram[_PAT + 0x800 + 0x01 * 8 + 0] = 0xFF
    # Colour for tile 0x01 in band 1, row 0: fg=7
    vdp.vram[_COLOR + 0x800 + 0x01 * 8 + 0] = 0x71

    buf = _active(vdp, flavor)

    # Display row 64 = tile row 8, pixel row 0 within tile
    assert buf[64 * 256 + 0] == 7


def test_g2_band_two_row16(flavor: RendererFlavor) -> None:
    vdp = make_g2_vdp(flavor)
    vdp.vram[_NAME + 16 * 32 + 0] = 0x02
    # Band 2 offset = 0x1000
    vdp.vram[_PAT + 0x1000 + 0x02 * 8 + 0] = 0xFF
    vdp.vram[_COLOR + 0x1000 + 0x02 * 8 + 0] = 0xA1  # fg=10

    buf = _active(vdp, flavor)

    assert buf[128 * 256 + 0] == 10


def test_g2_full_pixel_count(flavor: RendererFlavor) -> None:
    buf = flavor.render_frame(make_g2_vdp(flavor))
    assert len(buf) == 256 * 212


def test_g2_pattern_band_aliasing_r4_zero(flavor: RendererFlavor) -> None:
    # R4[1:0]=0 collapses all 3 band pattern tables onto band0 (0x0000-0x07FF).
    # Writing patterns only to band0 must render correctly for band1 and band2 rows.
    # This is the exact scenario a real ROM's menu screen hit (its text
    # rendered blank): band1/2 mirroring onto band0, missing from the
    # V9938 renderer despite this TMS9918A test already covering it.
    vdp = make_g2_vdp(flavor)
    vdp.regs[4] = 0x00   # R4[1:0]=0b00 → all bands alias to band0 patterns
    vdp.regs[3] = 0x9F   # R3[6:0]=0x1F → col_mask=0x7FF, bands alias to col band0
    # Write pattern for tile 0x01 in band0 only (row 0: all bits set)
    vdp.vram[_PAT + 0x01 * 8 + 0] = 0xFF
    # Write color for tile 0x01 in col band0 (fg=5, bg=1)
    vdp.vram[_COLOR + 0x01 * 8 + 0] = 0x51
    # Place tile 0x01 in band1 row (row 8) and band2 row (row 16)
    vdp.vram[_NAME + 8 * 32 + 0] = 0x01
    vdp.vram[_NAME + 16 * 32 + 0] = 0x01

    buf = _active(vdp, flavor)

    # Band1 row (y=64) and band2 row (y=128) must use band0 pattern and colour
    assert buf[64 * 256 + 0] == 5, f"band1 row got {buf[64*256+0]}, expected 5"
    assert buf[128 * 256 + 0] == 5, f"band2 row got {buf[128*256+0]}, expected 5"


@pytest.mark.parametrize("r3", [0xFF, 0x9F, 0xE0, 0x80, 0x7F, 0x00, 0xAA, 0x95])
@pytest.mark.parametrize("r4", range(8))
def test_g2_band_masks_match_the_per_pixel_formula(
    flavor: RendererFlavor, r3: int, r4: int
) -> None:
    # Every pixel against the table addressing written out pixel by pixel:
    # band * 0x800 + tile * 8 + line, masked by R3[6:0] (colour) and R4[1:0]
    # (pattern), on random VRAM. The renderer computes the addresses once per
    # tile; this checks that shortcut for each mask.
    rng = random.Random(r3 * 8 + r4)
    vdp = make_g2_vdp(flavor)
    vdp.regs[3] = r3
    vdp.regs[4] = r4
    vdp.regs[7] = 0x0C   # backdrop = colour 12
    for i in range(0x4000):
        vdp.vram[i] = rng.randrange(256)
    vdp.regs[5] = 0x36   # sprite attribute table at 0x1B00
    vdp.vram[0x1B00] = 0xD0  # no sprites
    pat_base = (r4 & 0x04) << 11
    col_base = (r3 & 0x80) << 6
    pat_mask = ((r4 & 0x03) << 11) | 0x7FF
    col_mask = ((r3 & 0x7F) << 6) | 0x3F
    buf = _active(vdp, flavor)
    for y in range(192):
        row, line = y // 8, y % 8
        for col in range(32):
            tile = vdp.vram[_NAME + row * 32 + col]
            offset = (row // 8) * 0x800 + tile * 8 + line
            pat = vdp.vram[pat_base | (offset & pat_mask)]
            cb = vdp.vram[col_base | (offset & col_mask)]
            fg = (cb >> 4) or 0x0C
            bg = (cb & 0x0F) or 0x0C
            for px in range(8):
                want = fg if (pat >> (7 - px)) & 1 else bg
                got = buf[y * 256 + col * 8 + px]
                assert got == want, (y, col * 8 + px)


@pytest.mark.parametrize("vscroll", [0, 5, 0x47, 0xC3])
@pytest.mark.parametrize("tp", [False, True])
def test_v9938_g2_scroll_and_bands_match_the_per_pixel_formula(
    vscroll: int, tp: bool
) -> None:
    # V9938 GRAPHIC 2 drawn in three bands, as a frame split by mid-frame
    # register writes is, with an R#23 vertical scroll and the TP bit. Each
    # band must match the table addressing written out pixel by pixel. The
    # renderer computes the addresses once per tile row, so a scroll that
    # starts a band in the middle of a tile row checks that the row is
    # recomputed. Bases above 16 KB use R#4 bits 5:2 and R#10.
    from msx.vdp.v9938 import V9938
    from msx.vdp.v9938_renderer import _render_g2

    rng = random.Random(vscroll * 2 + tp)
    vdp = V9938()
    for i in range(0x20000):
        vdp.vram[i] = rng.randrange(256)
    regs = [0] * 48
    regs[2] = 0x26       # name table at 0x9800
    regs[3] = 0xBF       # colour table: R#3 bit 7, mask bits 6:0 = 0x3F
    regs[4] = 0x0E       # pattern base 0x0E & 0x3C = 0x0C -> 0x6000; mask 0b10
    regs[10] = 0x05      # colour base A16-A14 = 0b101
    regs[7] = 0x0C       # backdrop = colour 12
    regs[8] = 0x20 if tp else 0x00
    regs[23] = vscroll
    name_base = 0x26 << 10
    pat_base = (0x0E & 0x3C) << 11
    col_base = (0x05 << 14) | (0x80 << 6)
    pat_mask = (0x02 << 11) | 0x7FF
    col_mask = (0x3F << 6) | 0x3F
    colour0 = 0 if tp else 0x0C
    buf = bytearray(256 * 192)
    for y_start, y_end in ((0, 61), (61, 130), (130, 192)):
        _render_g2(vdp, regs, buf, y_start, y_end)
    for y in range(192):
        vline = (y + vscroll) & 0xFF
        row, line = vline // 8, vline % 8
        for col in range(32):
            tile = vdp.vram[name_base + row * 32 + col]
            offset = (row // 8) * 0x800 + tile * 8 + line
            pat = vdp.vram[pat_base | (offset & pat_mask)]
            cb = vdp.vram[col_base | (offset & col_mask)]
            fg = (cb >> 4) or colour0
            bg = (cb & 0x0F) or colour0
            for px in range(8):
                want = fg if (pat >> (7 - px)) & 1 else bg
                got = buf[y * 256 + col * 8 + px]
                assert got == want, (y, col * 8 + px)
