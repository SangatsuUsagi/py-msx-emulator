"""Tests for V9938 sprite mode 2 (SCREEN 4–8)."""
from msx.vdp._v9938_defs import _RegChange
from msx.vdp.v9938 import V9938
from tests.planar_vram import planar_from_linear
from tests.render_geometry import active_region
from tests.vdp.conftest import _render_frame_v9938 as render_frame


def _active(vdp: V9938) -> bytearray:
    """render_frame() output with the constant output-height border padding
    stripped, so pixel-position assertions use native scanline coordinates."""
    return active_region(render_frame(vdp), vdp.display_height)



# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _enable(vdp: V9938) -> None:
    vdp.regs[1] |= 0x40  # BL bit: enable display


def _set_screen5(vdp: V9938) -> None:
    _enable(vdp)
    vdp.regs[0] = 0x06  # M3=bit1, M4=bit2


def _set_screen4(vdp: V9938) -> None:
    """GRAPHIC3 (M4=1, M3=0, M5=0): renders background like GRAPHIC2 but
    still uses sprite mode 2, same as every other M4-set mode."""
    _enable(vdp)
    vdp.regs[0] = 0x04  # M4=bit2 only


# R#5=0x77, R#11=0 -> SAT base (512-byte aligned, (R#5 & 0xFC) << 7) = 0x3A00.
# The per-sprite colour table shares the SAT's own base-register window (see
# _render_sprites_mode2's comment) at a colour-index expression whose bits
# 9:7 are gated by R#5 bits 2:0 rather than simply relocated -- "colour table
# = SAT - 0x200" is only hardware-accurate when R#5 bit 2 is 1 (so SAT's own
# bit 9 is 1 and the subtraction doesn't borrow) and bits 1:0 are 1 (so sprite
# indices 8-31 don't alias sprites 0-7's colour data via the low 7-8 bits of
# sprite_idx*16). 0x77 sets all three -- the BIOS/every real ROM's convention
# (this project's own real-ROM ports use e.g. R#5=0xF7) -- so every test in
# this file using _SAT_R5/_SAT_BASE/_COL_BASE stays on the simple relationship.
_SAT_R5 = 0x77
_SAT_BASE = 0x3A00
_COL_BASE = _SAT_BASE - 0x200


def _write_sat_entry(
    vdp: V9938, idx: int, y: int, x: int, pat: int, attr: int = 0
) -> None:
    base = (_SAT_BASE + idx * 4) & 0x1FFFF
    vdp.vram[base]     = y & 0xFF
    vdp.vram[base + 1] = x & 0xFF
    vdp.vram[base + 2] = pat & 0xFF
    vdp.vram[base + 3] = attr & 0xFF


def _write_col_entry(
    vdp: V9938, sprite_idx: int, line_idx: int, color: int,
    or_mode: bool = False, ec: bool = False, ic: bool = False,
) -> None:
    # Per-line colour byte: EC(7) | CC(6) | IC(5) | 0 | colour(3:0).
    entry = color & 0x0F
    if or_mode:
        entry |= 0x40  # CC
    if ic:
        entry |= 0x20  # IC
    if ec:
        entry |= 0x80  # EC
    vdp.vram[(_COL_BASE + sprite_idx * 16 + line_idx) & 0x1FFFF] = entry


def _terminate_sat(vdp: V9938, after_idx: int) -> None:
    # Sprite mode 2 (SCREEN 4-8) terminates the list on Y == 216 (0xD8), not 208.
    vdp.vram[(_SAT_BASE + after_idx * 4) & 0x1FFFF] = 0xD8


# ---------------------------------------------------------------------------
# Sprite mode 2: colour from colour table
# ---------------------------------------------------------------------------

def test_sprite_mode2_colour_from_colour_table() -> None:
    """Per-scanline colour comes from the colour table, not SAT attr bits 3:0."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00  # SPG at 0x0000

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _terminate_sat(vdp, after_idx=1)

    _write_col_entry(vdp, sprite_idx=0, line_idx=0, color=6)

    vdp.vram[0] = 0x80  # pattern 0, row 0: leftmost bit set

    buf = _active(vdp)
    # y=0 → y_top=1; sprite at scan line 1, col 0
    assert buf[1 * 256 + 0] == 6


def test_sprite_mode2_colour_table_r5_low_bits_gate_not_relocate() -> None:
    """R#5 bits 1:0 (base bits 8:7) GATE, not simply relocate, the low bits
    of the per-sprite colour offset (sprite_idx*16 + line) -- found by an
    allium weed pass (while investigating a menu screen whose text rendered
    blank).
    With R#5 = 0x74 (bits 1:0 clear), sprite 8's offset (8*16=128, bit 7 set)
    has that bit masked to 0 by the colour-table read, so sprite 8 reads the
    SAME colour byte as sprite 0 (bit 7 already 0 there) -- not a distinct,
    merely-relocated byte the way `col_base + i*16 + line` (no gating) would
    give. Confirmed against openMSX's exact VDPVRAM addressing algorithm by a
    200000-case brute-force simulation during development of this fix."""
    vdp = V9938()
    _set_screen5(vdp)
    # R#5 bits 7:2 = 0x77's own bits 7:2 (same sat_base = _SAT_BASE = 0x3A00
    # as every other test here), but bits 1:0 cleared instead of set.
    vdp.regs[5] = 0x74   # colour-table "high" part = 0x3800
    vdp.regs[6] = 0x00   # SPG at 0x0000
    vdp.vram[0] = 0x80   # pattern 0, row 0: leftmost bit set

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)    # y_top=1
    _write_sat_entry(vdp, 8, y=50, x=0, pat=0)   # y_top=51
    _terminate_sat(vdp, after_idx=9)

    # Sprite 0's colour entry (sprite_idx*16+line=0) lives at 0x3800.
    vdp.vram[0x3800] = 6

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 6, "sprite 0 shows its own colour entry"
    assert buf[51 * 256 + 0] == 6, (
        "sprite 8 aliases sprite 0's colour entry (bit 7 gated to 0), "
        "not left transparent by reading an uninitialised relocated byte"
    )


def test_screen4_graphic3_still_uses_sprite_mode2() -> None:
    """GRAPHIC3 (SCREEN4) renders its background like GRAPHIC2, but sprites
    use mode 2 (colour table, 216 terminator) just like every M4-set mode --
    it is not sprite mode 1 despite the GRAPHIC2-like background."""
    vdp = V9938()
    _set_screen4(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _terminate_sat(vdp, after_idx=1)
    _write_col_entry(vdp, sprite_idx=0, line_idx=0, color=6)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 6  # colour-table colour, the sprite-mode-2 path


def test_sprite_mode2_terminator_is_216_not_208() -> None:
    """Mode-2 list stops at Y=216 (0xD8); entries after it are not drawn, and a
    sprite at Y=208 (0xD0) is a normal sprite, not a terminator."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    # idx0: visible sprite at y_top=1. idx1: terminator (0xD8). idx2: opaque
    # "garbage" after the terminator that must NOT be drawn.
    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    vdp.vram[(_SAT_BASE + 1 * 4) & 0x1FFFF] = 0xD8     # terminator
    _write_sat_entry(vdp, 2, y=9, x=0, pat=0)          # y_top=10, would be visible
    _write_col_entry(vdp, sprite_idx=0, line_idx=0, color=6)
    _write_col_entry(vdp, sprite_idx=2, line_idx=0, color=7)
    vdp.vram[0] = 0x80  # pattern 0, row 0: leftmost bit set (shared by both)

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 6           # idx0 before terminator: drawn
    assert buf[10 * 256 + 0] == 0          # idx2 after terminator: not drawn


def test_sprite_mode2_y208_is_not_a_terminator() -> None:
    """A sprite at Y=208 (0xD0) must still render in mode 2 (only 216 stops)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[9] = 0x80  # LN: 212-line mode so y_top=209 is on-screen
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=208, x=0, pat=0)   # y_top=209
    _terminate_sat(vdp, after_idx=1)
    _write_col_entry(vdp, sprite_idx=0, line_idx=0, color=5)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[209 * 256 + 0] == 5  # 0xD0 is a normal sprite, rendered


def test_sprite_mode2_terminator_chains_lower_priority_sprites() -> None:
    """Undocumented V9938 behaviour: the Y=216 (0xD8) terminator stops the whole
    list — the terminating sprite AND every higher-numbered (lower-priority)
    sprite after it are hidden, even though they have valid positions/colours."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    # Sprites 0..2 visible (rows 1,2,3), sprite 3 = terminator, sprites 4..6
    # have valid on-screen positions but must all be suppressed by the chain.
    for idx in range(3):
        _write_sat_entry(vdp, idx, y=idx, x=0, pat=0)       # y_top = idx+1
        _write_col_entry(vdp, sprite_idx=idx, line_idx=0, color=6)
    vdp.vram[(_SAT_BASE + 3 * 4) & 0x1FFFF] = 0xD8          # terminator at sprite 3
    for idx in range(4, 7):
        _write_sat_entry(vdp, idx, y=idx + 6, x=0, pat=0)   # y_top = 11,12,13
        _write_col_entry(vdp, sprite_idx=idx, line_idx=0, color=7)
    vdp.vram[0] = 0x80  # pattern 0, row 0: leftmost bit set

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 6   # sprite 0 (before terminator): drawn
    assert buf[3 * 256 + 0] == 6   # sprite 2 (before terminator): drawn
    for line in (11, 12, 13):      # sprites 4,5,6 (after terminator): all hidden
        assert buf[line * 256 + 0] == 0


def test_sprite_mode2_sat_attr_colour_bits_ignored() -> None:
    """SAT attr bits 3:0 are not used as colour; colour table is authoritative."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    # attr has colour bits = 5, but colour table says colour 9
    _write_sat_entry(vdp, 0, y=0, x=0, pat=0, attr=0x05)
    _terminate_sat(vdp, after_idx=1)

    _write_col_entry(vdp, sprite_idx=0, line_idx=0, color=9)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 9


def test_sprite_mode2_colour_per_scanline() -> None:
    """Colour table provides a different colour for each sprite scanline."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _terminate_sat(vdp, after_idx=1)

    _write_col_entry(vdp, 0, line_idx=0, color=3)  # scan line 1
    _write_col_entry(vdp, 0, line_idx=1, color=5)  # scan line 2

    # Pattern rows 0 and 1 both have leftmost pixel set
    vdp.vram[0] = 0x80  # pattern 0, row 0
    vdp.vram[1] = 0x80  # pattern 0, row 1

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 3
    assert buf[2 * 256 + 0] == 5


# ---------------------------------------------------------------------------
# Sprite mode 2: early clock (EC) X shift
# ---------------------------------------------------------------------------

def test_sprite_mode2_early_clock_shifts_x_left() -> None:
    """EC bit (bit 7 of the per-line colour byte) shifts sprite X by −32."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    # EC=1, X=64 → effective X = (64 − 32) = 32
    _write_sat_entry(vdp, 0, y=0, x=64, pat=0)
    _terminate_sat(vdp, after_idx=1)

    _write_col_entry(vdp, 0, 0, color=7, ec=True)
    vdp.vram[0] = 0x80  # leftmost pixel

    buf = _active(vdp)
    assert buf[1 * 256 + 32] == 7   # pixel at shifted position
    assert buf[1 * 256 + 64] != 7   # original position is not set


def test_sprite_mode2_no_early_clock_without_flag() -> None:
    """Without EC, X is unchanged."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=64, pat=0, attr=0x00)  # EC=0
    _terminate_sat(vdp, after_idx=1)

    _write_col_entry(vdp, 0, 0, color=7)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[1 * 256 + 64] == 7   # pixel at original position
    assert buf[1 * 256 + 32] != 7


# ---------------------------------------------------------------------------
# Sprite mode 2: OR mode pixel blending
# ---------------------------------------------------------------------------

def test_sprite_mode2_or_mode_blends_with_higher_priority() -> None:
    """OR-mode sprite colour is OR'd with the already-painted higher-priority colour."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    # Sprite 0 (higher priority): colour 3 = 0b0011
    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=3, or_mode=False)

    # Sprite 1 (lower priority, OR mode): colour 4 = 0b0100
    _write_sat_entry(vdp, 1, y=0, x=0, pat=0)
    _write_col_entry(vdp, 1, 0, color=4, or_mode=True)

    _terminate_sat(vdp, after_idx=2)

    vdp.vram[0] = 0x80  # pattern 0 row 0: leftmost pixel

    buf = _active(vdp)
    # 3 | 4 = 7
    assert buf[1 * 256 + 0] == 7


def test_sprite_mode2_no_or_mode_higher_priority_wins() -> None:
    """Without OR mode, a higher-priority sprite blocks a lower-priority one."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=3, or_mode=False)

    _write_sat_entry(vdp, 1, y=0, x=0, pat=0)
    _write_col_entry(vdp, 1, 0, color=5, or_mode=False)

    _terminate_sat(vdp, after_idx=2)

    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 3  # sprite 0 colour wins


def test_sprite_mode2_or_mode_does_not_set_coincidence() -> None:
    """A CC=1 (OR-mode) sprite cannot collide: the Handbook (Fig. 4.68 note 1)
    states conflicts are not detected when a CC=1 sprite overlaps the CC=0
    sprite it combines with, and openMSX skips any sprite whose CC or IC bit is
    set on both sides of every pair it tests."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=3)

    _write_sat_entry(vdp, 1, y=0, x=0, pat=0)
    _write_col_entry(vdp, 1, 0, color=4, or_mode=True)

    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert vdp.status & 0x20 == 0   # C (coincidence) NOT set
    assert buf[1 * 256 + 0] == 7    # still OR-combined (3 | 4)


# ---------------------------------------------------------------------------
# Sprite mode 2: 8-sprites-per-line limit
# ---------------------------------------------------------------------------

def test_s0_read_clears_5s_and_c_together() -> None:
    """An S#0 read returns F/5S/C once, then clears all three (mask ~0xE0)."""
    vdp = V9938()
    vdp.status = 0x80 | 0x40 | 0x20 | 0x03  # F + 5S + C + sprite index 3
    result = vdp.read_port(0x99)            # R#15 defaults to 0 → S#0
    assert result & 0x40  # 5S reported on this read
    assert result & 0x20  # C reported on this read
    assert not (vdp.status & 0x80)  # F cleared
    assert not (vdp.status & 0x40)  # 5S cleared
    assert not (vdp.status & 0x20)  # C cleared


def test_s0_read_reports_real_overflow_index_when_5s_set() -> None:
    """When 5S/9S is set, S#0 bits 4:0 must report the actual overflowing
    sprite's index (as the renderer stored it), not the idle placeholder
    (0x1F) -- the read path previously discarded it unconditionally."""
    vdp = V9938()
    vdp.status = 0x40 | 0x07  # 5S set, overflowing sprite index 7
    result = vdp.read_port(0x99)
    assert result & 0x1F == 7


def test_5s_and_c_persist_across_frames_until_s0_read() -> None:
    """A frame that sets 5S/C, with no S#0 read, must leak the flags into a
    later frame that has neither a 5th sprite nor a collision (matches real
    V9938/TMS9918A hardware and openMSX: 5S/C are only cleared by an S#0
    read, never reset at frame start)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    # Frame 1: 9 sprites on one line → 5S; two overlap → C.
    for i in range(9):
        _write_sat_entry(vdp, i, y=0, x=0, pat=0)
        _write_col_entry(vdp, i, 0, color=i + 1)
    _terminate_sat(vdp, after_idx=9)
    vdp.vram[0] = 0x80
    render_frame(vdp)
    assert vdp.status & 0x40  # 5S set this frame
    assert vdp.status & 0x20  # C set this frame

    # Frame 2: a single sprite, no 5th, no overlap — and no S#0 read between.
    for i in range(9):
        _write_sat_entry(vdp, i, y=216, x=0, pat=0)  # 0xD8 terminator-ish clear
    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _terminate_sat(vdp, after_idx=1)
    _write_col_entry(vdp, 0, 0, color=1)
    render_frame(vdp)
    assert vdp.status & 0x40, "5S must persist across frames without an S#0 read"
    assert vdp.status & 0x20, "C must persist across frames without an S#0 read"


def test_sprite_mode2_9th_sprite_flag() -> None:
    """V9938 mode 2 allows 8 sprites per line; 9th triggers S#0 bit 6."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    for i in range(9):
        _write_sat_entry(vdp, i, y=0, x=i * 8, pat=0)
        _write_col_entry(vdp, i, 0, color=i + 1)
    _terminate_sat(vdp, after_idx=9)

    render_frame(vdp)

    assert vdp.status & 0x40           # 9th-sprite flag set
    assert (vdp.status & 0x1F) == 8   # index of 9th sprite (0-based = 8)


def test_sprite_mode2_unread_9s_freezes_the_overflow_number() -> None:
    """vdp-sprites "The rule holds in sprite mode 2"."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    for i in range(9):  # sprites 0-8 on line 1: the 9th is sprite 8
        _write_sat_entry(vdp, i, y=0, x=i * 8, pat=0)
        _write_col_entry(vdp, i, 0, color=1)
    _terminate_sat(vdp, after_idx=9)
    render_frame(vdp)
    assert vdp.status & 0x40
    assert (vdp.status & 0x1F) == 8

    # Next frame, no S#0 read: sprites 0-1 on line 100, 2-10 on line 50, so
    # the 9th sprite is now 10.
    for i in range(2):
        _write_sat_entry(vdp, i, y=99, x=i * 8, pat=0)
    for i in range(2, 11):
        _write_sat_entry(vdp, i, y=49, x=i * 8, pat=0)
        _write_col_entry(vdp, i, 0, color=1)
    _terminate_sat(vdp, after_idx=11)
    render_frame(vdp)

    assert vdp.status & 0x40
    assert (vdp.status & 0x1F) == 8


def test_f_set_by_this_frames_vblank_does_not_block_5s() -> None:
    """The V9938 renders after begin_scanline(vblank_start_line) sets F: the
    5S gate uses F as it was before that, so this frame's own F does not
    block 5S."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    for i in range(9):
        _write_sat_entry(vdp, i, y=0, x=i * 8, pat=0)
        _write_col_entry(vdp, i, 0, color=1)
    _terminate_sat(vdp, after_idx=9)

    vdp.begin_scanline(vdp.vblank_start_line)
    assert vdp.status & 0x80
    render_frame(vdp)

    assert vdp.status & 0x40
    assert (vdp.status & 0x1F) == 8


def test_sprite_mode2_9th_sprite_not_rendered() -> None:
    """The 9th sprite on a line is not rendered."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    for i in range(9):
        _write_sat_entry(vdp, i, y=0, x=i * 8, pat=0)
        _write_col_entry(vdp, i, 0, color=i + 1)
    _terminate_sat(vdp, after_idx=9)

    vdp.vram[0] = 0x80  # leftmost pixel for all patterns

    buf = _active(vdp)
    # Sprites 0–7 each occupy one column; sprite 8 is at x=64 but must NOT be rendered
    # Sprite 7 is at x=56, colour=8 → buf[1*256+56] == 8
    assert buf[1 * 256 + 56] == 8   # sprite 7 (last rendered)
    assert buf[1 * 256 + 64] != 9   # sprite 8 (9th, not rendered)


def test_sprite_mode2_ic_suppresses_coincidence() -> None:
    """IC bit (bit 5) on an overlapping sprite suppresses the coincidence flag."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=3)

    _write_sat_entry(vdp, 1, y=0, x=0, pat=0)
    _write_col_entry(vdp, 1, 0, color=4, ic=True)  # ignore collision

    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    render_frame(vdp)
    assert vdp.status & 0x20 == 0   # coincidence NOT flagged


def test_sprite_mode2_colour_zero_does_not_collide_at_default_tp() -> None:
    """TP (R#8 bit 5) defaults to 0 (colour 0 transparent): a colour-0 sprite
    takes no part in coincidence, matching real V9938 hardware (openMSX
    canSpriteColor0Collide() is false here)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=0)   # transparent
    _write_sat_entry(vdp, 1, y=0, x=0, pat=0)
    _write_col_entry(vdp, 1, 0, color=4)   # overlapping, opaque
    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert vdp.status & 0x20 == 0        # no coincidence at TP=0
    assert buf[1 * 256 + 0] == 4         # lower-priority opaque sprite shows through


def test_sprite_mode2_colour_zero_collides_when_tp_set() -> None:
    """With TP=1 (R#8 bit 5), colour 0 is not transparent: a colour-0 sprite
    collides and is painted as palette entry 0, so the higher-priority sprite 0
    wins the pixel."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    vdp.regs[8] |= 0x20  # TP

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=0)   # transparent, but TP set
    _write_sat_entry(vdp, 1, y=0, x=0, pat=0)
    _write_col_entry(vdp, 1, 0, color=4)   # overlapping, opaque
    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert vdp.status & 0x20             # coincidence flagged
    assert buf[1 * 256 + 0] == 0         # opaque colour 0 claims the pixel at TP=1


def test_sprite_mode2_two_colour_zero_sprites_collide_when_tp_set() -> None:
    """Two overlapping colour-0 sprites collide with each other when TP=1,
    even though neither is painted."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    vdp.regs[8] |= 0x20  # TP

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=0)
    _write_sat_entry(vdp, 1, y=0, x=0, pat=0)
    _write_col_entry(vdp, 1, 0, color=0)
    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert vdp.status & 0x20             # coincidence flagged
    assert buf[1 * 256 + 0] == 0         # nothing painted (backdrop)


def test_sprite_mode2_colour_zero_ic_suppresses_coincidence_when_tp_set() -> None:
    """IC (bit 5 of the colour-table byte) still suppresses coincidence for a
    colour-0 sprite that TP has made collision-eligible."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    vdp.regs[8] |= 0x20  # TP

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=4)
    _write_sat_entry(vdp, 1, y=0, x=0, pat=0)
    _write_col_entry(vdp, 1, 0, color=0, ic=True)
    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    render_frame(vdp)
    assert vdp.status & 0x20 == 0        # IC sprite does not flag coincidence


def test_sprite_mode2_ic_on_higher_priority_sprite_also_suppresses() -> None:
    """IC excludes its sprite from collision detection whichever side of the
    overlap it is on: a non-IC sprite overlapping an IC sprite must not flag C
    either (openMSX tests IC on both sprites of every pair)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=3, ic=True)   # higher priority, ignores collision
    _write_sat_entry(vdp, 1, y=0, x=0, pat=0)
    _write_col_entry(vdp, 1, 0, color=4)            # lower priority, ordinary sprite
    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    render_frame(vdp)
    assert vdp.status & 0x20 == 0


# ---------------------------------------------------------------------------
# Sprite mode 2: collision coordinates (S#3-S#6)
# ---------------------------------------------------------------------------

def _read_status(vdp: V9938, reg: int) -> int:
    vdp.regs[15] = reg
    return vdp.read_port(0x99)


def _collide_at(vdp: V9938, y: int, x: int, first_idx: int = 0) -> None:
    """Place an overlapping opaque sprite pair at SAT Y/X, single pixel each."""
    _write_sat_entry(vdp, first_idx, y=y, x=x, pat=0)
    _write_col_entry(vdp, first_idx, 0, color=3)
    _write_sat_entry(vdp, first_idx + 1, y=y, x=x, pat=0)
    _write_col_entry(vdp, first_idx + 1, 0, color=4)


def test_sprite_mode2_collision_coordinates_reported() -> None:
    """S#3/S#4 hold the collision X and S#5/S#6 the collision Y, biased by
    +12 dots / +8 lines as the hardware reports them (Handbook Sec. 5.3.3)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    _collide_at(vdp, y=9, x=40)
    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    render_frame(vdp)
    assert vdp.status & 0x20                 # C set
    assert _read_status(vdp, 3) == 40 + 12   # X low
    assert _read_status(vdp, 4) == 0xFE      # X high bit clear, unused bits read 1
    assert _read_status(vdp, 6) == 0xFC      # Y high bits clear, unused bits read 1
    assert _read_status(vdp, 5) == 10 + 8    # Y low (SAT Y 9 → display line 10)


def test_sprite_mode2_collision_x_ninth_bit() -> None:
    """A collision past dot 243 pushes the biased X over 255, so S#4 bit 0 is set."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    _collide_at(vdp, y=0, x=250)
    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    render_frame(vdp)
    assert _read_status(vdp, 3) == (250 + 12) & 0xFF
    assert _read_status(vdp, 4) == 0xFF


def test_sprite_mode2_collision_coordinates_take_earliest_line() -> None:
    """With collisions on two lines, the coordinates describe the earliest one."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    _collide_at(vdp, y=0, x=8, first_idx=0)    # display line 1
    _collide_at(vdp, y=4, x=0, first_idx=2)    # display line 5
    _terminate_sat(vdp, after_idx=4)
    vdp.vram[0] = 0x80

    render_frame(vdp)
    assert _read_status(vdp, 3) == 8 + 12
    assert _read_status(vdp, 5) == 1 + 8


def _collision_at_line_10_dot_40() -> V9938:
    """A SCREEN 5 VDP whose render latched a collision at dot 40 of line 10
    (S#3 52, S#5 18)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    _collide_at(vdp, y=9, x=40)  # SAT Y 9 -> display line 10
    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80
    return vdp


def test_s5_read_resets_collision_coordinates() -> None:
    """vdp-sprites "Reading S#5 resets the coordinate pair": the read clears
    nothing; the values stay until the next frame starts (real HB-F1XD)."""
    vdp = _collision_at_line_10_dot_40()
    render_frame(vdp)
    assert _read_status(vdp, 5) == 18
    assert _read_status(vdp, 3) == 52
    assert _read_status(vdp, 5) == 18


# ---------------------------------------------------------------------------
# An S#5 read takes the scan position (real SONY HB-F1XD, STATHI2/STATHI3)
# ---------------------------------------------------------------------------

def _read_s5_at(vdp: V9938, display_line: int, line_cycle: int) -> int:
    vdp.display_line = display_line
    vdp._line_cycle = line_cycle
    return _read_status(vdp, 5)


def test_s5_scan_position_shows_from_the_next_frame() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    _read_s5_at(vdp, 20, 76)
    vdp.begin_scanline(0)
    assert _read_status(vdp, 5) == 28         # line 20 + 8
    assert _read_status(vdp, 3) == 118        # (76 * 6 - 32) // 4 + 12
    assert _read_status(vdp, 4) == 0xFE


def test_s5_scan_position_not_before_the_next_frame() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    assert _read_s5_at(vdp, 20, 76) == 0
    assert _read_s5_at(vdp, 20, 120) == 0


def test_s5_read_from_the_hr_start_counts_the_next_line() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    _read_s5_at(vdp, 20, 200)                 # past the graphics HR start (176)
    vdp.begin_scanline(0)
    assert _read_status(vdp, 5) == 29         # line 21 + 8
    assert _read_status(vdp, 3) == 0x30       # X 304
    assert _read_status(vdp, 4) == 0xFF


def test_s5_scan_y_past_255_sets_s6_bit_0() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    _read_s5_at(vdp, 250, 0)
    vdp.begin_scanline(0)
    assert _read_status(vdp, 5) == 2          # 258 & 0xFF
    assert _read_status(vdp, 6) & 0x01


def test_a_collision_cancels_the_pending_scan_position() -> None:
    vdp = _collision_at_line_10_dot_40()
    _read_s5_at(vdp, 20, 76)
    render_frame(vdp)
    vdp.begin_scanline(0)
    assert _read_status(vdp, 3) == 52
    assert _read_status(vdp, 5) == 18


def test_collision_coordinate_reads_do_not_clear_s0_flags() -> None:
    """S#3-S#6 are separate registers: reading them must not clear S#0's
    F/5S/C flags the way a read of S#0 does."""
    vdp = V9938()
    vdp.status = 0x80 | 0x40 | 0x20 | 0x03
    for reg in (3, 4, 5, 6):
        _read_status(vdp, reg)
    assert vdp.status & 0xE0 == 0x80 | 0x40 | 0x20


def test_s6_bit1_reports_the_display_field() -> None:
    """S#6 = 1 1 1 1 1 1 EO Y8: bit 1 follows the field (S#2 bit 1), as a
    real HB-F1XD reports it (2026-10-05: S#6 reads FC and FE in turn)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.frame_count = 0
    render_frame(vdp)  # first field
    assert _read_status(vdp, 6) == 0xFC
    vdp.frame_count = 1
    render_frame(vdp)  # second field
    assert _read_status(vdp, 6) == 0xFE
    assert _read_status(vdp, 2) & 0x02 == 0x02


def test_s6_bit0_is_collision_y_bit8() -> None:
    vdp = V9938()
    vdp.collision_y = 0x3FF  # bits 8 and 9 set; only bit 8 is reported
    vdp.frame_count = 0
    assert _read_status(vdp, 6) == 0xFD


def test_nonexistent_status_register_reads_ff() -> None:
    """R#15 >= 10 selects no status register; the read returns 0xFF and leaves
    S#0's flags alone (openMSX VDP::peekStatusReg default case)."""
    vdp = V9938()
    vdp.status = 0x80 | 0x40 | 0x20
    assert _read_status(vdp, 10) == 0xFF
    assert _read_status(vdp, 15) == 0xFF
    assert vdp.status & 0xE0 == 0x80 | 0x40 | 0x20


def test_sprite_mode1_collision_coordinates_reported() -> None:
    """The V9938 fills the collision coordinates in sprite mode 1 too (openMSX
    SpriteChecker::checkSprites1: "verified: collision coords are also filled
    in for sprite mode 1")."""
    vdp = V9938()
    _enable(vdp)                  # GRAPHIC1: sprite mode 1
    vdp.regs[5] = 0x0E            # SAT at 0x0700
    vdp.regs[6] = 0x00            # sprite patterns at 0x0000
    sat_base = (vdp.regs[5] & 0x7F) << 7
    for idx, color in ((0, 3), (1, 4)):
        base = (sat_base + idx * 4) & 0x3FFF
        vdp.vram[base]     = 0        # Y = 0 → display line 1
        vdp.vram[base + 1] = 24       # X
        vdp.vram[base + 2] = 0        # pattern 0
        vdp.vram[base + 3] = color
    vdp.vram[(sat_base + 2 * 4) & 0x3FFF] = 0xD0  # terminator
    vdp.vram[0] = 0x80

    render_frame(vdp)
    assert vdp.status & 0x20
    assert _read_status(vdp, 3) == 24 + 12
    assert _read_status(vdp, 5) == 1 + 8


def test_sprite_mode2_leading_cc_sprite_invisible() -> None:
    """A CC=1 sprite with higher priority than any CC=0 sprite is not drawn;
    the lower-priority CC=0 sprite shows through (not OR'd)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    # Sprite 0 (highest priority) is CC=1 → leading, must be invisible.
    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=4, or_mode=True)
    # Sprite 1 (lower priority) is the CC=0 base.
    _write_sat_entry(vdp, 1, y=0, x=0, pat=0)
    _write_col_entry(vdp, 1, 0, color=3, or_mode=False)
    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 3   # CC=0 shows; leading CC=1 neither drawn nor OR'd (not 4, not 7)


def test_sprite_mode2_lone_cc_sprite_invisible() -> None:
    """A CC=1 sprite with no CC=0 sprite on the line is entirely invisible."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=5, or_mode=True)  # lone CC=1
    _terminate_sat(vdp, after_idx=1)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[1 * 256 + 0] != 5   # not drawn (backdrop shows)


def test_sprite_mode2_cc_after_cc0_still_ors() -> None:
    """A CC=1 sprite that follows a CC=0 sprite still OR-combines (normal use)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=3, or_mode=False)  # CC=0 base
    _write_sat_entry(vdp, 1, y=0, x=0, pat=0)
    _write_col_entry(vdp, 1, 0, color=4, or_mode=True)   # CC=1 overlay
    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 7   # 3 | 4


def test_sprite_mode2_intervening_cc0_sprite_stops_the_or_merge() -> None:
    """A CC=1 sprite ORs only into the nearest CC=0 sprite above it: sprite 1
    (CC=0, at X=100) ends sprite 0's merge chain, so sprite 2 (CC=1) does not
    OR into sprite 0's pixel at X=0 (openMSX drawMode2)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=2, or_mode=False)
    _write_sat_entry(vdp, 1, y=0, x=100, pat=0)
    _write_col_entry(vdp, 1, 0, color=4, or_mode=False)
    _write_sat_entry(vdp, 2, y=0, x=0, pat=0)
    _write_col_entry(vdp, 2, 0, color=1, or_mode=True)
    _terminate_sat(vdp, after_idx=3)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 2     # not 2 | 1
    assert buf[1 * 256 + 100] == 4   # sprite 2 does not cover X=100


def test_sprite_mode2_cc_sprite_merges_into_the_chain_of_its_cc0_sprite() -> None:
    """Sprite 2 (CC=1) ORs into sprite 1 (CC=0, the nearest above it) at X=100,
    and shows its own colour where no sprite of an earlier chain is drawn."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _write_col_entry(vdp, 0, 0, color=2, or_mode=False)
    _write_sat_entry(vdp, 1, y=0, x=100, pat=0)
    _write_col_entry(vdp, 1, 0, color=4, or_mode=False)
    _write_sat_entry(vdp, 2, y=0, x=100, pat=0)
    _write_col_entry(vdp, 2, 0, color=1, or_mode=True)
    _write_sat_entry(vdp, 3, y=0, x=50, pat=0)
    _write_col_entry(vdp, 3, 0, color=8, or_mode=True)
    _terminate_sat(vdp, after_idx=4)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[1 * 256 + 100] == 5   # 4 | 1
    assert buf[1 * 256 + 50] == 8    # its own colour


def test_sprite_mode2_screen8_uses_fixed_sprite_palette() -> None:
    """SCREEN 8 sprites use the fixed GRAPHIC7 sprite palette, not the
    programmable palette. Colour 8 → fixed GRB332 byte 0x9D (from 0x472),
    NOT the programmable-palette-derived 0x3C."""
    vdp = V9938()
    _enable(vdp)
    vdp.regs[0] = 0x0E  # SCREEN 8 (G7): M3+M4+M5
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _terminate_sat(vdp, after_idx=1)
    _write_col_entry(vdp, 0, 0, color=8)
    vdp.vram[0] = 0x80  # sprite pattern row 0, leftmost pixel

    planar_from_linear(vdp)  # built at linear addresses
    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 0x9D   # fixed GRAPHIC7 sprite palette entry 8
    assert buf[1 * 256 + 0] != 0x3C   # not the programmable-palette result


# ---------------------------------------------------------------------------
# Sprite mode 2: 16×16 sprites
# ---------------------------------------------------------------------------

def _set_16x16(vdp: V9938) -> None:
    vdp.regs[1] |= 0x02  # SI bit: 16×16 sprites


def test_sprite_mode2_16x16_quadrant_layout() -> None:
    """16×16 sprite: N=top-left, N+1=bottom-left, N+2=top-right, N+3=bottom-right."""
    vdp = V9938()
    _set_screen5(vdp)
    _set_16x16(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00  # SPG at 0x0000

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)  # pat & 0xFC = 0
    _terminate_sat(vdp, after_idx=1)

    # Top half = sprite lines 0–7 (screen line 1..8); bottom half = lines 8–15.
    vdp.vram[0 * 8 + 0] = 0x80  # char 0 (top-left)  row0: px 0
    vdp.vram[2 * 8 + 0] = 0x01  # char 2 (top-right) row0: px 7 → sprite px 15
    vdp.vram[1 * 8 + 0] = 0x80  # char 1 (bottom-left)  row0: px 0
    vdp.vram[3 * 8 + 0] = 0x01  # char 3 (bottom-right) row0: px 7 → sprite px 15

    for ln in range(16):
        _write_col_entry(vdp, 0, ln, color=6)

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 6    # top-left  px 0
    assert buf[1 * 256 + 15] == 6   # top-right px 15
    assert buf[9 * 256 + 0] == 6    # bottom-left  px 0  (screen line 9 = sprite row 8)
    assert buf[9 * 256 + 15] == 6   # bottom-right px 15


def test_sprite_mode2_16x16_right_edge_clips_no_wrap() -> None:
    """A 16×16 sprite past the right edge clips; pixels do not wrap to the left."""
    vdp = V9938()
    _set_screen5(vdp)
    _set_16x16(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=248, pat=0)
    _terminate_sat(vdp, after_idx=1)

    vdp.vram[0 * 8 + 0] = 0xFF  # top-left  row0: px 0–7  → screen 248–255
    vdp.vram[2 * 8 + 0] = 0xFF  # top-right row0: px 8–15 → screen 256–263 (off-screen)
    for ln in range(16):
        _write_col_entry(vdp, 0, ln, color=7)

    buf = _active(vdp)
    assert buf[1 * 256 + 255] == 7   # last on-screen pixel drawn
    assert buf[1 * 256 + 0] != 7     # right half clipped, not wrapped to the left


def test_sprite_mode2_16x16_early_clock_off_left_edge() -> None:
    """EC pushing a 16×16 sprite fully off the left edge draws nothing (no wrap)."""
    vdp = V9938()
    _set_screen5(vdp)
    _set_16x16(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)  # x=0, EC → -32 → fully off-screen
    _terminate_sat(vdp, after_idx=1)

    vdp.vram[0 * 8 + 0] = 0xFF
    vdp.vram[2 * 8 + 0] = 0xFF
    for ln in range(16):
        _write_col_entry(vdp, 0, ln, color=7, ec=True)

    buf = _active(vdp)
    assert 7 not in buf[1 * 256:2 * 256]  # nothing drawn on the line, no wrap


# ---------------------------------------------------------------------------
# Sprite mode 2 in the 512-wide modes (SCREEN 6/7): horizontal doubling
# ---------------------------------------------------------------------------

def test_sprite_mode2_512_mode_doubles_horizontally() -> None:
    """In a 512-wide mode the 256-dot sprite plane is doubled: sprite dot at X
    covers screen columns 2X and 2X+1, in a 512-stride buffer. In GRAPHIC6 both
    columns carry the full 4-bit colour (GRAPHIC5 splits it — see below)."""
    vdp = V9938()
    _enable(vdp)
    vdp.regs[0] = 0x0A  # SCREEN 7 (G6): 512 wide, 4 bits per dot
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=10, pat=0)
    _terminate_sat(vdp, after_idx=1)
    _write_col_entry(vdp, 0, 0, color=7)
    vdp.vram[0] = 0x80  # pattern row 0, leftmost dot

    planar_from_linear(vdp)  # built at linear addresses
    buf = _active(vdp)
    assert len(buf) == 512 * vdp.display_height
    # sprite dot at sx=10 → doubled to columns 20 and 21 on scan line 1
    assert buf[1 * 512 + 20] == 7
    assert buf[1 * 512 + 21] == 7
    assert buf[1 * 512 + 19] != 7


def test_sprite_mode2_g5_splits_colour_across_the_dot_pair() -> None:
    """GRAPHIC5 (SCREEN 6) holds 2 bits per screen dot, so a sprite dot's 4-bit
    colour splits: bits 3:2 on the left screen pixel, bits 1:0 on the right.
    Confirmed on openMSX -- a solid colour-6 sprite renders as palette 1 / palette
    2 columns, never as a palette-6 block."""
    vdp = V9938()
    _enable(vdp)
    vdp.regs[0] = 0x08  # SCREEN 6 (G5)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=10, pat=0)
    _terminate_sat(vdp, after_idx=1)
    _write_col_entry(vdp, 0, 0, color=6)  # 0b0110 → left 0b01, right 0b10
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[1 * 512 + 20] == 1
    assert buf[1 * 512 + 21] == 2


def test_sprite_mode2_g5_splits_the_or_combined_colour() -> None:
    """The CC OR-merge happens on the 4-bit colour, so GRAPHIC5 splits the
    combined value: 3 | 4 = 7 → left 0b01, right 0b11."""
    vdp = V9938()
    _enable(vdp)
    vdp.regs[0] = 0x08  # SCREEN 6 (G5)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00

    _write_sat_entry(vdp, 0, y=0, x=10, pat=0)
    _write_col_entry(vdp, 0, 0, color=3)
    _write_sat_entry(vdp, 1, y=0, x=10, pat=0)
    _write_col_entry(vdp, 1, 0, color=4, or_mode=True)
    _terminate_sat(vdp, after_idx=2)
    vdp.vram[0] = 0x80

    buf = _active(vdp)
    assert buf[1 * 512 + 20] == 1
    assert buf[1 * 512 + 21] == 3


# ---------------------------------------------------------------------------
# SPD (Sprite Disable) — R#8 bit 2
# ---------------------------------------------------------------------------

def test_spd_bit_disables_all_sprites() -> None:
    """R#8 bit 1 (SPD=1) disables sprite rendering entirely."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    vdp.regs[8] = 0x02  # SPD=1 (bit 1)

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _terminate_sat(vdp, after_idx=1)
    _write_col_entry(vdp, 0, 0, color=7)
    vdp.vram[0] = 0xFF  # all pixels set in pattern row 0

    buf = _active(vdp)

    # Sprite should not appear on line 1 (y_top=1)
    assert all(buf[1 * 256 + x] != 7 for x in range(8)), \
        "SPD=1: sprites must not render"


def test_spd_bit_clear_allows_sprites() -> None:
    """R#8 bit 1 = 0 (SPD=0) allows normal sprite rendering."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    vdp.regs[8] = 0x00  # SPD=0

    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _terminate_sat(vdp, after_idx=1)
    _write_col_entry(vdp, 0, 0, color=7)
    vdp.vram[0] = 0x80  # bit 7 only → pixel at x=0

    buf = _active(vdp)

    assert buf[1 * 256 + 0] == 7, "SPD=0: sprite must render normally"




# ---------------------------------------------------------------------------
# Sprite multiplexer / "sprite doubler": mid-screen SAT base (R#5) switch
# ---------------------------------------------------------------------------

def test_sprite_doubler_mid_screen_sat_switch() -> None:
    """A mid-frame R#5 change switches the sprite attribute table base, letting a
    game show a second set of 32 sprites in the lower screen region (a sprite
    multiplexer title). Sprites from the second SAT must appear in the lower
    region; the old single-SAT-per-frame pass dropped them."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[6] = 0x00       # sprite pattern generator at 0x0000
    vdp.vram[0] = 0xFF       # pattern 0, row 0: 8 opaque pixels

    # R#5 bit 2 set (and bits 1:0, harmless here with only sprite 0 in use) on
    # both SATs, same reasoning as _SAT_R5 above -- "colour table = SAT -
    # 0x200" only holds when R#5 bit 2 is 1.
    sat_a = 0x3A00           # R#5 = 0x77
    sat_b = 0x3E00           # R#5 = 0x7F

    def put_sprite(base: int, y: int, color: int) -> None:
        vdp.vram[base] = y          # sprite 0 Y
        vdp.vram[base + 1] = 0      # X
        vdp.vram[base + 2] = 0      # pattern 0
        vdp.vram[base + 3] = 0
        vdp.vram[base + 4] = 0xD8   # terminator
        vdp.vram[(base - 0x200) + 0] = color & 0x0F  # sprite 0, line 0 colour

    put_sprite(sat_a, y=9, color=6)    # appears at screen line 10 (upper region)
    put_sprite(sat_b, y=149, color=7)  # appears at screen line 150 (lower region)

    # Banded frame: start with SAT-A, switch R#5 to SAT-B at line 96 (mid screen).
    vdp._frame_start_regs = vdp.regs[:]
    vdp._frame_start_regs[5] = 0x77
    vdp.regs[5] = 0x7F
    vdp._frame_start_palette = vdp.palette[:]
    vdp._reg_write_log = [_RegChange(95, 5, 0x7F)]   # effective line 96

    buf = _active(vdp)

    assert buf[10 * 256 + 0] == 6, "upper region shows SAT-A sprite"
    assert buf[150 * 256 + 0] == 7, "lower region shows SAT-B sprite (doubler)"


def test_sprite_pass_split_on_vscroll_no_ghost() -> None:
    """A split screen whose regions carry different R#23 (vertical scroll) but
    share one SAT must position each region's sprites with that region's vscroll.
    Sprites belonging to the main region (main vscroll) must not leak into the
    top region, which scrolls differently (the split-screen top-border ghost)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00       # SPG at 0x0000
    vdp.vram[0] = 0xFF       # pattern 0, row 0: 8 opaque pixels

    # Sprite 0 → screen line 5 under the MAIN vscroll (0); under the TOP vscroll
    # (0x28) it maps outside the top region, so real hardware never shows it in
    # lines 0-31. The old single-vscroll pass drew it at line 5 (the ghost).
    _write_sat_entry(vdp, 0, y=4, x=0, pat=0)     # y_top = 5
    _write_col_entry(vdp, sprite_idx=0, line_idx=0, color=6)
    # Sprite 1 → screen line 100, a legitimate main-region sprite.
    _write_sat_entry(vdp, 1, y=99, x=0, pat=0)    # y_top = 100
    _write_col_entry(vdp, sprite_idx=1, line_idx=0, color=7)
    _terminate_sat(vdp, after_idx=2)

    # Top region lines 0-30 use vscroll 0x28; R#23 → 0 from line 31 on.
    vdp._frame_start_regs = vdp.regs[:]
    vdp._frame_start_regs[23] = 0x28
    vdp.regs[23] = 0x00
    vdp._frame_start_palette = vdp.palette[:]
    vdp._reg_write_log = [_RegChange(30, 23, 0x00)]   # effective line 31

    buf = _active(vdp)

    assert buf[5 * 256 + 0] == 0, "no ghost sprite in the top region"
    assert buf[100 * 256 + 0] == 7, "main-region sprite still drawn"


def test_sprite_visible_in_both_vscroll_regions() -> None:
    """One sprite (single SAT) whose VRAM band maps into BOTH the top and the
    bottom region under each region's own R#23 must render in both places. The
    per-line vscroll pass evaluates each scanline against its own vscroll, so a
    sprite genuinely straddling the split appears twice (matching openMSX, which
    re-reads R#23 per line) — it is not confined to a single region."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00       # SPG at 0x0000
    vdp.vram[0] = 0xFF       # pattern 0, row 0: 8 opaque pixels

    # Sprite 0, y_top = 45. Top region vscroll 0x28 → visible at screen line 5
    # (sprite_row 0); bottom region vscroll 0 → visible at screen line 45.
    _write_sat_entry(vdp, 0, y=44, x=0, pat=0)     # y_top = 45
    _write_col_entry(vdp, sprite_idx=0, line_idx=0, color=6)
    _terminate_sat(vdp, after_idx=1)

    # Top region lines 0-30 use vscroll 0x28; R#23 → 0 from line 31 on.
    vdp._frame_start_regs = vdp.regs[:]
    vdp._frame_start_regs[23] = 0x28
    vdp.regs[23] = 0x00
    vdp._frame_start_palette = vdp.palette[:]
    vdp._reg_write_log = [_RegChange(30, 23, 0x00)]   # effective line 31

    buf = _active(vdp)

    assert buf[5 * 256 + 0] == 6, "sprite shows in top region under top vscroll"
    assert buf[45 * 256 + 0] == 6, "same sprite shows in bottom region under its vscroll"
    assert buf[20 * 256 + 0] == 0, "not visible between the two mapped bands"


def test_spd_blanks_sprites_per_band() -> None:
    """A split screen may blank sprites over just its status band by setting SPD
    (R#8 bit 1) there while leaving them enabled in the play band. A sprite whose
    VRAM band maps into BOTH regions under each region's R#23 must therefore render
    only in the SPD=0 band, not the SPD=1 one — the real-hardware fix for the
    split-screen status-bar ghost (SPD is applied per scanline, like R#23)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00       # SPG at 0x0000
    vdp.vram[0] = 0xFF       # pattern 0, row 0: 8 opaque pixels

    # Sprite 0, y_top = 45: top region vscroll 0x28 → screen line 5; bottom region
    # vscroll 0 → screen line 45. Same geometry as the dual-region case above.
    _write_sat_entry(vdp, 0, y=44, x=0, pat=0)     # y_top = 45
    _write_col_entry(vdp, sprite_idx=0, line_idx=0, color=6)
    _terminate_sat(vdp, after_idx=1)

    # Top region lines 0-30: vscroll 0x28 AND SPD=1 (sprites blanked, the status
    # band). From line 31: vscroll 0, SPD=0 (play area).
    vdp._frame_start_regs = vdp.regs[:]
    vdp._frame_start_regs[23] = 0x28
    vdp._frame_start_regs[8] = 0x02   # SPD=1 in the top band
    vdp.regs[23] = 0x00
    vdp.regs[8] = 0x00
    vdp._frame_start_palette = vdp.palette[:]
    vdp._reg_write_log = [_RegChange(30, 23, 0x00),   # effective line 31
                          _RegChange(30, 8, 0x00)]

    buf = _active(vdp)

    assert buf[5 * 256 + 0] == 0, "top-band copy blanked by SPD=1 (no status ghost)"
    assert buf[45 * 256 + 0] == 6, "play-band sprite still drawn (SPD=0)"


def test_high_y_sprite_pulled_up_by_vscroll_renders_full_height() -> None:
    """A high-VRAM-Y sprite (near 255) pulled onto mid-screen by R#23 vertical
    scroll must render its full height. An earlier VRAM-row clip (256 - y_top) cut
    it short because the clip was in VRAM-Y space, not screen space: a sprite at
    y_top=251 pulled to screen line 189 by vscroll=62 showed only 5 of its 8 rows.
    openMSX applies no such clip (its per-line (line - y) & 0xFF < magSize test
    wraps VRAM row 255->0), so the full sprite must appear."""
    vdp = V9938()
    _set_screen5(vdp)            # SI=0 → 8x8 sprites (render_size 8)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    vdp.regs[23] = 151          # vertical scroll (whole frame, non-banded)
    for row in range(8):
        vdp.vram[row] = 0xFF    # pattern 0, rows 0-7: opaque pixel at x=0
    _write_sat_entry(vdp, 0, y=250, x=0, pat=0)   # y_top = 251 (near VRAM top)
    for line_idx in range(8):
        _write_col_entry(vdp, sprite_idx=0, line_idx=line_idx, color=7)
    _terminate_sat(vdp, after_idx=1)

    buf = _active(vdp)

    # base_line = (251 - 151) & 0xFF = 100; all 8 rows must appear at 100..107
    # (the old 256 - y_top = 5 clip cut this to rows 100..104).
    for y in range(100, 108):
        assert buf[y * 256 + 0] == 7, f"row {y} of the pulled-up sprite is missing"


def test_sprite_mode2_wraps_past_line_255_to_top_of_screen() -> None:
    """A sprite whose screen-line band itself crosses the 255->0 wrap (not
    just its VRAM-Y position, as in the test above) must show only the
    wrapped remainder at the top of the screen. base_line = (y_top - vscroll)
    & 0xFF = 250 here, so the sprite's unwrapped band would be screen lines
    250-257; the display is well under 250 lines tall, so only the two rows
    that wrap past 256 (screen lines 0-1, sprite pattern rows 6-7) are
    visible -- the other six rows have no on-screen line to appear at. A
    naive range(max(lo, base_line), min(hi, end)) without the wraparound
    chain() would show nothing here at all."""
    vdp = V9938()
    _set_screen5(vdp)             # SI=0 -> 8x8 sprites (render_size 8)
    vdp.regs[5] = _SAT_R5
    vdp.regs[6] = 0x00
    vdp.regs[23] = 0              # no vertical scroll (whole frame, non-banded)
    vdp.vram[6] = 0xFF            # pattern row 6: opaque pixel at x=0
    vdp.vram[7] = 0xFF            # pattern row 7: opaque pixel at x=0
    _write_sat_entry(vdp, 0, y=249, x=0, pat=0)   # y_top = 250
    for line_idx in range(8):
        _write_col_entry(vdp, sprite_idx=0, line_idx=line_idx, color=7)
    _terminate_sat(vdp, after_idx=1)

    buf = _active(vdp)

    assert buf[0 * 256 + 0] == 7, "wrapped sprite row 6 must appear at screen line 0"
    assert buf[1 * 256 + 0] == 7, "wrapped sprite row 7 must appear at screen line 1"
    assert buf[2 * 256 + 0] == 0, "no further wrap beyond the two overflowing rows"


def test_sprite_mode1_visible_in_both_vscroll_regions() -> None:
    """Sprite mode 1 (_render_sprites) shares the same per-scanline
    vscroll/SPD run scan as sprite mode 2 -- a sprite whose VRAM band maps
    into both regions of a banded split, under each region's own R#23, must
    render in both places here too, mirroring
    test_sprite_visible_in_both_vscroll_regions's sprite mode 2 case."""
    vdp = V9938()
    _enable(vdp)                  # GRAPHIC1: sprite mode 1
    vdp.regs[5] = 0x0E            # SAT at 0x0700
    vdp.regs[6] = 0x00            # sprite patterns at 0x0000
    sat_base = (vdp.regs[5] & 0x7F) << 7
    vdp.vram[0] = 0x80            # pattern 0, row 0: pixel at x=0

    # Sprite 0, y_top = 45. Top region vscroll 0x28 -> screen line 5; bottom
    # region vscroll 0 -> screen line 45 (same geometry as the sprite mode 2
    # version of this test above).
    base = sat_base & 0x3FFF
    vdp.vram[base] = 44            # Y=44 -> y_top=45
    vdp.vram[base + 1] = 0         # X=0
    vdp.vram[base + 2] = 0         # pattern 0
    vdp.vram[base + 3] = 6         # colour 6
    vdp.vram[(sat_base + 4) & 0x3FFF] = 0xD0   # terminator (sprite mode 1: Y=0xD0)

    # Top region lines 0-30 use vscroll 0x28; R#23 -> 0 from line 31 on.
    vdp._frame_start_regs = vdp.regs[:]
    vdp._frame_start_regs[23] = 0x28
    vdp.regs[23] = 0x00
    vdp._frame_start_palette = vdp.palette[:]
    vdp._reg_write_log = [_RegChange(30, 23, 0x00)]   # effective line 31

    buf = _active(vdp)

    assert buf[5 * 256 + 0] == 6, "sprite shows in top region under top vscroll"
    assert buf[45 * 256 + 0] == 6, "same sprite shows in bottom region under its vscroll"
    assert buf[20 * 256 + 0] == 0, "not visible between the two mapped bands"


# ---------------------------------------------------------------------------
# SCREEN 4 (GRAPHIC 3): G2-style tile background + sprite mode 2 composited
# on top. Guards that sprites are drawn OVER the background plane in SCREEN 4.
# ---------------------------------------------------------------------------

def test_screen4_sprite_drawn_over_g3_background() -> None:
    vdp = V9938()
    _enable(vdp)
    vdp.regs[0] = 0x04            # SCREEN 4 (G3): M4=1, M3=0, M5=0
    vdp.regs[5] = _SAT_R5         # SAT 0x3A00, colour table 0x3800
    vdp.regs[6] = 0x00            # sprite pattern generator at 0x0000
    # G2/G3 background tables (kept clear of SAT/colour/SPG regions)
    vdp.regs[2] = 0x04            # name base 0x1000
    vdp.regs[4] = 0x04            # pattern base 0x2000
    vdp.regs[10] = 0x02           # colour base 0x8000
    vdp.regs[3] = 0x00
    name_base, pat_base, col_base = 0x1000, 0x2000, 0x8000

    # Background: every cell = tile 0; tile 0 is a solid colour-9 block (first band)
    for n in range(768):
        vdp.vram[name_base + n] = 0x00
    for r in range(8):
        vdp.vram[pat_base + r] = 0xFF     # all pixels set
        vdp.vram[col_base + r] = 0x99     # fg=9, bg=9 → solid colour 9

    # Sprite 0 at (0,0), pattern 0 (row 0 = 8 solid pixels), per-line colour 6
    _write_sat_entry(vdp, 0, y=0, x=0, pat=0)
    _terminate_sat(vdp, after_idx=1)
    _write_col_entry(vdp, sprite_idx=0, line_idx=0, color=6)
    vdp.vram[0] = 0xFF            # sprite pattern 0, row 0: 8 pixels set

    buf = _active(vdp)

    # Background shows the tile colour where no sprite covers it
    assert buf[5 * 256 + 100] == 9, "G3 background tile colour"
    assert buf[1 * 256 + 20] == 9, "background beside the sprite"
    # Sprite (y=0 → y_top=1, scanline 1, cols 0-7) is composited OVER the tile
    assert buf[1 * 256 + 0] == 6, "sprite pixel must overwrite the background"
    assert buf[1 * 256 + 7] == 6, "sprite spans 8 px over the background"
