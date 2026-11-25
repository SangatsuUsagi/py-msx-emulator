from msx.vdp.renderer import render_frame
from msx.vdp.v9938 import V9938
from msx.vdp.vdp import VDP
from tests.render_geometry import active_region
from tests.vdp.conftest import _FLAVORS, RendererFlavor


def _active(vdp: object, flavor: RendererFlavor) -> bytearray:
    """render_frame() output with the constant output-height border padding
    stripped, so pixel-position assertions use native scanline coordinates."""
    return active_region(flavor.render_frame(vdp), vdp.display_height)


# Sprite attribute table at 0x1000  (R5=0x20, (0x20&0x7F)<<7=0x1000)
# Sprite pattern table at 0x0000  (R6=0x00, (0x00&0x07)<<11=0x0000)
_SAT = 0x1000
_SPT = 0x0000


def make_sprite_vdp(flavor: RendererFlavor) -> object:
    """G1 mode VDP with sprites configured."""
    vdp = flavor.make_vdp()
    vdp.regs[1] = 0x40   # BL=1, G1, SI=0, MAG=0
    vdp.regs[2] = 0x0E   # name table at 0x3800
    vdp.regs[4] = 0x07   # pattern gen at 0x3800 (won't conflict)
    vdp.regs[3] = 0x20   # colour table at 0x0800
    vdp.regs[5] = 0x20   # SAT at 0x1000
    vdp.regs[6] = 0x00   # SPT at 0x0000
    vdp.regs[7] = 0x01   # backdrop = colour 1
    return vdp


def _sat_entry(vdp: object, idx: int, y: int, x: int, pat: int, attr: int) -> None:
    vdp.vram[_SAT + idx * 4 + 0] = y & 0xFF
    vdp.vram[_SAT + idx * 4 + 1] = x & 0xFF
    vdp.vram[_SAT + idx * 4 + 2] = pat & 0xFF
    vdp.vram[_SAT + idx * 4 + 3] = attr & 0xFF


# ---------------------------------------------------------------------------
# Terminator
# ---------------------------------------------------------------------------

def test_terminator_stops_sprite_processing(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    # Sprite 0: Y=0xD0 (terminator)
    _sat_entry(vdp, 0, 0xD0, 0, 0, 0x0F)
    # Sprite 1 (after terminator): would paint pixel (0,1)
    _sat_entry(vdp, 1, 0x00, 0, 0, 0x0F)   # y_top=1, colour=15
    vdp.vram[_SPT + 0] = 0xFF               # pattern all set

    buf = _active(vdp, flavor)

    assert buf[1 * 256 + 0] != 15, "sprite after terminator must not be rendered"


# ---------------------------------------------------------------------------
# 8×8 sprite pixel rendering
# ---------------------------------------------------------------------------

def test_8x8_sprite_renders_pixels(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    # Sprite 0: Y=0 (y_top=1), X=0, pattern 0, colour=15
    _sat_entry(vdp, 0, 0, 0, 0, 0x0F)
    # Pattern 0, row 0: only bit 7 set → pixel at x=0
    vdp.vram[_SPT + 0] = 0x80
    # Terminator for remaining sprites
    _sat_entry(vdp, 1, 0xD0, 0, 0, 0)

    buf = _active(vdp, flavor)

    assert buf[1 * 256 + 0] == 15   # y=1 (y_top), x=0 → pixel set
    assert buf[1 * 256 + 1] == 1    # bit 6 clear → backdrop


def test_8x8_colour_zero_transparent(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    _sat_entry(vdp, 0, 0, 0, 0, 0x00)   # colour=0 (transparent)
    vdp.vram[_SPT + 0] = 0xFF
    _sat_entry(vdp, 1, 0xD0, 0, 0, 0)

    buf = _active(vdp, flavor)

    assert buf[1 * 256 + 0] == 1   # transparent → backdrop, not painted


# ---------------------------------------------------------------------------
# Y off-by-one
# ---------------------------------------------------------------------------

def test_y_off_by_one(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    # Y=5 → sprite appears at screen line 6
    _sat_entry(vdp, 0, 5, 0, 0, 0x0F)
    vdp.vram[_SPT + 0] = 0x80
    _sat_entry(vdp, 1, 0xD0, 0, 0, 0)

    buf = _active(vdp, flavor)

    assert buf[6 * 256 + 0] == 15   # appears at line 6
    assert buf[5 * 256 + 0] != 15   # not at line 5


# ---------------------------------------------------------------------------
# 16×16 sprite pattern layout
# ---------------------------------------------------------------------------

def test_16x16_top_row_uses_pattern_pair(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    vdp.regs[1] = 0x42   # SI=1 (bit 1), BL=1 → 16×16 sprites
    # Sprite 0: Y=0 (y_top=1), X=0, pattern 0, colour=15
    _sat_entry(vdp, 0, 0, 0, 0, 0x0F)
    # TMS9918A 16×16 layout: base+0=upper-left, base+1=lower-left,
    #                          base+2=upper-right, base+3=lower-right
    vdp.vram[_SPT + 0 * 8 + 0] = 0x80   # upper-left: pixel 0 set
    vdp.vram[_SPT + 2 * 8 + 0] = 0x01   # upper-right: pixel 7 (=15 in 16px) set
    _sat_entry(vdp, 1, 0xD0, 0, 0, 0)

    buf = _active(vdp, flavor)

    assert buf[1 * 256 + 0] == 15    # upper-left pixel 0
    assert buf[1 * 256 + 15] == 15   # upper-right pixel 15
    assert buf[1 * 256 + 8] == 1     # upper-right pixel 8 (bit 7 of upper-right = 0)


def test_16x16_bottom_row_uses_second_pattern_pair(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    vdp.regs[1] = 0x42   # SI=1
    # Y=0 → top=1; rows 0–7 = top half, rows 8–15 = bottom half
    _sat_entry(vdp, 0, 0, 0, 0, 0x0F)
    # TMS9918A layout: base+1=lower-left, row 0 of bottom half (src_row-8=0):
    vdp.vram[_SPT + 1 * 8 + 0] = 0x80   # lower-left: pixel 0 set
    _sat_entry(vdp, 1, 0xD0, 0, 0, 0)

    buf = _active(vdp, flavor)

    assert buf[9 * 256 + 0] == 15   # line 9 = y_top+8 = bottom half row 0


# ---------------------------------------------------------------------------
# Sprite priority
# ---------------------------------------------------------------------------

def test_lower_index_sprite_wins(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    # Sprite 0: colour=5; Sprite 1: colour=10; both paint pixel (0,1)
    _sat_entry(vdp, 0, 0, 0, 0, 0x05)
    _sat_entry(vdp, 1, 0, 0, 1, 0x0A)
    vdp.vram[_SPT + 0 * 8 + 0] = 0x80   # pattern 0, pixel 0 set
    vdp.vram[_SPT + 1 * 8 + 0] = 0x80   # pattern 1, pixel 0 set
    _sat_entry(vdp, 2, 0xD0, 0, 0, 0)

    buf = _active(vdp, flavor)

    assert buf[1 * 256 + 0] == 5   # sprite 0 (lower index) wins


# ---------------------------------------------------------------------------
# 5th-sprite detection
# ---------------------------------------------------------------------------

def test_fifth_sprite_sets_status_flag(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    # Put 5 sprites on line 1 (Y=0 → y_top=1)
    for i in range(5):
        _sat_entry(vdp, i, 0, i * 8, i, 0x0F)
        vdp.vram[_SPT + i * 8 + 0] = 0xFF
    _sat_entry(vdp, 5, 0xD0, 0, 0, 0)

    flavor.render_frame(vdp)

    assert vdp.status & 0x40, "5th-sprite flag (bit 6) must be set"
    assert (vdp.status & 0x1F) == 4, "bits 4:0 should hold the 5th sprite index (4)"


def test_topmost_overflowing_line_gives_fifth_sprite_index(flavor: RendererFlavor) -> None:
    # Sprites 0-4 on line 100, sprites 5-9 on line 10: the index is the 5th
    # sprite on the topmost overflowing line (9), not the first in SAT order (4).
    vdp = make_sprite_vdp(flavor)
    for i in range(5):
        _sat_entry(vdp, i, 99, i * 8, 0, 0x0F)
        _sat_entry(vdp, 5 + i, 9, i * 8, 0, 0x0F)
    _sat_entry(vdp, 10, 0xD0, 0, 0, 0)

    flavor.render_frame(vdp)

    assert vdp.status & 0x40
    assert (vdp.status & 0x1F) == 9


def test_four_sprites_no_fifth_flag(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    for i in range(4):
        _sat_entry(vdp, i, 0, i * 8, i, 0x0F)
        vdp.vram[_SPT + i * 8 + 0] = 0xFF
    _sat_entry(vdp, 4, 0xD0, 0, 0, 0)

    flavor.render_frame(vdp)

    assert not (vdp.status & 0x40), "5th-sprite flag must not be set with only 4 sprites"


def _set_pending_f(vdp: object) -> None:
    """F set by an earlier frame's vblank and not read. The V9938 renders
    after its own vblank start, so it gates 5S on F as saved there."""
    vdp.status |= 0x80
    if isinstance(vdp, V9938):
        vdp.begin_scanline(vdp.vblank_start_line)


def test_unread_5s_freezes_the_overflow_number(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    for i in range(5):  # sprites 0-4 on line 1: the 5th is sprite 4
        _sat_entry(vdp, i, 0, i * 8, 0, 0x0F)
    _sat_entry(vdp, 5, 0xD0, 0, 0, 0)
    flavor.render_frame(vdp)
    assert vdp.status & 0x40
    assert (vdp.status & 0x1F) == 4

    # Next frame, no S#0 read: sprites 0-1 on line 100, 2-6 on line 50, so
    # the 5th sprite is now 6.
    for i in range(2):
        _sat_entry(vdp, i, 99, i * 8, 0, 0x0F)
    for i in range(2, 7):
        _sat_entry(vdp, i, 49, i * 8, 0, 0x0F)
    _sat_entry(vdp, 7, 0xD0, 0, 0, 0)
    flavor.render_frame(vdp)

    assert vdp.status & 0x40
    assert (vdp.status & 0x1F) == 4


def test_pending_f_blocks_5s(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    _set_pending_f(vdp)
    for i in range(5):
        _sat_entry(vdp, i, 0, i * 8, 0, 0x0F)
    _sat_entry(vdp, 5, 0xD0, 0, 0, 0)

    flavor.render_frame(vdp)

    assert not (vdp.status & 0x40)


# The "last sprite checked" rule is the TMS9918A's (vdp-sprites "Bits 4:0 hold
# the last sprite checked while 5S is clear"); the V9938 keeps its number.
_TMS = _FLAVORS[0]
assert _TMS.name == "tms9918a"


def test_terminator_index_is_stored() -> None:
    flavor = _TMS
    vdp = make_sprite_vdp(flavor)
    for i in range(7):  # no line has more than four sprites
        _sat_entry(vdp, i, i * 20, 0, 0, 0x0F)
    _sat_entry(vdp, 7, 0xD0, 0, 0, 0)

    flavor.render_frame(vdp)

    assert not (vdp.status & 0x40)
    assert (vdp.status & 0x1F) == 7


def test_list_without_terminator_stores_31() -> None:
    flavor = _TMS
    vdp = make_sprite_vdp(flavor)
    for i in range(32):  # 8-line sprites 6 lines apart: at most 2 per line
        _sat_entry(vdp, i, i * 6, 0, 0, 0x0F)

    flavor.render_frame(vdp)

    assert not (vdp.status & 0x40)
    assert (vdp.status & 0x1F) == 31


def test_pending_f_keeps_5s_clear_and_stores_the_last_sprite_checked() -> None:
    flavor = _TMS
    vdp = make_sprite_vdp(flavor)
    _set_pending_f(vdp)
    for i in range(5):  # five sprites on line 1
        _sat_entry(vdp, i, 0, i * 8, 0, 0x0F)
    _sat_entry(vdp, 5, 99, 0, 0, 0x0F)
    _sat_entry(vdp, 6, 149, 0, 0, 0x0F)
    _sat_entry(vdp, 7, 0xD0, 0, 0, 0)

    flavor.render_frame(vdp)

    assert not (vdp.status & 0x40)
    assert (vdp.status & 0x1F) == 7


# vdp-sprites "The V9938 keeps the S#0 number while 5S is clear" (real SONY
# HB-F1XD, SPR5S2-SPR5S4, 2026-11-25).
_V9938 = _FLAVORS[1]
assert _V9938.name == "v9938"


def test_v9938_terminator_does_not_change_the_number() -> None:
    vdp = make_sprite_vdp(_V9938)
    assert vdp.status & 0x1F == 31
    for i in range(7):  # no line has more than four sprites
        _sat_entry(vdp, i, i * 20, 0, 0, 0x0F)
    _sat_entry(vdp, 7, 0xD0, 0, 0, 0)

    _V9938.render_frame(vdp)

    assert not (vdp.status & 0x40)
    assert (vdp.status & 0x1F) == 31


def test_v9938_number_of_an_earlier_overflow_stays() -> None:
    vdp = make_sprite_vdp(_V9938)
    for i in range(5):  # five sprites on line 1: sprite 4 is the 5th
        _sat_entry(vdp, i, 0, i * 8, 0, 0x0F)
    _sat_entry(vdp, 7, 0xD0, 0, 0, 0)
    _V9938.render_frame(vdp)
    assert vdp.status & 0x40
    assert (vdp.status & 0x1F) == 4

    vdp.regs[15] = 0
    vdp.read_port(0x99)  # S#0 read: clears F, 5S and C, keeps the number
    for i in range(7):  # no line has more than four sprites
        _sat_entry(vdp, i, i * 20, 0, 0, 0x0F)
    _V9938.render_frame(vdp)

    assert not (vdp.status & 0x40)
    assert (vdp.status & 0x1F) == 4


def test_v9938_pending_f_keeps_5s_clear_and_the_number() -> None:
    vdp = make_sprite_vdp(_V9938)
    _set_pending_f(vdp)
    for i in range(5):  # five sprites on line 1
        _sat_entry(vdp, i, 0, i * 8, 0, 0x0F)
    _sat_entry(vdp, 5, 99, 0, 0, 0x0F)
    _sat_entry(vdp, 6, 149, 0, 0, 0x0F)
    _sat_entry(vdp, 7, 0xD0, 0, 0, 0)

    _V9938.render_frame(vdp)

    assert not (vdp.status & 0x40)
    assert (vdp.status & 0x1F) == 31


def test_v9938_s0_starts_at_31() -> None:
    vdp = V9938()
    assert vdp.status == 0x1F
    vdp.status = 0xC4
    vdp.reset()
    assert vdp.status == 0x1F
    vdp.regs[15] = 0
    assert vdp.read_port(0x99) == 0x1F


def test_blank_display_leaves_bits_4_0_unchanged(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    vdp.regs[1] &= ~0x40  # BL clear: no sprite pass
    vdp.status = 0x05
    _sat_entry(vdp, 0, 0xD0, 0, 0, 0)

    flavor.render_frame(vdp)

    assert vdp.status == 0x05


def test_tms9918a_overflow_latch_then_vblank_sets_f() -> None:
    # The TMS9918A render latches 5S, then Machine.run_frame's begin_vblank()
    # raises F, so a frame that starts with S#0 clear ends with all three set.
    vdp = VDP()
    vdp.regs[1] = 0x40
    vdp.regs[5] = 0x20
    for k in range(5):
        _sat_entry(vdp, k, 0, k * 16, 0, 0x0F)
    _sat_entry(vdp, 5, 0xD0, 0, 0, 0)

    render_frame(vdp)
    vdp.begin_vblank()

    assert vdp.status == 0x80 | 0x40 | 4


# ---------------------------------------------------------------------------
# Coincidence flag
# ---------------------------------------------------------------------------

def test_coincidence_flag_set_when_sprites_overlap(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    # Two sprites with non-transparent colour both covering pixel (0,1)
    _sat_entry(vdp, 0, 0, 0, 0, 0x05)
    _sat_entry(vdp, 1, 0, 0, 1, 0x0A)
    vdp.vram[_SPT + 0 * 8 + 0] = 0x80
    vdp.vram[_SPT + 1 * 8 + 0] = 0x80
    _sat_entry(vdp, 2, 0xD0, 0, 0, 0)

    flavor.render_frame(vdp)

    assert vdp.status & 0x20, "coincidence flag (bit 5) must be set"


def test_coincidence_flag_set_when_colour_zero_sprite_overlaps() -> None:
    """TMS9918A-only: on real TMS9918A/TMS9129 hardware, a colour-0
    (transparent) sprite still occupies its pattern's "1" bits for
    coincidence purposes (openMSX VDP.hh canSpriteColor0Collide():
    unconditionally true for MSX1-class VDPs). Colour 0 must not be
    painted, but must still collide.

    NOT shared with V9938, which gates colour-0 collision on R#8's TP bit
    (defaulting to NOT colliding at TP=0) --
    tests/test_v9938_render_compat.py::test_sprite_colour_zero_does_not_collide_at_default_tp
    / ::test_sprite_colour_zero_collides_when_tp_set. A genuine, intentional
    TMS9918A-vs-V9938 hardware difference, not a gap in coverage."""
    vdp = VDP()
    vdp.regs[1] = 0x40
    vdp.regs[2] = 0x0E
    vdp.regs[4] = 0x07
    vdp.regs[3] = 0x20
    vdp.regs[5] = 0x20
    vdp.regs[6] = 0x00
    vdp.regs[7] = 0x01
    _sat_entry(vdp, 0, 0, 0, 0, 0x00)    # colour=0 (transparent)
    _sat_entry(vdp, 1, 0, 0, 1, 0x0A)    # colour=10, overlapping
    vdp.vram[_SPT + 0 * 8 + 0] = 0x80
    vdp.vram[_SPT + 1 * 8 + 0] = 0x80
    _sat_entry(vdp, 2, 0xD0, 0, 0, 0)

    buf = active_region(render_frame(vdp), vdp.display_height)

    assert vdp.status & 0x20, "coincidence flag must be set even with a colour-0 sprite"
    assert buf[1 * 256 + 0] == 10, "colour-0 sprite itself is still not painted"


def test_no_coincidence_when_no_overlap(flavor: RendererFlavor) -> None:
    vdp = make_sprite_vdp(flavor)
    # Two sprites at different X positions
    _sat_entry(vdp, 0, 0, 0, 0, 0x05)    # X=0
    _sat_entry(vdp, 1, 0, 16, 1, 0x0A)   # X=16 (no overlap)
    vdp.vram[_SPT + 0 * 8 + 0] = 0x80    # only pixel 0
    vdp.vram[_SPT + 1 * 8 + 0] = 0x80    # only pixel 0 of its own space
    _sat_entry(vdp, 2, 0xD0, 0, 0, 0)

    flavor.render_frame(vdp)

    assert not (vdp.status & 0x20), "coincidence flag must not be set"


def test_5s_and_c_persist_across_frames_until_s0_read(flavor: RendererFlavor) -> None:
    """5S/C are cleared only by a port-0x99 read of S#0 -- never reset at
    frame start. A frame that sets them, followed by a frame with no
    5th-sprite/collision and no intervening S#0 read, must leave them set
    (matches real TMS9918A hardware and openMSX's unified VDP model)."""
    vdp = make_sprite_vdp(flavor)
    # 5 sprites all at X=0 -> triggers both 5S (more than 4 on the line)
    # and C (all 5 fully overlap at pixel (0, 1)).
    for i in range(5):
        _sat_entry(vdp, i, 0, 0, i, 0x0F)
        vdp.vram[_SPT + i * 8 + 0] = 0x80
    _sat_entry(vdp, 5, 0xD0, 0, 0, 0)
    flavor.render_frame(vdp)
    assert vdp.status & 0x40  # 5S set this frame
    assert vdp.status & 0x20  # C set this frame

    # Next frame: single sprite, no 5th, no overlap -- and no S#0 read between.
    for i in range(6):
        _sat_entry(vdp, i, 0xD0, 0, 0, 0)
    _sat_entry(vdp, 0, 0, 0, 0, 0x0F)
    _sat_entry(vdp, 1, 0xD0, 0, 0, 0)
    flavor.render_frame(vdp)

    assert vdp.status & 0x40, "5S must persist across frames without an S#0 read"
    assert vdp.status & 0x20, "C must persist across frames without an S#0 read"


# ---------------------------------------------------------------------------
# EC (Early Clock) bit — X shift left by 32
# ---------------------------------------------------------------------------

def test_ec_bit_shifts_sprite_left_32(flavor: RendererFlavor) -> None:
    """EC bit shifts sprite 32 pixels left; X=40 with EC → appears at X=8."""
    vdp = make_sprite_vdp(flavor)
    # EC=1 (bit7 of attr), X=40 → effective x=8
    _sat_entry(vdp, 0, 0, 40, 0, 0x8F)   # attr=0x8F: EC=1, colour=15
    vdp.vram[_SPT + 0] = 0x80             # bit 7 only → pixel at x_pos+0
    _sat_entry(vdp, 1, 0xD0, 0, 0, 0)

    buf = _active(vdp, flavor)

    assert buf[1 * 256 + 8] == 15, "EC bit: sprite at X=40 should appear at X=8"
    assert buf[1 * 256 + 40] == 1, "no sprite at X=40 (un-shifted position)"


def test_ec_bit_x0_clips_off_left_edge(flavor: RendererFlavor) -> None:
    """EC bit with X=0 → effective x=-32, all pixels clipped, not wrapped to right."""
    vdp = make_sprite_vdp(flavor)
    _sat_entry(vdp, 0, 0, 0, 0, 0x8F)    # EC=1, X=0 → effective x=-32
    vdp.vram[_SPT + 0] = 0xFF             # all 8 pixels set
    _sat_entry(vdp, 1, 0xD0, 0, 0, 0)

    buf = _active(vdp, flavor)

    # No pixels should appear anywhere — all clipped off left edge
    assert all(buf[1 * 256 + x] == 1 for x in range(256)), \
        "EC+X=0: all pixels must be clipped, not wrapped to right side"
