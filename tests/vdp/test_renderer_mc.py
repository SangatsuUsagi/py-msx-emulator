from msx.vdp.renderer import render_frame
from msx.vdp.vdp import VDP
from tests.render_geometry import active_region
from tests.vdp.conftest import RendererFlavor


def _active(vdp: object, flavor: RendererFlavor) -> bytearray:
    """render_frame() output with the constant output-height border padding
    stripped, so pixel-position assertions use native scanline coordinates."""
    return active_region(flavor.render_frame(vdp), vdp.display_height)


# Layout:
#   name table  at 0x3800  (R2=0x0E)
#   pattern gen at 0x0000  (R4=0x00)
_NAME = 0x3800
_PAT  = 0x0000


def make_mc_vdp(flavor: RendererFlavor) -> object:
    vdp = flavor.make_vdp()
    vdp.regs[1] = 0x48   # M2=1 (bit 3), BL=1 (bit 6) → Multicolor mode
    vdp.regs[2] = 0x0E   # name table at 0x3800
    vdp.regs[4] = 0x00   # pattern gen at 0x0000
    vdp.regs[7] = 0x01   # backdrop = colour 1
    return vdp


def test_mc_frame_dimensions(flavor: RendererFlavor) -> None:
    buf = flavor.render_frame(make_mc_vdp(flavor))
    assert len(buf) == 256 * 212


def test_mc_block_left_right_colour(flavor: RendererFlavor) -> None:
    vdp = make_mc_vdp(flavor)
    vdp.vram[_NAME + 0] = 0x00   # tile 0 at (0, 0)
    # Pattern row 0: high nibble=15 (left 4px), low nibble=7 (right 4px)
    vdp.vram[_PAT + 0] = 0xF7

    buf = _active(vdp, flavor)

    for px in range(4):
        assert buf[px] == 15, f"left px {px} expected 15 got {buf[px]}"
    for px in range(4, 8):
        assert buf[px] == 7, f"right px {px} expected 7 got {buf[px]}"


def test_mc_top_bottom_half_bytes(flavor: RendererFlavor) -> None:
    # MULTICOLOR: within an 8x8 cell the top 4 scanlines use pattern byte
    # (row&3)*2 and the bottom 4 use +1; each nibble is a solid 4x4 block, so
    # the colour is constant across all 4 scanlines of its half (NOT per-line).
    vdp = make_mc_vdp(flavor)
    vdp.vram[_NAME + 0] = 0x00
    vdp.vram[_PAT + 0] = 0xF7   # top half: left=15, right=7
    vdp.vram[_PAT + 1] = 0x3A   # bottom half: left=3, right=10

    buf = _active(vdp, flavor)

    for scan in range(4):       # top half → PAT+0
        assert buf[scan * 256 + 0] == 15
        assert buf[scan * 256 + 4] == 7
    for scan in range(4, 8):    # bottom half → PAT+1
        assert buf[scan * 256 + 0] == 3
        assert buf[scan * 256 + 4] == 10


def test_mc_char_row_selects_byte_pair(flavor: RendererFlavor) -> None:
    # The pattern byte pair is (row & 3)*2, so character row 1 (scanlines 8-15)
    # uses PAT+2 / PAT+3, not PAT+0 / PAT+1.
    vdp = make_mc_vdp(flavor)
    vdp.vram[_NAME + 1 * 32 + 0] = 0x00   # tile 0 at (col 0, char row 1)
    vdp.vram[_PAT + 2] = 0x5C             # row 1 top half: left=5, right=12

    buf = _active(vdp, flavor)

    assert buf[8 * 256 + 0] == 5    # scanline 8 (char row 1, top half), left
    assert buf[8 * 256 + 4] == 12   # right


def test_mc_transparent_colour_uses_backdrop(flavor: RendererFlavor) -> None:
    vdp = make_mc_vdp(flavor)
    vdp.regs[7] = 0x04              # backdrop = colour 4
    vdp.vram[_NAME + 0] = 0x00
    vdp.vram[_PAT + 0] = 0x00      # both nibbles = 0 (transparent)

    buf = _active(vdp, flavor)

    assert buf[0] == 4   # transparent → backdrop
    assert buf[4] == 4


def test_mc_full_grid_dimensions(flavor: RendererFlavor) -> None:
    buf = flavor.render_frame(make_mc_vdp(flavor))
    assert len(buf) == 256 * 212


# ---------------------------------------------------------------------------
# vdp-tms9918a "M2 and M3 together select multicolour with a pattern set per
# third" (TMS9918A only; a real SONY HB-10 shows it, MIXED3.BAS 2026-12-06).
# ---------------------------------------------------------------------------

def _make_mc_q_vdp(r4: int) -> VDP:
    vdp = VDP()
    vdp.regs[0] = 0x02   # M3
    vdp.regs[1] = 0x48   # BL, M2
    vdp.regs[2] = 0x06   # name table at 0x1800 (all names 0)
    vdp.regs[3] = 0xFF   # graphic 2 colour table at 0x2000 (unused here)
    vdp.regs[4] = r4
    vdp.regs[5] = 0x36   # sprite attributes at 0x1B00
    vdp.regs[6] = 0x07   # sprite patterns at 0x3800
    vdp.regs[7] = 0x0E   # backdrop 14
    vdp.vram[0x1B00] = 0xD0  # no sprites
    for i in range(8):
        vdp.vram[0x0000 + i] = 0xFF
        vdp.vram[0x0800 + i] = 0x11
        vdp.vram[0x1000 + i] = 0xF1
    for third in range(3):
        for i in range(8):
            vdp.vram[0x2000 + third * 0x800 + i] = 0x44  # graphic 2 would show colour 4
    return vdp


def _row(buf: bytearray, y: int) -> list[int]:
    return list(buf[y * 256:(y + 1) * 256])


def test_mc_q_each_third_reads_its_own_pattern_block() -> None:
    buf = active_region(render_frame(_make_mc_q_vdp(0x03)), 192)
    for y in (0, 63):
        assert _row(buf, y) == [15] * 256
    for y in (64, 127):
        assert _row(buf, y) == [1] * 256
    for y in (128, 191):
        assert _row(buf, y) == ([15] * 4 + [1] * 4) * 32


def test_mc_q_r4_low_bits_clear_merge_the_thirds() -> None:
    buf = active_region(render_frame(_make_mc_q_vdp(0x00)), 192)
    for y in (0, 64, 128, 191):
        assert _row(buf, y) == [15] * 256


def test_mc_q_draws_sprites() -> None:
    vdp = _make_mc_q_vdp(0x03)
    vdp.vram[0x1B00:0x1B05] = bytes([69, 100, 0, 0x08, 0xD0])  # sprite 0 at y 70, x 100, colour 8
    for i in range(8):
        vdp.vram[0x3800 + i] = 0xFF
    buf = active_region(render_frame(vdp), 192)
    assert buf[70 * 256 + 100] == 8
    assert buf[70 * 256 + 99] == 1


def test_mc_q_m1_keeps_priority() -> None:
    vdp = _make_mc_q_vdp(0x00)   # text 1 pattern table at 0x0000
    vdp.regs[1] = 0x58   # BL, M1, M2 (+ M3 in R#0): text 1
    vdp.regs[7] = 0xF4   # text colour 15, backdrop 4
    buf = active_region(render_frame(vdp), 192)
    assert buf[0:8] == bytes([4] * 8)        # left border of text 1
    assert buf[8:14] == bytes([15] * 6)      # name 0 = pattern 0 (0xFF): text colour

