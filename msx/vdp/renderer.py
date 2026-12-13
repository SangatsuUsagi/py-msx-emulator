from __future__ import annotations

from itertools import chain
from typing import TYPE_CHECKING, Iterable

from msx.boundary import OUTPUT_HEIGHT
from msx.vdp._geometry import ZERO_BYTE, pad_to_output_height

if TYPE_CHECKING:
    from msx.vdp.vdp import VDP

_W = 256
_H = 192

# Precomputed tile-row lookup: _ROW_BYTES[pat][fg][bg] → 8-byte slice.
# Eliminates the 8-iteration per-pixel Python loop in G1/G2 renderers.
# Memory cost: 256 × 16 × 16 × 8 bytes ≈ 512 KB, built once at import time.
# msx/vdp/v9938_renderer.py imports this table for its Graphic 1 renderer.
#
# PORT-NOTE: three-level nested list of bytes objects, each level a separate
#   heap-allocated PyObject with its own indirection/refcount, indexed
#   _ROW_BYTES[pat][fg][bg] in the hottest tile-rendering loops.
# Rust equivalent: flatten to a single [u8; 256*16*16*8] (or
#   [[u8;8]; 256*16*16]) const array indexed by pat*256 + fg*16 + bg (built at
#   compile time via a const fn or build script) — a single contiguous
#   cache-friendly lookup instead of three pointer chases.
# C++ equivalent: a single flat std::array<uint8_t, 256*16*16*8> (or
#   std::array<std::array<uint8_t,8>, 256*16*16>) computed once via a
#   constexpr function or static initializer.
# Kept as-is here because: eliminates the 8-iteration per-pixel Python loop
#   in the G1/G2 renderers; Python has no cheaper way to express a flat
#   compile-time-computed array of this size than nested lists.
_ROW_BYTES: list[list[list[bytes]]] = [
    [
        [
            bytes((fg if (pat >> (7 - px)) & 1 else bg) for px in range(8))
            for bg in range(16)
        ]
        for fg in range(16)
    ]
    for pat in range(256)
]

# _ROW_BYTES regrouped by colour byte for Graphic 2: _CB_ROWS[bd][cb][pat] is
# _ROW_BYTES[pat][fg][bg], with fg/bg the high/low nibble of the colour byte
# cb and a 0 nibble replaced by the backdrop bd. It holds the same bytes
# objects, but its 16 x 256 lists of 256 references take about 9 MB on
# 64-bit CPython and about 24 ms to build at import.
# msx/vdp/v9938_renderer.py's _render_g2 uses it too, with bd = _colour0().
# PORT-NOTE: flat, this table is 8 MiB of row data. Prefer an index into
#   _ROW_BYTES computed once per colour byte (fg and bg resolved from cb and
#   bd), so the native core needs only the 512 KB _ROW_BYTES.
_CB_ROWS: list[list[list[bytes]]] = []
for _bd in range(16):
    _by_cb: list[list[bytes]] = []
    for _cb in range(256):
        _fg = (_cb >> 4) & 0x0F
        _bg = _cb & 0x0F
        _fg = _fg if _fg else _bd
        _bg = _bg if _bg else _bd
        _by_cb.append([_ROW_BYTES[_pat][_fg][_bg] for _pat in range(256)])
    _CB_ROWS.append(_by_cb)
del _bd, _by_cb, _cb, _fg, _bg

# Precomputed sprite-pattern-byte → 8-bit-per-pixel lookup: _SPRITE_BITS[b] →
# 8-byte 0/1 slice. Eliminates the 8-iteration per-pixel Python loop in
# _sprite_row_pixels, same pattern as _ROW_BYTES above (single-level list of
# bytes here, so the nested-list PORT-NOTE on _ROW_BYTES doesn't apply — this
# one is already a flat array, directly portable as a const [[u8;8]; 256]).
_SPRITE_BITS: list[bytes] = [
    bytes((b >> (7 - bit)) & 1 for bit in range(8)) for b in range(256)
]


def render_frame(vdp: VDP, skip_render: bool = False) -> bytearray:
    """Render one TMS9918A frame to a border-padded palette-index buffer.

    Dispatches on the M1-M3 mode bits (R#1/R#0, TMS9918A datasheet naming) to
    pick a screen-mode renderer; `skip_render` (a frame the frontend skips
    under frame-skip or fast-forward) returns an empty buffer but still sets
    S#0 as a full render would. The only VDP state a render changes is the
    sprite status in S#0 (5S / index / C); VBlank is raised by
    VDP.begin_vblank(), which Machine.run_frame calls.
    """
    buf, status = _render(vdp, skip_render)
    vdp.status = status
    return buf


def render_preview(vdp: VDP) -> bytearray:
    """Render the current frame like render_frame, leaving S#0 unchanged."""
    return _render(vdp, False)[0]


def _render(vdp: VDP, skip_render: bool) -> tuple[bytearray, int]:
    """Render a frame; return it with the S#0 value the render produces."""
    status = vdp.status
    r0 = vdp.regs[0]
    r1 = vdp.regs[1]
    border = vdp.regs[7] & 0x0F

    if not (r1 & 0x40):  # BL (Blank) bit clear → blank display
        if skip_render:
            return bytearray(0), status
        # bytearray([b]) * n is a single C-level fill; [b] * n would first build
        # an n-element Python list (≈48× slower on this per-frame path).
        return bytearray([border]) * (_W * OUTPUT_HEIGHT), status

    # M1/M2 (R#1 bits 4/3), M3 (R#0 bit 1): TMS9918A screen-mode select. R#0
    # has no M4 on this chip (TI data manual §2.2.1). M1=1: Text (SCREEN 0).
    # M3=1: Graphic 2 (SCREEN 2). M2=1: Multicolor (SCREEN 3). All clear:
    # Graphic 1 (SCREEN 1). The mixes, as a real SONY HB-10 shows them
    # (MIXED3.BAS, MIXED4.BAS) and openMSX draws them on TMS
    # VDPs: M2+M3 multicolour per third, M1+M3 text per third, M1+M2 (with or
    # without M3) fixed stripes. No M1 mode draws sprites.
    m1 = (r1 >> 4) & 1
    m2 = (r1 >> 3) & 1
    m3 = (r0 >> 1) & 1

    h = vdp.display_height
    buf = ZERO_BYTE * (_W * h)

    if skip_render:
        # A skipped frame still runs the sprite pass, so S#0 never depends on
        # whether the frontend presents the frame. The pass plots into a
        # scratch buffer that is dropped; the background is not rendered.
        if not m1 and not vdp.debug_disable_sprites:
            status = _render_sprites(vdp, buf, status)
        return bytearray(0), status

    if m1:
        if m2:
            _render_fixed_stripes(vdp, buf)
        elif m3:
            _render_text_per_third(vdp, buf)
        else:
            _render_text(vdp, buf)
    else:
        if m3 and m2:
            _render_mc_per_third(vdp, buf)
        elif m3:
            _render_g2(vdp, buf)
        elif m2:
            _render_mc(vdp, buf)
        else:
            _render_g1(vdp, buf)
        if not vdp.debug_disable_sprites:
            status = _render_sprites(vdp, buf, status)

    # Centre the 192-line frame in the constant OUTPUT_HEIGHT-row buffer (border =
    # R#7 low nibble; the TMS9918A has no SCREEN 8 raw-byte border case).
    return pad_to_output_height(buf, h, _W, bytes((border,))), status


def _backdrop(vdp: VDP) -> int:
    return vdp.regs[7] & 0x0F


def _color(c: int, backdrop: int) -> int:
    return backdrop if c == 0 else c


# ---------------------------------------------------------------------------
# Graphic 1 (SCREEN 1) — 32×24 tiles, colour per 8-tile group
# ---------------------------------------------------------------------------

def _render_g1(vdp: VDP, buf: bytearray) -> None:
    name_base = (vdp.regs[2] & 0x0F) << 10
    pat_base = (vdp.regs[4] & 0x07) << 11
    col_base = vdp.regs[3] << 6
    bd = _backdrop(vdp)
    # Same hot-loop treatment as _render_g2: vram/table locals, inlined _color,
    # hoisted row pixel base. Behaviour-preserving.
    vram = vdp.vram
    row_bytes = _ROW_BYTES

    for row in range(24):
        row_px_base = row * 8 * _W
        for col in range(32):
            tile = vram[(name_base + row * 32 + col) & 0x3FFF]
            cb = vram[(col_base + tile // 8) & 0x3FFF]
            hi = (cb >> 4) & 0x0F
            fg = hi if hi else bd
            lo = cb & 0x0F
            bg = lo if lo else bd
            pat_base_tile = pat_base + tile * 8
            col_start = row_px_base + col * 8
            for py in range(8):
                pat = vram[(pat_base_tile + py) & 0x3FFF]
                row_start = col_start + py * _W
                buf[row_start:row_start + 8] = row_bytes[pat][fg][bg]


# ---------------------------------------------------------------------------
# Graphic 2 (SCREEN 2) — 32×24 tiles, per-row per-tile colour
# ---------------------------------------------------------------------------

def _render_g2(vdp: VDP, buf: bytearray) -> None:
    name_base = (vdp.regs[2] & 0x0F) << 10
    pat_base = (vdp.regs[4] & 0x04) << 11
    col_base = (vdp.regs[3] & 0x80) << 6
    # TMS9918A G2 band masking: R3[6:0] / R4[1:0] control which sector-select
    # address bits vary. 0 bits collapse band1/2 tables onto band0.
    col_mask = ((vdp.regs[3] & 0x7F) << 6) | 0x3F
    pat_mask = ((vdp.regs[4] & 0x03) << 11) | 0x7FF
    bd = _backdrop(vdp)

    # Hot loop (6144 tile lines/frame; the largest share of MSX1 wall time
    # in a SCREEN 2 game). Per tile, the pattern and colour addresses are
    # computed once: tile_offset has its low 3 bits clear and both masks
    # keep the low 3 bits, so (tile_offset + py) & mask is
    # (tile_offset & mask) + py, and the base (0 or 0x2000) plus a masked
    # value (at most 0x1FFF) never needs the & 0x3FFF wrap. The colour byte
    # selects its fg/bg-resolved pattern table from _CB_ROWS. Each scanline
    # is joined from its 32 tile rows and stored with one slice assignment
    # (192 per frame instead of 6144).
    # PORT-NOTE: pat_addr/col_addr/parts are fixed 32-entry scratch arrays;
    #   a native port writes each 8-byte row straight into the frame buffer.
    vram = vdp.vram
    cb_rows = _CB_ROWS[bd]
    w = _W
    pat_addr = [0] * 32
    col_addr = [0] * 32
    parts = [b""] * 32
    join = b"".join

    for row in range(24):
        band_offset = (row // 8) * 0x800
        name_row = name_base + row * 32
        for col in range(32):
            tile_offset = band_offset + vram[(name_row + col) & 0x3FFF] * 8
            pat_addr[col] = pat_base + (tile_offset & pat_mask)
            col_addr[col] = col_base + (tile_offset & col_mask)
        line_start = row * 8 * w
        for py in range(8):
            for col in range(32):
                parts[col] = cb_rows[vram[col_addr[col] + py]][vram[pat_addr[col] + py]]
            buf[line_start:line_start + w] = join(parts)
            line_start += w


# ---------------------------------------------------------------------------
# Text (SCREEN 0) — 40×24 chars, 6 pixels wide, no sprites
# ---------------------------------------------------------------------------

def _render_text(vdp: VDP, buf: bytearray) -> None:
    name_base = (vdp.regs[2] & 0x0F) << 10
    pat_base = (vdp.regs[4] & 0x07) << 11
    bg = vdp.regs[7] & 0x0F
    # Text colour 0 is transparent: the backdrop (R#7 low nibble) shows
    # through (TI data manual Table 2-3, §2.4).
    fg = _color((vdp.regs[7] >> 4) & 0x0F, bg)
    border = bg

    buf[:] = bytes([border]) * (_W * _H)

    for row in range(24):
        for col in range(40):
            tile = vdp.vram[(name_base + row * 40 + col) & 0x3FFF]
            for py in range(8):
                pat = vdp.vram[(pat_base + tile * 8 + py) & 0x3FFF]
                y = row * 8 + py
                for px in range(6):
                    c = fg if (pat >> (7 - px)) & 1 else bg
                    buf[y * _W + 8 + col * 6 + px] = c


def _render_text_per_third(vdp: VDP, buf: bytearray) -> None:
    """M1 + M3: text 1 whose pattern number is the name byte plus 256 per
    screen third, with the pattern address masked as in graphic 2 (R#4 bit 2
    the 8 KB half, bits 1-0 keep or merge the thirds). A real SONY HB-10
    shows this (MIXED4.BAS step 4, 2026-12-07), as openMSX's
    TEXT1Q mode does (TMS VDPs only)."""
    name_base = (vdp.regs[2] & 0x0F) << 10
    pat_base = (vdp.regs[4] & 0x04) << 11
    pat_mask = ((vdp.regs[4] & 0x03) << 11) | 0x7FF
    bg = vdp.regs[7] & 0x0F
    fg = _color((vdp.regs[7] >> 4) & 0x0F, bg)

    buf[:] = bytes([bg]) * (_W * _H)

    for row in range(24):
        third = row >> 3
        for col in range(40):
            tile = vdp.vram[(name_base + row * 40 + col) & 0x3FFF]
            tile_offset = ((third << 8) | tile) * 8
            start = row * 8 * _W + 8 + col * 6
            for py in range(8):
                pat = vdp.vram[pat_base | ((tile_offset + py) & pat_mask)]
                for px in range(6):
                    buf[start + px] = fg if (pat >> (7 - px)) & 1 else bg
                start += _W


def _render_fixed_stripes(vdp: VDP, buf: bytearray) -> None:
    """M1 + M2 (M3 either): every line is 8 background dots, 40 cells of 4
    text-colour and 2 background dots, then 8 background dots; VRAM is not
    read. A real SONY HB-10 shows this (MIXED4.BAS steps 6 and 7,
    2026-12-07), as openMSX's renderBogus does (TMS VDPs only)."""
    bg = vdp.regs[7] & 0x0F
    fg = _color((vdp.regs[7] >> 4) & 0x0F, bg)
    line = bytes([bg]) * 8 + bytes([fg, fg, fg, fg, bg, bg]) * 40 + bytes([bg]) * 8
    buf[:] = line * _H


# ---------------------------------------------------------------------------
# Multicolor (SCREEN 3) — 64×48 blocks of 4×4 pixels
# ---------------------------------------------------------------------------

def _render_mc(vdp: VDP, buf: bytearray) -> None:
    name_base = (vdp.regs[2] & 0x0F) << 10
    pat_base = (vdp.regs[4] & 0x07) << 11
    bd = _backdrop(vdp)

    for row in range(24):
        for col in range(32):
            tile = vdp.vram[(name_base + row * 32 + col) & 0x3FFF]
            # MULTICOLOR uses only 2 of the 8 pattern bytes per cell: the byte
            # pair is selected by (row & 3)*2, and the top vs bottom 4 scanlines
            # pick within the pair (py >> 2). Each nibble is a solid 4x4 block.
            seg = (row & 3) * 2
            for py in range(8):
                pat = vdp.vram[(pat_base + tile * 8 + seg + (py >> 2)) & 0x3FFF]
                lc = _color((pat >> 4) & 0x0F, bd)
                rc = _color(pat & 0x0F, bd)
                y = row * 8 + py
                bx = col * 8
                for px in range(4):
                    buf[y * _W + bx + px] = lc
                for px in range(4, 8):
                    buf[y * _W + bx + px] = rc


def _render_mc_per_third(vdp: VDP, buf: bytearray) -> None:
    """M2 + M3: multicolour whose pattern number is the name byte plus 256 per
    screen third, with the pattern address masked as in graphic 2 (R#4 bit 2
    the 8 KB half, bits 1-0 keep or merge the thirds). A real SONY HB-10
    shows this (MIXED3.BAS, 2026-12-06), as openMSX's MULTIQ
    mode does (TMS VDPs only)."""
    name_base = (vdp.regs[2] & 0x0F) << 10
    pat_base = (vdp.regs[4] & 0x04) << 11
    pat_mask = ((vdp.regs[4] & 0x03) << 11) | 0x7FF
    bd = _backdrop(vdp)

    for row in range(24):
        third = row >> 3
        seg = (row & 3) * 2
        for col in range(32):
            tile = vdp.vram[(name_base + row * 32 + col) & 0x3FFF]
            tile_offset = ((third << 8) | tile) * 8 + seg
            bx = col * 8
            for py in range(8):
                pat = vdp.vram[pat_base | ((tile_offset + (py >> 2)) & pat_mask)]
                lc = _color((pat >> 4) & 0x0F, bd)
                rc = _color(pat & 0x0F, bd)
                start = (row * 8 + py) * _W + bx
                for px in range(4):
                    buf[start + px] = lc
                for px in range(4, 8):
                    buf[start + px] = rc


# ---------------------------------------------------------------------------
# Sprite rendering — shared across G1, G2, MC
# ---------------------------------------------------------------------------

def _render_sprites(vdp: VDP, buf: bytearray, status: int) -> int:
    """Draw the sprite plane into buf; return `status` (S#0) with the 5S /
    sprite index / C bits this frame's sprites produce.

    5S and its number are written only while F and 5S are both clear (TI
    data manual Sec. 2.3.3; openMSX SpriteChecker; real SONY HB-10,
    SPR5S.BAS). While 5S stays clear, bits 4:0 hold the index
    where the scan stopped (the terminator, or 32), limited to 31. F here is
    the value before this frame's vblank: Machine.run_frame renders before
    VDP.begin_vblank() sets it."""
    r1 = vdp.regs[1]
    si = (r1 >> 1) & 1
    mag = r1 & 1
    pat_size = 16 if si else 8
    render_size = pat_size * (2 if mag else 1)

    sat_base = (vdp.regs[5] & 0x7F) << 7
    spt_base = (vdp.regs[6] & 0x07) << 11
    vram = vdp.vram

    line_count = [0] * _H
    # The 5S index is the overflowing sprite on the topmost overflowing line
    # (openMSX SpriteChecker; TI data manual), not the first in SAT order.
    fifth_line = _H
    # Two separate claim arrays: sprite_painted tracks z-order (only an
    # opaque colour claims a pixel, so a transparent higher-priority sprite
    # does not block a lower-priority one showing through); sprite_touched
    # tracks coincidence (any sprite's pattern bit, painted or not — a
    # colour-0 sprite still collides on real TMS9918A/TMS9129 hardware,
    # openMSX VDP.hh canSpriteColor0Collide(); TI TMS9918A data manual
    # Sec. 2.3.2: "Transparent colored sprites ... are also considered").
    sprite_painted = ZERO_BYTE * (_W * _H)
    sprite_touched = ZERO_BYTE * (_W * _H)
    coincidence = False
    allow_5s = (status & 0xC0) == 0
    stop = 32
    # Graphic 2 sprite copies (real SONY HB-10, SPRCLON2-5): with R#4 bits
    # 1-0 not 3, sprites 8-31 test Y on a line masked by R#4 (see
    # _g2_copy_eval_line). openMSX draws no copies.
    r4_keep = vdp.regs[4] & 0x03
    g2_copies = (
        (vdp.regs[0] & 0x02) != 0 and (r1 & 0x18) == 0 and r4_keep != 0x03
    )

    for i in range(32):
        y_byte = vram[(sat_base + i * 4) & 0x3FFF]
        if y_byte == 0xD0:
            stop = i
            break

        x_byte = vram[(sat_base + i * 4 + 1) & 0x3FFF]
        pat_idx = vram[(sat_base + i * 4 + 2) & 0x3FFF]
        attr = vram[(sat_base + i * 4 + 3) & 0x3FFF]
        color = attr & 0x0F
        if attr & 0x80:
            x_byte -= 32  # EC: shift 32px left; may go negative → clipped below

        y_top = (y_byte + 1) & 0xFF

        # Scan only the sprite's visible band [y_top, y_top+render_size); take the
        # wrapped band (increasing screen line) only when the & 0xFF row test
        # crosses 255. Per-sprite line order does not affect line_count / 5S /
        # coincidence, so this is equivalent to the old full [0, _H) scan.
        end = y_top + render_size
        lines: Iterable[int]
        masked = g2_copies and i >= 8
        copy_rows: dict[int, int] = {}
        if masked:
            # The copies can be anywhere on screen: look up the lines whose
            # tested line falls in the sprite's rows.
            copy_rows = _g2_copy_rows(y_byte, r4_keep, render_size)
            lines = sorted(copy_rows)
        elif end <= 256:
            lines = range(y_top, min(_H, end))
        else:
            lines = chain(range(0, min(_H, end - 256)), range(y_top, _H))

        for line in lines:
            if masked:
                sprite_row = copy_rows[line]
            else:
                sprite_row = (line - y_top) & 0xFF  # guaranteed < render_size

            if line_count[line] >= 4:  # TMS9918A: max 4 sprites per scanline
                if allow_5s and line < fifth_line:
                    status = (status & 0xA0) | 0x40 | (i & 0x1F)
                    fifth_line = line
                continue

            line_count[line] += 1

            src_row = sprite_row // 2 if mag else sprite_row
            pixels = _sprite_row_pixels(vdp, spt_base, pat_idx, si, src_row)
            scale = 2 if mag else 1
            row = line * _W

            if scale == 1:  # MAG=0 fast path: skip the range(1) magnification loop
                for bit_i, pixel in enumerate(pixels):
                    if pixel and _plot_sprite_pixel(
                        buf, sprite_painted, sprite_touched, row, x_byte + bit_i, color
                    ):
                        coincidence = True
            else:
                for bit_i, pixel in enumerate(pixels):
                    if not pixel:
                        continue
                    for s in range(scale):
                        if _plot_sprite_pixel(
                            buf, sprite_painted, sprite_touched, row,
                            x_byte + bit_i * scale + s, color,
                        ):
                            coincidence = True

    if coincidence:
        status |= 0x20
    if not (status & 0x40):
        status = (status & 0xE0) | min(stop, 31)
    return status


def _g2_copy_eval_line(line: int, keep: int) -> int:
    """A line a graphic 2 sprite 8-31 compares with its Y to show on display
    line `line`, when R#4 bits 1-0 are not 3: line - 1 (mod 256) with bits
    7-6 ANDed with `keep` (2 bits).

    The sprite pass tests two of them, keep = R#4 bits 1-0 OR the sprite's
    Y bits 7-6, then keep = R#4 bits 1-0 alone. A top-third sprite therefore
    repeats in a lower third whose R#4 bit is clear, is cut at line 64, and
    line 0 (line - 1 = 255) gives 63; a sprite at Y 255 shows its rows 1-31
    in the copies. Fitted to real SONY HB-10 results (extras/HB-10/
    SPRCLON2.BAS to SPRCLON5.BAS, 2026-12-11), not derived from the chip."""
    prev = (line - 1) & 0xFF
    return (prev & 0x3F) | (prev & ((keep & 0x03) << 6))


def _g2_copy_lines_by_eval(keep: int) -> list[list[int]]:
    """For each tested line value 0-255, the display lines whose
    _g2_copy_eval_line with `keep` gives it."""
    table: list[list[int]] = []
    for _ in range(256):
        table.append([])
    for line in range(_H):
        table[_g2_copy_eval_line(line, keep)].append(line)
    return table


# _g2_copy_lines_by_eval for keep 0-3, built once: the sprite pass looks up
# a sprite's rows instead of testing all 192 lines.
_G2_COPY_LINES: list[list[list[int]]] = [
    _g2_copy_lines_by_eval(0),
    _g2_copy_lines_by_eval(1),
    _g2_copy_lines_by_eval(2),
    _g2_copy_lines_by_eval(3),
]


def _g2_copy_rows(y_byte: int, r4_keep: int, size: int) -> dict[int, int]:
    """The display lines a graphic 2 sprite 8-31 at Y `y_byte` shows on
    when R#4 bits 1-0 (`r4_keep`) are not 3, each with its sprite row.

    Two tests (see _g2_copy_eval_line): keep = R#4 bits OR Y bits 7-6, then
    R#4 bits alone on the lines the first missed. A line has one tested
    line per keep, so each test gives it at most one row."""
    rows: dict[int, int] = {}
    first = _G2_COPY_LINES[r4_keep | (y_byte >> 6)]
    for row in range(size):
        for line in first[(y_byte + row) & 0xFF]:
            rows[line] = row
    second = _G2_COPY_LINES[r4_keep]
    for row in range(size):
        for line in second[(y_byte + row) & 0xFF]:
            if line not in rows:
                rows[line] = row
    return rows


def _plot_sprite_pixel(
    buf: bytearray, painted: bytearray, touched: bytearray, row: int, px: int, color: int
) -> bool:
    """Plot one sprite pixel at screen x `px` of the line starting at `row`.

    Off-screen x is clipped (no wrap). Returns True on coincidence (another
    sprite's pattern bit already touched this pixel). Only an opaque colour
    claims the pixel, so a transparent higher-priority sprite does not block
    a lower-priority one showing through. The V9938 counterpart is
    v9938_renderer._plot_mode1_row, which lets TP make colour 0 opaque.
    """
    if px < 0 or px >= _W:
        return False
    coord = row + px
    collided = bool(touched[coord])
    touched[coord] = 1
    if color and not painted[coord]:
        painted[coord] = 1
        buf[coord] = color
    return collided


def _sprite_row_pixels(
    vdp: VDP, spt_base: int, pat_idx: int, si: int, src_row: int
) -> bytes:
    vram = vdp.vram
    if si == 0:
        b = vram[(spt_base + pat_idx * 8 + src_row) & 0x3FFF]
        return _SPRITE_BITS[b]

    # TMS9918A 16x16 layout: base+0=upper-left, base+1=lower-left,
    #                          base+2=upper-right, base+3=lower-right
    base = pat_idx & 0xFC
    if src_row < 8:
        left = vram[(spt_base + base * 8 + src_row) & 0x3FFF]
        right = vram[(spt_base + (base + 2) * 8 + src_row) & 0x3FFF]
    else:
        r = src_row - 8
        left = vram[(spt_base + (base + 1) * 8 + r) & 0x3FFF]
        right = vram[(spt_base + (base + 3) * 8 + r) & 0x3FFF]

    return _SPRITE_BITS[left] + _SPRITE_BITS[right]
