"""Tests for V9938 MSX2-specific screen modes: SCREEN 4–8."""
from msx.vdp.v9938 import V9938
from msx.vdp.v9938_renderer import grb332_to_rgb, render_frame
from tests.planar_vram import planar_from_linear
from tests.render_geometry import active_region


def _active(vdp: V9938) -> bytearray:
    """render_frame() output with the constant output-height border padding
    stripped, so pixel-position assertions use native scanline coordinates."""
    return active_region(render_frame(vdp), vdp.display_height)




def _enable(vdp: V9938) -> None:
    vdp.regs[1] |= 0x40  # BL bit: enable display


# ---------------------------------------------------------------------------
# SCREEN 5 (Graphic 4): 4-bpp palette-index bitmap
# ---------------------------------------------------------------------------

def _set_screen5(vdp: V9938) -> None:
    """Set mode bits for SCREEN 5 (M3=1, M4=1): R#0=0x06."""
    _enable(vdp)
    vdp.regs[0] = 0x06  # M3=bit1, M4=bit2


def test_screen5_buffer_size_192_padded_to_212() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    assert len(render_frame(vdp)) == 256 * 212


def test_screen5_buffer_size_212_when_ln_set() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[9] = 0x80
    assert len(render_frame(vdp)) == 256 * 212


def test_screen5_high_nibble_is_left_pixel() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    # R#2=0 → base=0; row 0, pixel 0 comes from high nibble of vram[0]
    vdp.regs[2] = 0x00
    vdp.vram[0] = 0x5A  # high nibble=5 (left), low nibble=A=10 (right)

    buf = _active(vdp)
    assert buf[0] == 5   # pixel 0: high nibble


def _set_screen4(vdp: V9938) -> None:
    """Set mode bits for SCREEN 4 / GRAPHIC3 (M4=1, M3=0, M5=0): R#0=0x04.

    Real V9938 hardware renders GRAPHIC3 pixel-identically to GRAPHIC2 (same
    name/pattern/colour table layout) -- only the sprite mode differs (mode 2
    instead of mode 1). This is not a fallback or an approximation; it is the
    hardware's actual behaviour (v9938.allium's `graphic3` screen_mode
    branch)."""
    _enable(vdp)
    vdp.regs[0] = 0x04  # M4=bit2 only


def test_screen4_renders_as_graphic2_pixel_layout() -> None:
    vdp = V9938()
    _set_screen4(vdp)
    vdp.regs[2] = 0x06   # name table at 0x1800 (same layout as GRAPHIC2)
    vdp.regs[4] = 0x03   # pattern gen at 0x0000
    vdp.regs[3] = 0xFF   # colour table at 0x2000
    vdp.vram[0x1800] = 0x00  # tile 0 at name position (0, 0)
    vdp.vram[0x0000] = 0xFF  # tile 0 pattern row 0: all foreground
    vdp.vram[0x2000] = 0x41  # tile 0 colour: fg=4, bg=1

    buf = _active(vdp)
    assert buf[0] == 4  # foreground colour from the colour table, same as GRAPHIC2


def test_screen4_display_width_is_256_not_512() -> None:
    """GRAPHIC3 does not set M5, so it must not be misclassified as the wide
    (M5=1, M4=0) bitmap modes."""
    vdp = V9938()
    _set_screen4(vdp)
    assert vdp.display_width == 256


def test_screen5_low_nibble_is_right_pixel() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x00
    vdp.vram[0] = 0x5A  # high nibble=5, low nibble=10

    buf = _active(vdp)
    assert buf[1] == 10  # pixel 1: low nibble


def test_screen5_palette_indices_in_buffer() -> None:
    """Buffer values are palette indices 0–15, not RGB."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x00
    # Fill first 4 pixels: high nibbles=0x1,0x3, low nibbles=0x2,0x4
    vdp.vram[0] = 0x12   # pixels 0=1, 1=2
    vdp.vram[1] = 0x34   # pixels 2=3, 3=4

    buf = _active(vdp)
    assert buf[0] == 1
    assert buf[1] == 2
    assert buf[2] == 3
    assert buf[3] == 4


def test_screen5_vram_base_from_r2() -> None:
    """R#2 bits[6:5] select 32KB page: 0b01→page1→base=0x8000."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x20  # bits[6:5]=01 → page 1 → base = 0x8000

    vdp.vram[0x0000] = 0xFF  # decoy at base 0 — must NOT appear in output
    vdp.vram[0x8000] = 0xAB  # actual base: pixel 0=0xA=10, pixel 1=0xB=11

    buf = _active(vdp)
    assert buf[0] == 0x0A   # high nibble of 0xAB
    assert buf[1] == 0x0B   # low nibble


def test_screen5_second_row_offset() -> None:
    """Row 1 starts at base + 128 (128 bytes per row at 4bpp)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x00  # base = 0
    vdp.vram[128] = 0xCD  # row 1, first byte: pixel(1,0)=0xC, pixel(1,1)=0xD

    buf = _active(vdp)
    assert buf[1 * 256 + 0] == 0x0C
    assert buf[1 * 256 + 1] == 0x0D


def test_screen5_colour_zero_uses_border_when_tp_clear() -> None:
    """R#8 bit 5 (TP) defaults to 0: a colour-index-0 nibble is transparent and
    displays the current border colour (R#7 low nibble) instead of palette 0."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x00
    vdp.regs[7] = 0x03  # border colour 3
    vdp.vram[0] = 0x05  # high nibble=0 (transparent), low nibble=5 (opaque)

    buf = _active(vdp)
    assert buf[0] == 3  # colour 0 substituted with border
    assert buf[1] == 5  # non-zero colour unaffected


def test_screen5_colour_zero_is_opaque_when_tp_set() -> None:
    """With TP set (R#8 bit 5), colour 0 is an ordinary opaque colour and
    displays as palette entry 0, not the border."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x00
    vdp.regs[7] = 0x03  # border colour 3
    vdp.regs[8] = 0x20  # TP
    vdp.vram[0] = 0x05

    buf = _active(vdp)
    assert buf[0] == 0  # colour 0 displayed literally, not substituted
    assert buf[1] == 5


# ---------------------------------------------------------------------------
# SCREEN 8 (Graphic 7): 8-bpp GRB332 direct colour
# ---------------------------------------------------------------------------

def _set_screen8(vdp: V9938) -> None:
    """Set mode bits for SCREEN 8 (M3+M4+M5): R#0=0x0E."""
    _enable(vdp)
    vdp.regs[0] = 0x0E  # M3=bit1, M4=bit2, M5=bit3


def test_screen8_buffer_size_192_padded_to_212() -> None:
    vdp = V9938()
    _set_screen8(vdp)
    assert len(render_frame(vdp)) == 256 * 212


def test_screen8_raw_vram_byte_in_buffer() -> None:
    """render_frame SCREEN 8 output contains raw GRB332 bytes from VRAM."""
    vdp = V9938()
    _set_screen8(vdp)
    vdp.regs[2] = 0x00  # base = 0
    vdp.vram[0] = 0b11111011  # GRB332: G=7,R=6,B=3

    buf = _active(vdp)
    assert buf[0] == 0b11111011


def test_screen8_second_pixel() -> None:
    vdp = V9938()
    _set_screen8(vdp)
    vdp.regs[2] = 0x00
    vdp.vram[1] = 0x24  # second pixel

    planar_from_linear(vdp)  # built at linear addresses
    buf = _active(vdp)
    assert buf[1] == 0x24


def test_screen8_vram_base_from_r2() -> None:
    vdp = V9938()
    _set_screen8(vdp)
    vdp.regs[2] = 0x3F  # G7: R#2 bit 5 = A16 → page 1, base = 0x10000

    vdp.vram[0x0000]  = 0xFF   # decoy at offset 0 — must NOT appear
    vdp.vram[0x10000] = 0x42   # first pixel at actual base

    planar_from_linear(vdp)  # built at linear addresses
    buf = _active(vdp)
    assert buf[0] == 0x42


# ---------------------------------------------------------------------------
# grb332_to_rgb: GRB332 → (R, G, B) conversion
# ---------------------------------------------------------------------------

def test_grb332_black() -> None:
    r, g, b = grb332_to_rgb(0x00)
    assert r == 0 and g == 0 and b == 0


def test_grb332_green_channel_only() -> None:
    # 0b11100000: G=7, R=0, B=0
    r, g, b = grb332_to_rgb(0b11100000)
    assert g == 255   # 255 * 7 // 7
    assert r == 0
    assert b == 0


def test_grb332_red_channel_only() -> None:
    # 0b00011100: G=0, R=7, B=0
    r, g, b = grb332_to_rgb(0b00011100)
    assert r == 255
    assert g == 0
    assert b == 0


def test_grb332_blue_channel_only() -> None:
    # 0b00000011: G=0, R=0, B=3 (max 2-bit)
    r, g, b = grb332_to_rgb(0b00000011)
    assert b == 255   # openMSX 2-bit blue max
    assert g == 0
    assert r == 0


def test_grb332_all_channels_max() -> None:
    # 0xFF: G=7, R=7, B=3
    r, g, b = grb332_to_rgb(0xFF)
    assert r == 255
    assert g == 255
    assert b == 255


def test_grb332_example_byte() -> None:
    # 0b11111011: G=7, R=6, B=3 → openMSX intensity 255*6//7 = 218
    r, g, b = grb332_to_rgb(0b11111011)
    assert r == 255 * 6 // 7   # = 218
    assert g == 255
    assert b == 255


# ---------------------------------------------------------------------------
# SCREEN 4 (Graphic 3): same tile background as SCREEN 2
# ---------------------------------------------------------------------------

def _set_screen4(vdp: V9938) -> None:
    """SCREEN 4 (Graphic 3): M4=1 only, R#0=0x04."""
    _enable(vdp)
    vdp.regs[0] = 0x04  # M4=bit2


def test_screen4_buffer_size_192_padded_to_212() -> None:
    vdp = V9938()
    _set_screen4(vdp)
    assert len(render_frame(vdp)) == 256 * 212


def test_screen4_renders_g2_tiles() -> None:
    """SCREEN 4 background uses same G2 tile logic as SCREEN 2."""
    vdp = V9938()
    _set_screen4(vdp)

    vdp.regs[2] = 0x01   # name_base = 0x0400
    vdp.regs[3] = 0x80   # col_base  = 0x2000
    vdp.regs[4] = 0x00   # pat_base  = 0x0000

    vdp.vram[0x0400] = 0       # name[0,0] = tile 0
    vdp.vram[0x0000] = 0xFF    # pattern row 0: all fg
    vdp.vram[0x2000] = 0x65    # colour: fg=6, bg=5

    buf = _active(vdp)
    assert buf[0] == 6


def test_screen4_name_table_above_16k() -> None:
    """V9938 GRAPHIC2/3 use the full 7-bit R#2, so the name table may sit above
    the 16 KB an MSX1 4-bit mask would allow. A Konami SCC MegaROM cartridge
    places it at 0xC000 (R#2=0x30); a 4-bit mask would read it from 0x0000 (the
    pattern table) and render garbage."""
    vdp = V9938()
    _set_screen4(vdp)

    vdp.regs[2] = 0x30   # name_base = 0x30 << 10 = 0xC000 (7-bit)
    vdp.regs[3] = 0x80   # col_base  = 0x2000
    vdp.regs[4] = 0x00   # pat_base  = 0x0000

    vdp.vram[0xC000] = 0       # name[0,0] = tile 0 (read from 0xC000, not 0x0000)
    vdp.vram[0x0000] = 0xFF    # pattern row 0: all fg
    vdp.vram[0x2000] = 0x65    # colour: fg=6, bg=5

    buf = _active(vdp)
    assert buf[0] == 6


def test_screen4_vertical_scroll_r23() -> None:
    """R#23 vertical scroll applies to GRAPHIC2/3 (a no-op when R#23 = 0). With
    R#23 = 8, screen line 0 shows VRAM line 8 = name row 1 (a scrolling-playfield
    title sets R#23 to position its playfield)."""
    vdp = V9938()
    _set_screen4(vdp)

    vdp.regs[2] = 0x00   # name_base = 0x0000
    vdp.regs[3] = 0x80   # col_base  = 0x2000
    vdp.regs[4] = 0x00   # pat_base  = 0x0000
    vdp.regs[23] = 8     # scroll up one tile row

    vdp.vram[0x0000] = 0       # name[row 0, col 0] = tile 0 (would show without scroll)
    vdp.vram[0x0020] = 1       # name[row 1, col 0] = tile 1 (shows at line 0 when scrolled)
    vdp.vram[0x0008] = 0xFF    # pattern tile 1 row 0: all fg
    vdp.vram[0x2008] = 0x65    # colour tile 1 row 0: fg=6, bg=5

    buf = _active(vdp)
    assert buf[0] == 6         # line 0 shows the scrolled-in row 1, foreground colour 6


# ---------------------------------------------------------------------------
# SCREEN 6 (Graphic 5): 2-bpp, full 512-pixel width
# ---------------------------------------------------------------------------

def _set_screen6(vdp: V9938) -> None:
    """SCREEN 6 (Graphic 5): M5=1 only, R#0=0x08."""
    _enable(vdp)
    vdp.regs[0] = 0x08  # M5=bit3


def test_screen6_buffer_size_192_padded_to_212() -> None:
    vdp = V9938()
    _set_screen6(vdp)
    assert len(render_frame(vdp)) == 512 * 212


def test_screen6_buffer_size_212_when_ln_set() -> None:
    vdp = V9938()
    _set_screen6(vdp)
    vdp.regs[9] = 0x80
    assert len(render_frame(vdp)) == 512 * 212


def test_screen6_four_pixels_per_byte() -> None:
    """At 512 wide each byte yields 4 pixels (2-bpp), MSB pair first."""
    vdp = V9938()
    _set_screen6(vdp)
    vdp.regs[2] = 0x00
    # bits 7:6 = 0b11 = 3; 5:4 = 0b10 = 2; 3:2 = 0b01 = 1; 1:0 = 0b00 = 0.
    vdp.vram[0] = 0b11_10_01_00

    buf = _active(vdp)
    assert buf[0] == 3
    assert buf[1] == 2
    assert buf[2] == 1
    assert buf[3] == 0


def test_screen6_second_output_byte() -> None:
    """Output pixels 4–7 come from VRAM byte 1."""
    vdp = V9938()
    _set_screen6(vdp)
    vdp.regs[2] = 0x00
    vdp.vram[0] = 0x00
    vdp.vram[1] = 0b10_01_11_00

    buf = _active(vdp)
    assert buf[4] == 2   # bits 7:6 of byte 1
    assert buf[5] == 1   # bits 5:4
    assert buf[6] == 3   # bits 3:2


def test_screen6_vram_base_from_r2() -> None:
    vdp = V9938()
    _set_screen6(vdp)
    vdp.regs[2] = 0x20   # bits[6:5]=01 → page 1 → base = 0x8000

    vdp.vram[0x0000] = 0x00   # decoy — must not appear
    vdp.vram[0x8000] = 0b11_00_00_00   # pixel 0 = colour 3

    buf = _active(vdp)
    assert buf[0] == 3


def test_screen6_colour_zero_splits_r7_by_dot_parity_when_tp_clear() -> None:
    """TP clear (default): colour 0 shows R#7 bits 3:2 at even dots and bits
    1:0 at odd dots (openMSX precalcColorIndex0), not R#7's whole nibble."""
    vdp = V9938()
    _set_screen6(vdp)
    vdp.regs[2] = 0x00
    vdp.regs[7] = 0x06  # bits 3:2 = 1, bits 1:0 = 2
    vdp.vram[0] = 0x00  # four colour-0 dots

    buf = _active(vdp)
    assert list(buf[0:4]) == [1, 2, 1, 2]


def test_screen6_border_alternates_r7_bit_pairs() -> None:
    """SCREEN 6 border (openMSX getBorderColors): even dots R#7 bits 3:2, odd
    dots bits 1:0, across every output-height padding row."""
    vdp = V9938()
    _set_screen6(vdp)
    vdp.regs[7] = 0x06
    buf = render_frame(vdp)
    assert vdp.display_height == 192
    top_row = buf[0:512]
    assert list(top_row[0:4]) == [1, 2, 1, 2]
    assert set(top_row[0::2]) == {1} and set(top_row[1::2]) == {2}


def test_screen6_r18_edge_fill_alternates_r7_bit_pairs() -> None:
    vdp = V9938()
    _set_screen6(vdp)
    vdp.regs[7] = 0x06
    vdp.regs[8] = 0x20  # TP set: VRAM colour 0 stays palette 0
    vdp.regs[18] = 0x0F  # shift right by 1 dot (2 output pixels at 512 wide)
    buf = _active(vdp)
    assert list(buf[0:3]) == [1, 2, 0]


def test_screen5_border_is_a_single_colour() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[7] = 0x06
    buf = render_frame(vdp)
    assert set(buf[0:256]) == {6}


def test_screen6_colour_zero_is_opaque_when_tp_set() -> None:
    vdp = V9938()
    _set_screen6(vdp)
    vdp.regs[2] = 0x00
    vdp.regs[7] = 0x04  # border colour 4
    vdp.regs[8] = 0x20  # TP
    vdp.vram[0] = 0b00_01_00_00

    buf = _active(vdp)
    assert buf[0] == 0  # colour 0 displayed literally
    assert buf[1] == 1


# ---------------------------------------------------------------------------
# SCREEN 7 (Graphic 6): 4-bpp, full 512-pixel width
# ---------------------------------------------------------------------------

def _set_screen7(vdp: V9938) -> None:
    """SCREEN 7 (Graphic 6): M3+M5, R#0=0x0A."""
    _enable(vdp)
    vdp.regs[0] = 0x0A  # M3=bit1, M5=bit3


def test_screen7_buffer_size_192_padded_to_212() -> None:
    vdp = V9938()
    _set_screen7(vdp)
    assert len(render_frame(vdp)) == 512 * 212


def test_screen7_two_pixels_per_byte() -> None:
    """At 512 wide each byte yields 2 pixels: high nibble then low nibble."""
    vdp = V9938()
    _set_screen7(vdp)
    vdp.regs[2] = 0x00
    vdp.vram[0] = 0xAB   # pixel 0 = 0xA, pixel 1 = 0xB

    buf = _active(vdp)
    assert buf[0] == 0x0A
    assert buf[1] == 0x0B


def test_screen7_second_byte_is_next_two_pixels() -> None:
    vdp = V9938()
    _set_screen7(vdp)
    vdp.regs[2] = 0x00
    vdp.vram[0] = 0xAB
    vdp.vram[1] = 0xCD   # pixels 2 and 3

    planar_from_linear(vdp)  # built at linear addresses
    buf = _active(vdp)
    assert buf[2] == 0x0C
    assert buf[3] == 0x0D


def test_screen7_vram_base_from_r2() -> None:
    vdp = V9938()
    _set_screen7(vdp)
    vdp.regs[2] = 0x3F   # G6: R#2 bit 5 = A16 → page 1, base = 0x10000

    vdp.vram[0x0000]  = 0xFF   # decoy
    vdp.vram[0x10000] = 0x5E   # high nibble = 5

    planar_from_linear(vdp)  # built at linear addresses
    buf = _active(vdp)
    assert buf[0] == 5


def test_screen7_r2_bit6_alone_is_not_a_page_bit() -> None:
    """GRAPHIC 6/7 R#2 is 0 0 A16 1 1 1 1 1: bit 6 does not select page 1."""
    vdp = V9938()
    _set_screen7(vdp)
    vdp.regs[2] = 0x5F   # bit 6 set, bit 5 clear → still page 0

    vdp.vram[0x0000]  = 0x3E   # page 0: high nibble = 3
    vdp.vram[0x10000] = 0x5E   # page 1 decoy

    buf = _active(vdp)
    assert buf[0] == 3


def test_screen7_second_row_offset() -> None:
    """Row 1 starts at base + 256 bytes (256 bytes per row); output stride 512."""
    vdp = V9938()
    _set_screen7(vdp)
    vdp.regs[2] = 0x00
    vdp.vram[256] = 0x70   # row 1, first byte: high nibble = 7

    planar_from_linear(vdp)  # built at linear addresses
    buf = _active(vdp)
    assert buf[1 * 512 + 0] == 7


def test_screen7_colour_zero_uses_border_when_tp_clear() -> None:
    """TP clear (default): a 4-bit colour-index-0 nibble is transparent and
    shows the border colour, same TP semantics as SCREEN 5/6 (R#8 bit 5)."""
    vdp = V9938()
    _set_screen7(vdp)
    vdp.regs[2] = 0x00
    vdp.regs[7] = 0x02  # border colour 2
    vdp.vram[0] = 0x06  # high nibble=0 (transparent), low nibble=6 (opaque)

    buf = _active(vdp)
    assert buf[0] == 2  # colour 0 substituted with border
    assert buf[1] == 6


def test_screen7_colour_zero_is_opaque_when_tp_set() -> None:
    vdp = V9938()
    _set_screen7(vdp)
    vdp.regs[2] = 0x00
    vdp.regs[7] = 0x02  # border colour 2
    vdp.regs[8] = 0x20  # TP
    vdp.vram[0] = 0x06

    buf = _active(vdp)
    assert buf[0] == 0  # colour 0 displayed literally
    assert buf[1] == 6


# ---------------------------------------------------------------------------
# Constant output height: 192-line frames are padded to 212 with border rows
# ---------------------------------------------------------------------------

def test_screen5_192_padded_with_masked_border_rows() -> None:
    """SCREEN 5 (LN=0) output is 256x212 with 10 border rows top and bottom,
    using the R#7 low-nibble palette index as the border colour."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[7] = 0x37  # low nibble 7 → border index 7 (high nibble ignored)
    buf = render_frame(vdp)
    assert len(buf) == 256 * 212
    # Top 10 rows and bottom 10 rows are border colour 7.
    assert all(b == 7 for b in buf[:10 * 256])
    assert all(b == 7 for b in buf[(10 + 192) * 256:])


def test_screen8_192_padded_with_raw_byte_border_rows() -> None:
    """SCREEN 8 (G7) uses the raw R#7 byte (not the low nibble) as the direct
    GRB332 border colour for the padding rows."""
    vdp = V9938()
    _set_screen8(vdp)
    vdp.regs[7] = 0xB5  # full byte is the GRB332 border colour
    buf = render_frame(vdp)
    assert len(buf) == 256 * 212
    assert all(b == 0xB5 for b in buf[:10 * 256])
    assert all(b == 0xB5 for b in buf[(10 + 192) * 256:])


def test_screen5_212_mode_not_padded() -> None:
    """With LN=1 the native height is already 212; no border padding is added."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[9] = 0x80  # LN=1
    vdp.regs[7] = 0x07
    vdp.vram[0] = 0x9A  # pixel (0,0) = 9
    buf = render_frame(vdp)
    assert len(buf) == 256 * 212
    # Row 0 holds active content (no top border rows inserted).
    assert buf[0] == 9


def test_midframe_ln_toggle_still_212_rows() -> None:
    """A mid-frame R#9 LN toggle (banded render) still yields exactly 212 output
    rows — the constant output height, not doubled or re-padded."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.begin_scanline(0)
    # Toggle LN=1 partway down the frame; live regs end at 212-line mode.
    from msx.vdp._v9938_defs import _RegChange
    vdp._reg_write_log.append(_RegChange(96, 9, 0x80))
    vdp.regs[9] = 0x80
    buf = render_frame(vdp)
    assert len(buf) == 256 * 212


# ---------------------------------------------------------------------------
# Interlace mode (R#9 IL/EO): automatic even/odd page alternation
# ---------------------------------------------------------------------------

def test_display_page_bits_clears_bit5_on_first_field_when_eo() -> None:
    """With EO, the first field (even frame) shows the even page (R#2 bit 5
    forced to 0); the second field (odd frame) shows the page R#2 selects."""
    from msx.vdp.v9938_renderer import _display_page_bits

    vdp = V9938()
    vdp.regs[2] = 0x3F  # page 1 (bit 5 set)
    vdp.regs[9] = 0x04  # EO
    vdp.frame_count = 0
    assert _display_page_bits(vdp, vdp.regs, 0x60) == 0x00  # first field: page 0
    assert _display_page_bits(vdp, vdp.regs, 0x20) == 0x00

    vdp.frame_count = 1
    assert _display_page_bits(vdp, vdp.regs, 0x60) == 0x20  # second field: page 1
    assert _display_page_bits(vdp, vdp.regs, 0x20) == 0x20


def test_display_page_bits_no_toggle_when_eo_disabled() -> None:
    from msx.vdp.v9938_renderer import _display_page_bits

    vdp = V9938()
    vdp.regs[2] = 0x20
    vdp.regs[9] = 0x00  # EO clear
    vdp.frame_count = 1
    assert _display_page_bits(vdp, vdp.regs, 0x60) == 0x20  # unaffected by frame parity


def test_screen5_page_alternates_by_frame_parity_when_eo_enabled() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x20  # page 1 -> base 0x8000
    vdp.regs[9] = 0x04  # EO
    vdp.vram[0x8000] = 0xAB  # page 1 content
    vdp.vram[0x0000] = 0xCD  # page 0 content

    vdp.frame_count = 0
    assert _active(vdp)[0] == 0x0C  # first field: even page 0

    vdp.frame_count = 1
    assert _active(vdp)[0] == 0x0A  # second field: page 1 (as R#2 selects)


def test_screen5_even_page_does_not_alternate_when_eo_enabled() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x5F  # page 2 -> base 0x10000
    vdp.regs[9] = 0x04  # EO
    vdp.vram[0x10000] = 0xAB  # page 2 content
    vdp.vram[0x18000] = 0xCD  # page 3 decoy

    vdp.frame_count = 0
    assert _active(vdp)[0] == 0x0A
    vdp.frame_count = 1
    assert _active(vdp)[0] == 0x0A


def test_screen7_page_alternates_by_frame_parity_when_eo_enabled() -> None:
    vdp = V9938()
    _set_screen7(vdp)
    vdp.regs[2] = 0x3F  # page 1 -> base 0x10000
    vdp.regs[9] = 0x04  # EO
    vdp.vram[0x10000] = 0xAB
    vdp.vram[0x00000] = 0xCD

    vdp.frame_count = 0
    planar_from_linear(vdp)  # built at linear addresses
    assert _active(vdp)[0] == 0x0C  # first field: page 0

    vdp.frame_count = 1
    assert _active(vdp)[0] == 0x0A  # second field: page 1


def test_screen5_no_page_alternation_when_eo_disabled() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x20  # page 1
    vdp.regs[9] = 0x00  # EO clear
    vdp.vram[0x8000] = 0xAB
    vdp.vram[0x0000] = 0xCD

    vdp.frame_count = 0
    assert _active(vdp)[0] == 0x0A
    vdp.frame_count = 1
    assert _active(vdp)[0] == 0x0A  # unchanged regardless of frame parity


def test_il_eo_have_no_effect_on_graphic3() -> None:
    """SCREEN 0-4 (text/tile modes, GRAPHIC3 here) don't use the R#2 bitmap
    display-page field, so IL/EO and frame parity must not affect output."""
    vdp = V9938()
    _set_screen4(vdp)  # GRAPHIC3
    vdp.regs[9] = 0x0C  # IL | EO both set
    vdp.regs[2] = 0x06   # name table at 0x1800
    vdp.regs[4] = 0x03   # pattern gen at 0x0000
    vdp.regs[3] = 0xFF   # colour table at 0x2000
    vdp.vram[0x1800] = 0x00
    vdp.vram[0x0000] = 0xFF
    vdp.vram[0x2000] = 0x41  # fg=4, bg=1

    vdp.frame_count = 0
    buf_even = bytes(_active(vdp))
    vdp.frame_count = 1
    buf_odd = bytes(_active(vdp))
    assert buf_even == buf_odd


def test_s2_eo_status_bit_toggles_once_per_frame() -> None:
    """S#2 bit 1 (current field) toggles in lockstep with frame parity,
    independent of whether R#9 EO is enabled."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[15] = 2  # select S#2 for port 0x99 reads

    vdp.frame_count = 0
    render_frame(vdp)
    s2_even = vdp.read_port(0x99)

    vdp.frame_count = 1
    render_frame(vdp)
    s2_odd = vdp.read_port(0x99)

    assert s2_even & 0x02 == 0  # first field
    assert s2_odd & 0x02 == 0x02  # second field


def test_screen6_page_alternates_by_frame_parity_when_eo_enabled() -> None:
    """SCREEN 6 (G5) uses the same 32 KB page mask (0x60) as SCREEN 5."""
    vdp = V9938()
    _set_screen6(vdp)
    vdp.regs[2] = 0x20  # page 1 -> base 0x8000
    vdp.regs[9] = 0x04  # EO
    vdp.vram[0x8000] = 0xFF  # page 1: pixel 0 index = 3 (2bpp, all bits set)
    vdp.vram[0x0000] = 0x00  # page 0: pixel 0 index = 0

    vdp.frame_count = 0
    assert _active(vdp)[0] == 0  # first field: page 0

    vdp.frame_count = 1
    assert _active(vdp)[0] == 3  # second field: page 1 (as R#2 selects)


def test_screen8_page_alternates_by_frame_parity_when_eo_enabled() -> None:
    """SCREEN 8 (G7) uses the same 64 KB page bit (R#2 bit 5) as SCREEN 7."""
    vdp = V9938()
    _set_screen8(vdp)
    vdp.regs[2] = 0x3F  # page 1 -> base 0x10000
    vdp.regs[9] = 0x04  # EO
    vdp.vram[0x10000] = 0xAB  # page 1 content (raw GRB332 byte)
    vdp.vram[0x00000] = 0xCD  # page 0 content

    vdp.frame_count = 0
    planar_from_linear(vdp)  # built at linear addresses
    assert _active(vdp)[0] == 0xCD  # first field: page 0

    vdp.frame_count = 1
    assert _active(vdp)[0] == 0xAB  # second field: page 1


def test_eo_page_toggle_applies_per_band_with_frame_wide_parity() -> None:
    """A mid-frame R#2 change (banded render) still applies the SAME
    frame-wide parity bit to each band's own page selection: R#2 is banded
    per-region, but the EO toggle key (frame_count parity) is frame-wide, not
    re-read per band."""
    from msx.vdp._v9938_defs import _RegChange

    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[9] = 0x04  # EO
    vdp.regs[2] = 0x3F  # band 1 (rows 0-96): page 1 -> base 0x8000 (bits 4:0 set, no line mask)

    vdp.begin_scanline(0)
    vdp._reg_write_log.append(_RegChange(96, 2, 0x7F))  # band 2: page 3 -> base 0x18000
    vdp.regs[2] = 0x7F  # live regs hold the post-change value

    row100_offset = 100 * 128  # G4: 128 bytes/row (256 4-bit pixels)

    # Band 1 (page 1): first field -> 0x0000 (page 0), second field -> 0x8000
    vdp.vram[0x8000] = 0x11
    vdp.vram[0x0000] = 0x22
    # Band 2 (page 3): first field -> 0x10000 (page 2), second field -> 0x18000
    vdp.vram[0x10000 + row100_offset] = 0x33
    vdp.vram[0x18000 + row100_offset] = 0x44

    vdp.frame_count = 0
    buf_even = _active(vdp)
    assert buf_even[0] == 0x02          # band 1, row 0: page 0 content (high nibble)
    assert buf_even[100 * 256] == 0x03  # band 2, row 100: page 2 content

    vdp.frame_count = 1
    buf_odd = _active(vdp)
    assert buf_odd[0] == 0x01           # band 1, row 0: page 1 as R#2 selects
    assert buf_odd[100 * 256] == 0x04   # band 2, row 100: page 3 as R#2 selects


# ---------------------------------------------------------------------------
# R#2 bits 4:0 mask the bitmap display line (GRAPHIC 4-7)
# Real HB-F1XD R2MASK.BAS (GRAPHIC 4, 2026-11-25); openMSX for GRAPHIC 5-7.
# ---------------------------------------------------------------------------

def test_g4_line_formula_masks_scrolled_row_with_r2() -> None:
    """vram_row = ((y + R#23) & 0xFF) & (((R#2 & 0x1F) << 3) | 0x07)."""
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x1D      # line bit 4 masked
    vdp.regs[23] = 4
    # Screen line 20: (20 + 4) & 0xEF = 8.
    vdp.vram[8 * 128] = 0x60
    vdp.vram[24 * 128] = 0xF0  # decoy: the unmasked row
    buf = _active(vdp)
    assert buf[20 * 256] == 6


def test_r2_bits_all_set_show_every_line() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x1F
    vdp.vram[100 * 128] = 0x50
    buf = _active(vdp)
    assert buf[100 * 256] == 5


def test_r2_0x1e_repeats_each_8_line_band_pair() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x1E
    vdp.vram[0 * 128] = 0x10
    vdp.vram[7 * 128] = 0x70
    vdp.vram[8 * 128] = 0xE0   # decoy: masked out
    vdp.vram[15 * 128] = 0xF0  # decoy: masked out
    vdp.vram[16 * 128] = 0x20
    vdp.vram[23 * 128] = 0x30
    buf = _active(vdp)
    assert buf[8 * 256] == 1    # screen 8-15 show VRAM 0-7
    assert buf[15 * 256] == 7
    assert buf[16 * 256] == 2   # screen 16-23 show VRAM 16-23
    assert buf[23 * 256] == 3


def test_r2_0x0f_folds_the_screen_at_line_128() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x0F
    vdp.vram[2 * 128] = 0x30
    vdp.vram[130 * 128] = 0xE0  # decoy
    buf = _active(vdp)
    assert buf[130 * 256] == 3


def test_r2_line_mask_applies_after_vertical_scroll() -> None:
    vdp = V9938()
    _set_screen5(vdp)
    vdp.regs[2] = 0x1E
    vdp.regs[23] = 8
    vdp.vram[0] = 0x40
    vdp.vram[8 * 128] = 0xF0  # decoy: the scrolled, unmasked row
    buf = _active(vdp)
    assert buf[0] == 4


def test_r2_line_mask_keeps_the_page_in_g7() -> None:
    vdp = V9938()
    _set_screen8(vdp)
    vdp.regs[2] = 0x37  # page 1 (bit 5), bit 3 clear: line bit 6 masked
    vdp.vram[0x10000 + 6 * 256] = 0x42
    vdp.vram[0x10000 + 70 * 256] = 0xFF  # decoy: the unmasked row
    vdp.vram[6 * 256] = 0x11             # decoy: page 0
    planar_from_linear(vdp)  # built at linear addresses
    buf = _active(vdp)
    assert buf[70 * 256] == 0x42


def test_r2_line_mask_applies_in_g5() -> None:
    vdp = V9938()
    _set_screen6(vdp)
    vdp.regs[2] = 0x1E
    vdp.vram[1 * 128] = 0x40   # pixel 0 = 1
    vdp.vram[9 * 128] = 0xC0   # decoy: pixel 0 = 3
    buf = _active(vdp)
    assert buf[9 * 512] == 1


def test_r2_line_mask_applies_in_g6() -> None:
    vdp = V9938()
    _set_screen7(vdp)
    vdp.regs[2] = 0x1E
    vdp.vram[1 * 256] = 0x50
    vdp.vram[9 * 256] = 0xA0   # decoy
    planar_from_linear(vdp)  # built at linear addresses
    buf = _active(vdp)
    assert buf[9 * 512] == 5
