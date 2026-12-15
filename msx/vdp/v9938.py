"""V9938 VDP for MSX2.

128 KB VRAM, 28 control registers, 16-colour programmable palette,
hardware command engine (full V9938 command set).
Ports 0x98–0x9B (the chip decodes two address bits, so a machine that decodes
the block more coarsely mirrors these four).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, TypedDict

from msx.boundary import (
    TRACE_DEBUG,
    TRACE_EVENT_VDP_MODE_REG,
    TRACE_EVENT_VDP_PORT9B,
    TRACE_EVENT_VDP_PORT99,
    TRACE_VDP,
)
from msx.clock import CoreClock
from msx.snapshot_schema import (
    SchemaError,
    check_bool,
    check_bytes,
    check_int,
    check_int_list,
    check_object,
)
from msx.vdp import v9938_renderer
from msx.vdp._geometry import CYCLES_PER_LINE, NTSC_LINES_PER_FRAME
from msx.vdp._v9938_defs import (
    _R0_M4,
    _R0_M5,
    _R0_MODE,
    _R1_M1,
    _R1_M2,
    _R1_MODE,
    _S0_5S,
    _S0_C,
    _S0_F,
    _S2_EO,
    _PaletteChange,
    _RegChange,
    display_height_of,
    display_width_of,
    is_planar,
    planar_addr,
)
from msx.vdp.vdp import FramebufferFormat, Rgb24RowCache

if TYPE_CHECKING:
    from msx.trace import TraceLog

_VRAM_SIZE = 131072  # 128 KB
_NUM_REGS = 28
# Implemented bits of control registers R#0-R#23 (V9938 data book register
# layouts show the rest as 0; same values as openMSX's V99x8 masks). Stored
# register values are ANDed with these. R#24-R#27 are not V9938 registers
# and are stored as written (0xFF).
_REG_VALUE_MASKS = (
    0x7E, 0x7F, 0x7F, 0xFF, 0x3F, 0xFF, 0x3F, 0xFF,
    0xFB, 0xBF, 0x07, 0x03, 0xFF, 0xFF, 0x07, 0x0F,
    0x0F, 0xBF, 0xFF, 0xFF, 0x3F, 0x3F, 0x3F, 0xFF,
    0xFF, 0xFF, 0xFF, 0xFF,
)


def _power_on_regs() -> list[int]:
    """Control registers at power-on: all 0 except the colour-burst presets
    R#21 = 0x3B and R#22 = 0x05 (V9938 data book, R#20-R#22)."""
    regs = [0] * _NUM_REGS
    regs[21] = 0x3B
    regs[22] = 0x05
    return regs


def _apply_log(src: int, dst: int, log_op: int, mask: int = 0xF) -> int:
    """Apply V9938 logical operation (LOG[2:0]) at pixel level.

    LOG codes (the host's names: host/trace.py VDP_LOGICAL_OP_NAMES): 0=IMP,
    1=AND, 2=OR, 3=XOR, 4=NOT.
    Codes 5-7 are undefined and perform no write at all; callers filter them
    out before reaching here (see _vram_pixel_write).
    """
    if log_op == 0:  # IMP
        return src
    if log_op == 1:  # AND
        return src & dst
    if log_op == 2:  # OR
        return src | dst
    if log_op == 3:  # XOR
        return src ^ dst
    return (~src) & mask  # 4 = NOT


# Screen-edge clipping (openMSX VDPCmdEngine.cc clipNX_* / clipNY_*). A command
# never runs past the left or right edge: the line ends there. With DIY set
# (upward) it never runs past the top either. An origin already past the right
# edge processes exactly one element per line.

def _is_command_mode(r0: int, r1: int) -> bool:
    """True when R#0 and R#1 select a mode the command engine runs in.

    Handbook Sec. 6.2: command actions are only defined in GRAPHIC 4-7. Every
    other mode is openMSX's scrMode -1, where a dispatch finishes immediately
    without touching VRAM. (The V9958 CMD bit, which enables commands in the
    non-bitmap modes, is out of scope for the V9938.) R#1 M1 or M2 makes any
    R#0 run outside GRAPHIC 4-7 (real HB-F1XD MIXED8.BAS, 2026-12-11).
    """
    if r1 & _R1_MODE:
        return False
    m3 = (r0 >> 1) & 1
    m4 = (r0 >> 2) & 1
    m5 = (r0 >> 3) & 1
    return bool(m5 or (m4 and m3))


def _clip_nx_dot(x: int, nx: int, dix: bool, dots_per_line: int) -> int:
    """Clip a dot-unit NX against the line edge, from a single X origin."""
    if x >= dots_per_line:
        return 1
    count = nx if nx else dots_per_line
    return min(count, x + 1) if dix else min(count, dots_per_line - x)


def _clip_nx_dot_pair(sx: int, dx: int, nx: int, dix: bool, dots_per_line: int) -> int:
    """Clip a dot-unit NX for a command with both a source and a destination X."""
    if sx >= dots_per_line or dx >= dots_per_line:
        return 1
    count = nx if nx else dots_per_line
    if dix:
        return min(count, min(sx, dx) + 1)
    return min(count, dots_per_line - max(sx, dx))


def _clip_nx_byte(x: int, nx: int, dix: bool, ppb: int, bpl: int) -> int:
    """Clip a byte-unit NX against the line edge, from a single X origin.

    NX is truncated to whole bytes first, as the byte-unit commands address
    VRAM a byte at a time.
    """
    col = x // ppb
    if col >= bpl:
        return 1
    count = nx // ppb
    if count == 0:
        count = bpl
    return min(count, col + 1) if dix else min(count, bpl - col)


def _clip_nx_byte_pair(sx: int, dx: int, nx: int, dix: bool, ppb: int, bpl: int) -> int:
    """Clip a byte-unit NX for a command with both a source and a destination X."""
    src_col = sx // ppb
    dst_col = dx // ppb
    if src_col >= bpl or dst_col >= bpl:
        return 1
    count = nx // ppb
    if count == 0:
        count = bpl
    if dix:
        return min(count, min(src_col, dst_col) + 1)
    return min(count, bpl - max(src_col, dst_col))


def _clip_ny(y: int, ny: int, diy: bool) -> int:
    """Clip NY against the top border (NY = 0 means 1024 lines)."""
    count = ny if ny else 1024
    return min(count, y + 1) if diy else count


def _clip_ny_pair(sy: int, dy: int, ny: int, diy: bool) -> int:
    """Clip NY for a command with both a source and a destination Y."""
    count = ny if ny else 1024
    return min(count, min(sy, dy) + 1) if diy else count


# S#0 at power-on and reset: F, 5S and C clear, sprite number 31.
_S0_POWER_ON = 0x1F

# Low-byte index in cmd_regs of each 9/10-bit coordinate register pair.
_REG_SX = 0  # R#32/R#33
_REG_SY = 2  # R#34/R#35
_REG_DX = 4  # R#36/R#37
_REG_DY = 6  # R#38/R#39
_REG_NX = 8  # R#40/R#41
_REG_NY = 10  # R#42/R#43
# The last register a running followed command takes (R#32-R#43,
# _follow_steer).
_R_NY_HI = 33 + _REG_NY  # R#43


# V9938 power-on default palette (the MSX2 standard palette), 9-bit packed as
# (R<<6)|(G<<3)|B. These are the real hardware reset values — matching openMSX's
# V9938_PALETTE (V9938 data book p.6) — NOT the TMS9918A approximations, so MSX2
# titles that rely on the default palette show their intended colours.
_MSX2_DEFAULT_PALETTE: tuple[int, ...] = (
    0b000_000_000,  # 0  transparent → black   R0 G0 B0
    0b000_000_000,  # 1  black                  R0 G0 B0
    0b001_110_001,  # 2  medium green           R1 G6 B1
    0b011_111_011,  # 3  light green            R3 G7 B3
    0b001_001_111,  # 4  dark blue              R1 G1 B7
    0b010_011_111,  # 5  light blue             R2 G3 B7
    0b101_001_001,  # 6  dark red               R5 G1 B1
    0b010_110_111,  # 7  cyan                   R2 G6 B7
    0b111_001_001,  # 8  medium red             R7 G1 B1
    0b111_011_011,  # 9  light red              R7 G3 B3
    0b110_110_001,  # 10 dark yellow            R6 G6 B1
    0b110_110_100,  # 11 light yellow           R6 G6 B4
    0b001_100_001,  # 12 dark green             R1 G4 B1
    0b110_010_101,  # 13 magenta                R6 G2 B5
    0b101_101_101,  # 14 gray                   R5 G5 B5
    0b111_111_111,  # 15 white                  R7 G7 B7
)

# Command codes in R46 upper nibble
_CMD_ABRT = 0x0
_CMD_POINT = 0x4
_CMD_PSET = 0x5
_CMD_SRCH = 0x6
_CMD_LINE = 0x7
_CMD_LMMV = 0x8
_CMD_LMMM = 0x9
_CMD_LMCM = 0xA
_CMD_LMMC = 0xB
_CMD_HMMV = 0xC
_CMD_HMMM = 0xD
_CMD_YMMM = 0xE
_CMD_HMMC = 0xF

# S2 status bits
_S2_CE = 0x01  # S#2 bit 0: command executing (bit 1, EO, is in msx/vdp/_v9938_defs.py)
_S2_BD = 0x10  # border/colour detected (SRCH result)
_S2_TR = 0x80  # transfer ready (CPU may send next byte)

# Line-interrupt (horizontal scanline) bits
_R0_IE1 = 0x10  # R#0 bit4: horizontal (line) interrupt enable
_R0_IE2 = 0x20  # R#0 bit5: light-pen interrupt enable (a level on its own)
_S1_FH = 0x01   # S#1 bit0: horizontal-scanline interrupt flag (line match)
# S#1 bit 6 (LPS, light-pen switch input) reads 1 with no light pen or mouse
# (real SONY HB-F1XD, STATHI.BAS 2026-11-25; openMSX reads 0). A read constant,
# not stored in _status1.
_S1_LPS = 0x40
# S#1 bit 7 (FL) and the R#8 bits that drive it with nothing connected:
# FL reads 1 while LP or MS is 1; LP also latches it in _status1 until an
# S#1 read with LP 0 (real SONY HB-F1XD, S1LPMS.BAS-S1LPMS3.BAS).
_S1_FL = 0x80
_R8_LP = 0x40
_R8_MS = 0x80

# ARG register (R#45) bit assignments
_ARG_MAJ = 0x01  # LINE: major axis (0=X, 1=Y)
_ARG_EQ = 0x02   # SRCH: 0=stop on equal, 1=stop on not-equal
_ARG_DIX = 0x04  # X direction (0=right, 1=left)
_ARG_DIY = 0x08  # Y direction (0=down, 1=up)
# Expansion-VRAM select. This machine has 128 KB and no expansion RAM. In
# GRAPHIC 4-7 a source marked MXS reads every byte as _EXT_RAM_READ (dots
# taken from it as from a VRAM byte); outside GRAPHIC 4-7 it reads all ones
# (a dot 0xFF masked to its width, a byte 0xFF). A destination marked MXD
# swallows the write (openMSX: doPoint/doPset are gated on hasExtendedVRAM,
# false for 128 KB).
_ARG_MXS = 0x10  # source in expansion RAM
_ARG_MXD = 0x20  # destination in expansion RAM
# The byte an MXS read of the absent expansion RAM gives in GRAPHIC 4-7. A
# real SONY HB-F1XD (CMDMXS2.BAS, 2026-12-14, SCREEN 5) read mostly 0xD9
# for HMMM, YMMM and LMMM, with some 0x00, 0x0F and 0x50 at no fixed place;
# this fixed value is the common one.
_EXT_RAM_READ = 0xD9

# TR re-assert delay after each HMMC/LMMC byte (calibrated from an openMSX log).
_TR_REASSERT_CYCLES: int = 8
# Line kinds for the CE duration, set at each line start (begin_scanline).
_COST_BLANK = 0          # border, vertical blanking, or the display off (R#1 BL = 0)
_COST_SPRITES_OFF = 1    # active line, R#8 SPD = 1
_COST_SPRITES_ON = 2     # active line, sprites enabled
# CE duration of a timed block command: lines x (units x U + L) // 16
# T-states, with (U, L) the unit and line costs in 1/16 T-state. A unit is a
# byte for HMMV/HMMM/YMMM and a dot for LMMV/LMMM in GRAPHIC 4-7, and a dot
# of NX for every command outside GRAPHIC 4-7. A table holds one (U, L) pair
# per line kind (blank, sprites off, sprites on).
_CostTable = tuple[tuple[int, int], tuple[int, int], tuple[int, int]]
# GRAPHIC 4-7, fitted to a real SONY HB-F1XD. L comes from CMDTIME5
# (2026-12-08: NX 2 and 16 on lines of each kind); U keeps the full-page
# time of CMDTIME2/CMDTIME3 (2026-11-11/12: 20 full-page SCREEN 5 commands).
# The sprite count does not change the time, only SPD.
_HMMV_COST16: _CostTable = ((129, 167), (169, 161), (176, 177))
_HMMM_COST16: _CostTable = ((245, 172), (262, 162), (364, 192))
_YMMM_COST16: _CostTable = ((174, 181), (184, 248), (333, 125))
_LMMV_COST16: _CostTable = ((260, 182), (331, 127), (367, 276))
_LMMM_COST16: _CostTable = ((346, 151), (355, 166), (524, 264))
# Outside GRAPHIC 4-7 the line kind does not change the time (real HB-F1XD
# CMDTIME4-6, 2026-12-08: the same with the display on and off; openMSX
# also picks its access slots there from the mode alone). Least-squares fit
# over CMDTIME4-6; a negative L is a fitted constant (units >= 1, so a line
# total stays positive). Character modes: GRAPHIC 1-3 and MULTICOLOUR.
_HMMV_CHAR_COST16: _CostTable = ((174, 1), (174, 1), (174, 1))
_HMMM_CHAR_COST16: _CostTable = ((359, -110), (359, -110), (359, -110))
_YMMM_CHAR_COST16: _CostTable = ((336, 62), (336, 62), (336, 62))
_LMMV_CHAR_COST16: _CostTable = ((367, 264), (367, 264), (367, 264))
_LMMM_CHAR_COST16: _CostTable = ((519, 291), (519, 291), (519, 291))
# Text modes: TEXT 1 and TEXT 2.
_HMMV_TEXT_COST16: _CostTable = ((215, -22), (215, -22), (215, -22))
_HMMM_TEXT_COST16: _CostTable = ((453, -294), (453, -294), (453, -294))
_YMMM_TEXT_COST16: _CostTable = ((368, 182), (368, 182), (368, 182))
_LMMV_TEXT_COST16: _CostTable = ((449, 312), (449, 312), (449, 312))
_LMMM_TEXT_COST16: _CostTable = ((603, 254), (603, 254), (603, 254))
# Untimed commands: every line total is the units, so a rescale is a no-op.
_NO_COST16: _CostTable = ((1, 0), (1, 0), (1, 0))
_DotCostTable = tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]
# LINE and SRCH in GRAPHIC 4-7: CE time = (dots x U + minor steps x M + L)
# // 16 T-states, (U, M, L) in 1/16 T-state per line kind (blank, sprites
# off, sprites on). Least-squares fit to a real SONY HB-F1XD (CMDTIME8,
# 2026-12-11: SCREEN 5 and 8 give the same counts). Sprites-off lines are
# not measured and take the sprites-on costs. SRCH has no minor steps.
_LINE_COST16: _DotCostTable = ((305, 85, 278), (365, 178, 308), (365, 178, 308))
_SRCH_COST16: _DotCostTable = ((237, 0, 103), (332, 0, 321), (332, 0, 321))
# Bytes per line in GRAPHIC 4 (256 dots, 2 dots per byte).
_G4_LINE_BYTES = 128
# Which table set a command was timed with (_cmd_cost_set, saved).
_COST_SET_BITMAP = 0
_COST_SET_CHAR = 1
_COST_SET_TEXT = 2


def _cost16_of(cmd: int, cost_set: int) -> _CostTable:
    """The cost table of a timed block command for a table set."""
    if cost_set == _COST_SET_CHAR:
        if cmd == _CMD_HMMV:
            return _HMMV_CHAR_COST16
        if cmd == _CMD_HMMM:
            return _HMMM_CHAR_COST16
        if cmd == _CMD_YMMM:
            return _YMMM_CHAR_COST16
        if cmd == _CMD_LMMV:
            return _LMMV_CHAR_COST16
        if cmd == _CMD_LMMM:
            return _LMMM_CHAR_COST16
        return _NO_COST16
    if cost_set == _COST_SET_TEXT:
        if cmd == _CMD_HMMV:
            return _HMMV_TEXT_COST16
        if cmd == _CMD_HMMM:
            return _HMMM_TEXT_COST16
        if cmd == _CMD_YMMM:
            return _YMMM_TEXT_COST16
        if cmd == _CMD_LMMV:
            return _LMMV_TEXT_COST16
        if cmd == _CMD_LMMM:
            return _LMMM_TEXT_COST16
        return _NO_COST16
    if cmd == _CMD_HMMV:
        return _HMMV_COST16
    if cmd == _CMD_HMMM:
        return _HMMM_COST16
    if cmd == _CMD_YMMM:
        return _YMMM_COST16
    if cmd == _CMD_LMMV:
        return _LMMV_COST16
    if cmd == _CMD_LMMM:
        return _LMMM_COST16
    return _NO_COST16


def _is_text_speed(r1: int) -> bool:
    """Outside GRAPHIC 4-7, whether commands run at the text-mode speed: R#1
    M1 set and M2 clear (TEXT 1, TEXT 2; the hr_start rule). M1 with M2, an
    undefined mix, takes the character-mode speed (not measured)."""
    return bool(r1 & _R1_M1) and not (r1 & _R1_M2)


def _non_bitmap_cost_set(r1: int) -> int:
    """The table set outside GRAPHIC 4-7: text at the text-mode speed
    (_is_text_speed), character otherwise."""
    if _is_text_speed(r1):
        return _COST_SET_TEXT
    return _COST_SET_CHAR

# HMMV outside GRAPHIC 4-7 writes one byte per line, at (Y * 128) | 0xFF
# (real SONY HB-F1XD, 2026-11-12: Y 0-1023, DX and NX have no effect).
_NON_BITMAP_LINE_BYTES: int = 128
_NON_BITMAP_LINE_OFFSET: int = 0xFF
# Dots per line that a timed block command clips NX to outside GRAPHIC 4-7,
# as in GRAPHIC 7 (real HB-F1XD CMDTIME4: NX 256 runs 256 units per line).
_NON_BITMAP_DOTS: int = 256


def _non_bitmap_hmmc_bytes(dx: int, nx: int, dix: bool) -> int:
    """The bytes an HMMC writes to each line byte outside GRAPHIC 4-7:
    NX - 1 (NX clipped as LMMV's), at least 1, the first from CLR (real
    SONY HB-F1XD CMDSCAN12: NX 1-2 one byte, 3 two, 4 three, 6 five, 8
    seven; CMDSCAN11 NX 4 three)."""
    return max(1, _clip_nx_dot(dx, nx, dix, _NON_BITMAP_DOTS) - 1)


def _non_bitmap_line_addr(y: int) -> int:
    """The VRAM byte that command line y selects outside GRAPHIC 4-7.

    A real SONY HB-F1XD (CMDSCAN2-5) uses (Y * 128) | 0xFF, so lines Y and
    Y + 1 (Y even) share a byte, and Y runs to 1023.
    """
    return ((y * _NON_BITMAP_LINE_BYTES) | _NON_BITMAP_LINE_OFFSET) & 0x1FFFF

# An HMMV, LMMV, HMMM, LMMM or YMMM dispatched in GRAPHIC 4-7 is a
# followed command (V9938._follow_*): it writes its VRAM at dispatch, keeps
# a copy of the VRAM pages it reaches, and is redrawn from that copy when a
# register write or a mode switch changes what it has not reached yet.
#
# Register writes (real SONY HB-F1XD CMDREG2 case N and CMDREG3,
# 2026-12-11 and 2026-12-14; openMSX reads these registers as it runs):
# from the unit reached, NY sets the lines left from the line in progress,
# DY and SY move the rest of that line and the later lines, and DX, SX and
# NX shape the lines after it (V9938._follow_steer).
#
# Mode switches, only for an HMMV, LMMV or HMMM dispatched in GRAPHIC 4 or 5
# (128-byte lines; real HB-F1XD CMDG1B-CMDG1F, 2026-12-07 to 2026-12-11):
# outside GRAPHIC 4-7 each line's writes go to ((Y >> 1) << 8) | L, L the
# low address byte of the last write before the switch, and the time is
# that of the command dispatched there (the character or text costs for NX
# dots per line). Back in a bitmap mode it writes bitmap units again at the
# bitmap costs.
_FOLLOW_LINE_BYTES: int = 128
# Rules of a followed command's segments (V9938._follow_seg_rule).
_SEG_BITMAP: int = 0  # bitmap units
_SEG_LINE_PAIR: int = 1  # ((Y >> 1) << 8) | L
# Lines a followed command can reach. Each NY write can add up to 1024
# lines from the line in progress; past this bound the lines are cut
# (_follow_replan), so unit counts stay within 32 bits.
_FOLLOW_MAX_ROWS: int = 0xFFFF
# The undo copy keeps 256-byte VRAM pages (V9938._follow_save_pages).
_FOLLOW_PAGES: int = _VRAM_SIZE >> 8


@dataclass(kw_only=True)
class _BlockFollow:
    """A followed block command (see _FOLLOW_LINE_BYTES): its fixed
    operands and its pieces. Its unit is a byte (HMMV, HMMM, YMMM) or a dot
    (LMMV, LMMM).

    A piece is a run of units with one geometry, in parallel lists. It
    starts at unit p_start, at column p_skip of line p_line (lines count
    from 0 at dispatch). Each of its lines has p_cols units from X p_col
    (dot X, or byte column for the byte commands) in the DIX direction.
    p_dy, p_sy and p_ny are the live DY, SY and NY of its first line, and
    p_sx the source X (dots) of its lines (HMMM, LMMM). A piece ends where
    the next one starts. A piece that starts mid-line (p_skip > 0) has the
    width of the one before. Starts rise strictly from 0.
    PORT-NOTE: the piece lists grow on register writes (at most two pieces
    a write); a native core needs growable arrays.
    """

    cmd: int = 0  # _CMD_HMMV/LMMV/HMMM/LMMM/YMMM; 0 when none
    ppb: int = 2  # dots per byte at dispatch: 1, 2 or 4
    bpl: int = _FOLLOW_LINE_BYTES  # bytes per line at dispatch: 128 or 256
    planar: bool = False  # GRAPHIC 6/7 planar addresses (is_planar at dispatch)
    mode: bool = False  # follows mode switches (dispatched in GRAPHIC 4 or 5)
    xs: int = 1  # column step: 1, or -1 with DIX
    ys: int = 1  # line step: 1, or -1 with DIY
    clr: int = 0  # HMMV fill byte, or LMMV colour (masked to the dot width)
    log: int = 0  # LMMV and LMMM logical operation (R#46 bits 3-0)
    rows: int = 0  # lines in all, 1 to _FOLLOW_MAX_ROWS
    # True after a register write: the written registers hold their live
    # values until the command ends (_follow_end_write_back).
    steered: bool = False
    p_start: list[int] = field(default_factory=list)
    p_skip: list[int] = field(default_factory=list)
    p_line: list[int] = field(default_factory=list)
    p_col: list[int] = field(default_factory=list)
    p_cols: list[int] = field(default_factory=list)
    p_sx: list[int] = field(default_factory=list)
    p_dy: list[int] = field(default_factory=list)
    p_sy: list[int] = field(default_factory=list)
    p_ny: list[int] = field(default_factory=list)


def _clone_follow(follow: _BlockFollow) -> _BlockFollow:
    """A copy of `follow` with its own piece lists."""
    return replace(
        follow, p_start=list(follow.p_start), p_skip=list(follow.p_skip),
        p_line=list(follow.p_line), p_col=list(follow.p_col),
        p_cols=list(follow.p_cols), p_sx=list(follow.p_sx),
        p_dy=list(follow.p_dy), p_sy=list(follow.p_sy), p_ny=list(follow.p_ny))


def _merge_reg10(live: int, index: int, value: int) -> int:
    """A 10-bit register pair after a write of `value` to R#`index`: an
    even register replaces bits 7-0, an odd one bits 9-8."""
    if index & 1:
        return (live & 0xFF) | ((value & 0x03) << 8)
    return (live & 0x300) | value

# A LINE dispatched in GRAPHIC 4-7 is followed too (_LineFollow): an NX or
# NY write while CE is 1 redraws it from the dot reached (_line_steer).
# PORT-NOTE: a LINE stops after _LINE_MAX_DOTS dots. Without a write it
#   draws at most NX + 1 = 1024; after an NX write below the steps done, a
#   LINE along Y can run on until X leaves the line (openMSX: no bound; not
#   measured), so the cap keeps the walk and the saved counts bounded.
_LINE_MAX_DOTS: int = 1024
_R_LINE_NX_LO: int = 32 + _REG_NX  # R#40, the first register a LINE takes
_R_LINE_NY_LO: int = 32 + _REG_NY  # R#42


@dataclass
class _LineFollow:
    """A LINE that takes NX and NY writes while it runs: its start (the
    registers at dispatch, the colour masked to the dot) and the writes
    taken, each at the dot index from which it applies (w_dot rising, w_reg
    R#40-R#43). The path is always walked again from the start
    (V9938._line_walk), so no per-dot state is kept.
    PORT-NOTE: the write lists grow on R#40-R#43 writes (at most one per
      dot in practice); a native core needs growable arrays."""

    dx: int = 0
    dy: int = 0
    nx: int = 0
    ny: int = 0
    colour: int = 0
    log: int = 0
    arg: int = 0
    sw: int = 256  # dots per line: the X edge test (x & sw)
    planar: bool = False
    w_dot: list[int] = field(default_factory=list)
    w_reg: list[int] = field(default_factory=list)
    w_value: list[int] = field(default_factory=list)


# Display-relevant registers tracked in _reg_write_log for banded rendering.
# Command-engine registers (R#32-R#46) and SAT registers are excluded. R#18 is
# tracked so a mid-frame display-adjust change (per-region dot scroll, e.g. a
# split screen that dot-scrolls only its lower half) shifts the correct bands.
_DISPLAY_REGS: frozenset[int] = frozenset(
    {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 18, 19, 23}
)

# One R#13 time unit, in frames (V9938 data book: 166.9 ms at NTSC = 10 fields).
_BLINK_FRAMES_PER_UNIT = 10

# S#2 status bits
_S2_HR = 0x20  # horizontal retrace (set during horizontal blanking)
_S2_VR = 0x40  # vertical retrace (set during vertical blanking)
_S2_RESERVED = 0x0C  # bits 2,3 read as 1 on the V9938 (matches openMSX reset 0x0C)

# Horizontal-retrace timing: the line cycle (T-states since begin_scanline) at
# which HR rises. HR then reads 1 until the line ends. The line match (FH,
# hscan) happens at the same point. HR lasts 404 of the 1368 VDP ticks of a
# line in the text modes and 312 in the others (openMSX getHR; real SONY
# HB-F1XD HRSYNC/HRSYNC2 2026-11-25: about 68 T in SCREEN 0, FH at about the
# HR rise; the graphics-mode length is not measured).
_HR_START_TEXT: int = CYCLES_PER_LINE * (1368 - 404) // 1368  # 160
_HR_START_GFX: int = CYCLES_PER_LINE * (1368 - 312) // 1368  # 176

# The scan position an S#5 read takes (openspec vdp-sprites "An S#5 read
# takes the scan position"): VDP ticks per T-state, the tick of dot 0 (the
# 256 dots end at the graphics HR start, 1056 ticks) and ticks per dot. The
# biases are those of a collision position (v9938_renderer
# _COLLISION_X_OFFSET / _COLLISION_Y_OFFSET). The X is not measured.
_SCAN_TICKS_PER_CYCLE: int = 1368 // CYCLES_PER_LINE  # 6
_SCAN_DOT0_TICK: int = 32
_SCAN_TICKS_PER_DOT: int = 4
_SCAN_X_BIAS: int = 12
_SCAN_Y_BIAS: int = 8


class V9938FollowState(TypedDict):
    """Save-state schema of a followed block command (V9938._follow_*):
    the _BlockFollow fields, the copied VRAM pages (`pages`, rising, and
    `copy`, 256 bytes each) and the mode-switch segments. `active` False
    with the other fields at their defaults when no command is followed."""

    active: bool
    cmd: int
    ppb: int
    bpl: int
    planar: bool
    mode: bool
    xs: int
    ys: int
    clr: int
    log: int
    rows: int
    steered: bool
    p_start: list[int]
    p_skip: list[int]
    p_line: list[int]
    p_col: list[int]
    p_cols: list[int]
    p_sx: list[int]
    p_dy: list[int]
    p_sy: list[int]
    p_ny: list[int]
    pages: list[int]
    copy: bytearray
    seg_start: list[int]
    seg_rule: list[int]
    seg_low: list[int]


class V9938LineFollowState(TypedDict):
    """Save-state schema of a followed LINE (V9938._line_follow): the
    _LineFollow fields and the copied VRAM pages (`pages`, rising, and
    `copy`, 256 bytes each). `active` False with the other fields at their
    defaults when no LINE is followed."""

    active: bool
    dx: int
    dy: int
    nx: int
    ny: int
    colour: int
    log: int
    arg: int
    sw: int
    planar: bool
    w_dot: list[int]
    w_reg: list[int]
    w_value: list[int]
    pages: list[int]
    copy: bytearray


class V9938CmdEngineState(TypedDict):
    """The command engine's progress beyond the command registers (R#32-R#46),
    S#2 and the timed-command countdown; part of V9938State."""

    active: bool
    transfer: bool
    non_bitmap: bool
    code: int
    log: int
    sx: int
    sy: int
    dx: int
    dy: int
    nx: int
    ny: int
    x: int
    y: int
    bpl: int
    ppb: int
    bpp: int
    tr_delay: int
    follow: V9938FollowState
    line: V9938LineFollowState
    line_units: int
    cost_set: int
    minor_steps: int
    prev_dx: int
    prev_dy: int


class V9938State(TypedDict):
    """Save-state schema for V9938.snapshot_state()/restore_state(): every
    V9938-only field. VRAM, R#0-R#27, S#0, the VRAM address and read-ahead
    buffer are shared with the TMS9918A and saved by msx/state.py through the
    common VdpDevice fields. The port latch (`first_byte` and both pending
    flags) is complete here; the common `vdp.latch` is only its port-0x99
    view, and msx/state.py checks the two agree."""

    palette: list[int]
    cmd_regs: list[int]
    status1: int
    status2: int
    status8: int
    status9: int
    cmd_remaining: int
    cmd_engine: V9938CmdEngineState
    collision_x: int
    collision_y: int
    first_byte: int
    control_pending: bool
    palette_pending: bool
    blink_state: bool
    blink_count: int
    sprite_check_line: int
    scan_pending: bool
    scan_x: int
    scan_y: int


# The timed-command countdowns are i32 in a port; a saved value must fit.
_I32_MIN: int = -(1 << 31)
_I32_MAX: int = (1 << 31) - 1

# PORT-NOTE: the key sets are read from the TypedDicts at import time, so they
#   cannot drift from the schema.
# Rust equivalent: serde `#[serde(deny_unknown_fields)]` on the struct.
# C++ equivalent: a hand-written constexpr array of key names per struct.
# Kept as-is here because: Python-only mechanism with no runtime cost; mypy
#   ties parse_v9938_state's literals to the same TypedDicts.
_STATE_KEYS: frozenset[str] = frozenset(V9938State.__annotations__)
_CMD_ENGINE_KEYS: frozenset[str] = frozenset(V9938CmdEngineState.__annotations__)
_FOLLOW_KEYS: frozenset[str] = frozenset(V9938FollowState.__annotations__)
_LINE_FOLLOW_KEYS: frozenset[str] = frozenset(V9938LineFollowState.__annotations__)


def _state_int(state: dict[str, object], label: str, key: str, lo: int, hi: int) -> int:
    return check_int(state[key], f"{label}.{key}", lo, hi)


def _state_bool(state: dict[str, object], label: str, key: str) -> bool:
    return check_bool(state[key], f"{label}.{key}")


def _state_int_list(
    state: dict[str, object], label: str, key: str, length: int, lo: int, hi: int
) -> list[int]:
    return check_int_list(state[key], f"{label}.{key}", length, lo, hi)


def _state_var_int_list(
    state: dict[str, object], label: str, key: str, lo: int, hi: int
) -> list[int]:
    """An int list of any length (0 allowed)."""
    value = state[key]
    if not isinstance(value, list):
        raise SchemaError(f"{label}.{key} must be a list of ints")
    return check_int_list(value, f"{label}.{key}", len(value), lo, hi)


def _parse_follow(obj: object, label: str) -> V9938FollowState:
    """Validate the followed-command state (`cmd_engine.follow`) field by
    field."""
    follow = check_object(obj, label, _FOLLOW_KEYS)
    max_units = 0x200 * _FOLLOW_MAX_ROWS
    return {
        "active": _state_bool(follow, label, "active"),
        "cmd": _state_int(follow, label, "cmd", 0, 0x0F),
        "ppb": _state_int(follow, label, "ppb", 1, 4),
        "bpl": _state_int(follow, label, "bpl", 1, 256),
        "planar": _state_bool(follow, label, "planar"),
        "mode": _state_bool(follow, label, "mode"),
        "xs": _state_int(follow, label, "xs", -1, 1),
        "ys": _state_int(follow, label, "ys", -1, 1),
        "clr": _state_int(follow, label, "clr", 0, 0xFF),
        "log": _state_int(follow, label, "log", 0, 0x0F),
        "rows": _state_int(follow, label, "rows", 0, _FOLLOW_MAX_ROWS),
        "steered": _state_bool(follow, label, "steered"),
        "p_start": _state_var_int_list(follow, label, "p_start", 0, max_units),
        "p_skip": _state_var_int_list(follow, label, "p_skip", 0, 0x1FF),
        "p_line": _state_var_int_list(follow, label, "p_line", 0, _FOLLOW_MAX_ROWS),
        "p_col": _state_var_int_list(follow, label, "p_col", 0, 0x1FF),
        "p_cols": _state_var_int_list(follow, label, "p_cols", 0, 0x200),
        "p_sx": _state_var_int_list(follow, label, "p_sx", 0, 0x1FF),
        "p_dy": _state_var_int_list(follow, label, "p_dy", 0, 0x3FF),
        "p_sy": _state_var_int_list(follow, label, "p_sy", 0, 0x3FF),
        "p_ny": _state_var_int_list(follow, label, "p_ny", 0, 0x3FF),
        "pages": _state_var_int_list(follow, label, "pages", 0, _FOLLOW_PAGES - 1),
        "copy": check_bytes(follow["copy"], f"{label}.copy", max_length=_VRAM_SIZE),
        "seg_start": _state_var_int_list(follow, label, "seg_start", 0, max_units),
        "seg_rule": _state_var_int_list(follow, label, "seg_rule", 0, 1),
        "seg_low": _state_var_int_list(follow, label, "seg_low", 0, 0xFF),
    }


def _follow_line_units(cmd: int, cols: int, ppb: int, cost_set: int) -> int:
    """The line units a followed command is timed with under a cost set:
    its units per line in a bitmap mode, else its NX in dots (LMMV's unit
    is a dot already). Used at run time (_follow_mode) and by the
    save-state check, so the two cannot disagree."""
    if cost_set == _COST_SET_BITMAP or cmd == _CMD_LMMV:
        return cols
    return cols * ppb


def _follow_total_units(follow: V9938FollowState) -> int:
    """The units of a saved followed command (V9938._follow_total)."""
    last = len(follow["p_start"]) - 1
    return (follow["p_start"][last] - follow["p_skip"][last]
            + (follow["rows"] - follow["p_line"][last]) * follow["p_cols"][last])


_FOLLOW_DEFAULTS: V9938FollowState = {
    "active": False, "cmd": 0, "ppb": 2, "bpl": _FOLLOW_LINE_BYTES,
    "planar": False, "mode": False, "xs": 1, "ys": 1, "clr": 0, "log": 0,
    "rows": 0, "steered": False, "p_start": [], "p_skip": [], "p_line": [],
    "p_col": [], "p_cols": [], "p_sx": [], "p_dy": [], "p_sy": [], "p_ny": [],
    "pages": [], "copy": bytearray(), "seg_start": [], "seg_rule": [],
    "seg_low": [],
}


def _check_follow(engine: V9938CmdEngineState, label: str) -> None:
    """Reject a followed-command state the engine cannot make: one that is
    off but not at its defaults, or one whose command, geometry, pieces,
    pages, segments or time units do not fit (_start_follow,
    _follow_replan, _add_follow_seg)."""
    follow = engine["follow"]
    if not follow["active"]:
        if follow != _FOLLOW_DEFAULTS:
            raise SchemaError(f"{label}: an inactive follow must hold the defaults")
        return
    cmd = follow["cmd"]
    if cmd not in (_CMD_HMMV, _CMD_LMMV, _CMD_HMMM, _CMD_LMMM, _CMD_YMMM):
        raise SchemaError(f"{label}.cmd: {cmd} is not HMMV, LMMV, HMMM, LMMM or YMMM")
    if not engine["active"] or engine["code"] != cmd:
        raise SchemaError(f"{label}.active: the followed command is not running")
    if follow["xs"] not in (-1, 1) or follow["ys"] not in (-1, 1):
        raise SchemaError(f"{label}.xs/ys must be 1 or -1")
    bpl = follow["bpl"]
    ppb = follow["ppb"]
    if (bpl, ppb) not in ((128, 2), (128, 4), (256, 1), (256, 2)):
        raise SchemaError(f"{label}.bpl/ppb: {bpl}/{ppb} is not a GRAPHIC 4-7 geometry")
    if follow["planar"] and bpl != 256:
        raise SchemaError(f"{label}.planar needs 256-byte lines")
    if follow["mode"] and (bpl != _FOLLOW_LINE_BYTES or cmd in (_CMD_LMMM, _CMD_YMMM)):
        raise SchemaError(f"{label}.mode: only HMMV, LMMV and HMMM in GRAPHIC 4 or 5")
    _check_follow_pieces(follow, label)
    pages = follow["pages"]
    for k in range(1, len(pages)):
        if pages[k] <= pages[k - 1]:
            raise SchemaError(f"{label}.pages[{k}] must rise")
    if len(follow["copy"]) != len(pages) << 8:
        raise SchemaError(f"{label}.copy must hold 256 bytes per page")
    _check_follow_segments(follow, label)
    if not follow["mode"] and engine["cost_set"] != _COST_SET_BITMAP:
        raise SchemaError(f"{label}: a command without mode switches keeps bitmap costs")
    last = len(follow["p_cols"]) - 1
    units = _follow_line_units(cmd, follow["p_cols"][last], ppb, engine["cost_set"])
    if engine["line_units"] != units:
        raise SchemaError(f"{label}: cmd_engine.line_units does not fit the cost set")


def _check_follow_pieces(follow: V9938FollowState, label: str) -> None:
    """Reject piece lists that _start_follow and _follow_replan cannot
    make: one entry per piece in each list, the first piece at unit 0 of
    line 0, starts that rise and match the lines and widths before them, a
    mid-line piece as wide as the one before, and lines in the last one."""
    starts = follow["p_start"]
    count = len(starts)
    for values in (follow["p_skip"], follow["p_line"], follow["p_col"], follow["p_cols"],
                   follow["p_sx"], follow["p_dy"], follow["p_sy"], follow["p_ny"]):
        if len(values) != count:
            raise SchemaError(f"{label}.p_*: the piece lists need one entry per piece")
    if count == 0:
        raise SchemaError(f"{label}.p_start: a followed command has a piece")
    skips = follow["p_skip"]
    lines = follow["p_line"]
    widths = follow["p_cols"]
    max_cols = follow["bpl"]
    if follow["cmd"] in (_CMD_LMMV, _CMD_LMMM):
        max_cols *= follow["ppb"]
    if starts[0] != 0 or skips[0] != 0 or lines[0] != 0:
        raise SchemaError(f"{label}.p_start: the first piece starts at unit 0 of line 0")
    for k in range(count):
        if not 1 <= widths[k] <= max_cols or skips[k] >= widths[k]:
            raise SchemaError(f"{label}.p_cols[{k}]/p_skip[{k}] do not fit a line")
        if k == 0:
            continue
        expected = (starts[k - 1] - skips[k - 1]
                    + (lines[k] - lines[k - 1]) * widths[k - 1] + skips[k])
        if lines[k] < lines[k - 1] or starts[k] <= starts[k - 1] or starts[k] != expected:
            raise SchemaError(f"{label}.p_start[{k}] does not follow the pieces before")
        if skips[k] and widths[k] != widths[k - 1]:
            raise SchemaError(f"{label}.p_cols[{k}]: a mid-line piece keeps the width")
    if follow["rows"] <= lines[count - 1]:
        raise SchemaError(f"{label}.rows: the last piece has no line")


def _check_follow_segments(follow: V9938FollowState, label: str) -> None:
    """Reject segment lists that _add_follow_seg cannot make: one entry per
    segment in each list, starts rising from unit 0 within the units, a
    low byte of 0 for a bitmap segment, and no line-pair segment for a
    command that does not follow mode switches."""
    starts = follow["seg_start"]
    rules = follow["seg_rule"]
    lows = follow["seg_low"]
    count = len(starts)
    if count == 0 or len(rules) != count or len(lows) != count:
        raise SchemaError(f"{label}.seg_*: the three lists need one entry per segment")
    if starts[0] != 0:
        raise SchemaError(f"{label}.seg_start must start at unit 0")
    units = _follow_total_units(follow)
    for k in range(1, count):
        if starts[k] <= starts[k - 1] or starts[k] > units:
            raise SchemaError(f"{label}.seg_start[{k}] must rise and stay within the units")
    for k in range(count):
        if rules[k] == _SEG_BITMAP and lows[k] != 0:
            raise SchemaError(f"{label}.seg_low[{k}] must be 0 for a bitmap segment")
        if rules[k] != _SEG_BITMAP and not follow["mode"]:
            raise SchemaError(f"{label}.seg_rule[{k}]: this command does not follow mode switches")


def _parse_line_follow(obj: object, label: str) -> V9938LineFollowState:
    """Validate the followed-LINE state (`cmd_engine.line`) field by field."""
    line = check_object(obj, label, _LINE_FOLLOW_KEYS)
    return {
        "active": _state_bool(line, label, "active"),
        "dx": _state_int(line, label, "dx", 0, 0x1FF),
        "dy": _state_int(line, label, "dy", 0, 0x3FF),
        "nx": _state_int(line, label, "nx", 0, 0x3FF),
        "ny": _state_int(line, label, "ny", 0, 0x3FF),
        "colour": _state_int(line, label, "colour", 0, 0xFF),
        "log": _state_int(line, label, "log", 0, 0x0F),
        "arg": _state_int(line, label, "arg", 0, 0xFF),
        "sw": _state_int(line, label, "sw", 256, 512),
        "planar": _state_bool(line, label, "planar"),
        "w_dot": _state_var_int_list(line, label, "w_dot", 0, _LINE_MAX_DOTS),
        "w_reg": _state_var_int_list(line, label, "w_reg", _R_LINE_NX_LO, _R_NY_HI),
        "w_value": _state_var_int_list(line, label, "w_value", 0, 0xFF),
        "pages": _state_var_int_list(line, label, "pages", 0, _FOLLOW_PAGES - 1),
        "copy": check_bytes(line["copy"], f"{label}.copy", max_length=_VRAM_SIZE),
    }


_LINE_FOLLOW_DEFAULTS: V9938LineFollowState = {
    "active": False, "dx": 0, "dy": 0, "nx": 0, "ny": 0, "colour": 0,
    "log": 0, "arg": 0, "sw": 256, "planar": False, "w_dot": [], "w_reg": [],
    "w_value": [], "pages": [], "copy": bytearray(),
}


def _check_line_follow(engine: V9938CmdEngineState, label: str) -> None:
    """Reject a followed-LINE state that _draw_line and _line_steer cannot
    make: one that is off but not at its defaults, one with no running
    GRAPHIC 4-7 LINE, a line width other than 256 or 512 dots, write lists
    of different lengths or with falling dots, or pages that do not rise or
    do not match the copy."""
    line = engine["line"]
    if not line["active"]:
        if line != _LINE_FOLLOW_DEFAULTS:
            raise SchemaError(f"{label}: an inactive LINE follow must hold the defaults")
        return
    if (not engine["active"] or engine["code"] != _CMD_LINE or engine["non_bitmap"]
            or engine["cost_set"] != _COST_SET_BITMAP):
        raise SchemaError(f"{label}.active: no GRAPHIC 4-7 LINE is running")
    if line["sw"] not in (256, 512):
        raise SchemaError(f"{label}.sw must be 256 or 512")
    dots = line["w_dot"]
    if len(line["w_reg"]) != len(dots) or len(line["w_value"]) != len(dots):
        raise SchemaError(f"{label}.w_*: the write lists need one entry per write")
    for k in range(1, len(dots)):
        if dots[k] < dots[k - 1]:
            raise SchemaError(f"{label}.w_dot[{k}] must not fall")
    pages = line["pages"]
    for k in range(1, len(pages)):
        if pages[k] <= pages[k - 1]:
            raise SchemaError(f"{label}.pages[{k}] must rise")
    if len(line["copy"]) != len(pages) << 8:
        raise SchemaError(f"{label}.copy must hold 256 bytes per page")


def _check_line_total(engine: V9938CmdEngineState, remaining: int, label: str) -> None:
    """Reject a timed command with time left whose line total (units x U +
    L) is not positive on some line kind: begin_scanline divides by it."""
    if remaining <= 0:
        return
    table = _cost16_of(engine["code"], engine["cost_set"])
    units = engine["line_units"]
    for kind in range(3):
        if units * table[kind][0] + table[kind][1] <= 0:
            raise SchemaError(f"{label}.line_units: {units} gives no positive line total")


def parse_v9938_state(obj: object, label: str = "vdp.v9938") -> V9938State:
    """Validate a JSON-decoded V9938 state object (the snapshot's
    `vdp.v9938`) into a V9938State.

    Every value's type and range is checked, and a missing or unknown key is
    rejected; every rejection raises SchemaError naming the field path. The
    ranges are the widths the chip and command engine produce (coordinates:
    SX/DX 9 bits, SY/DY 10 bits; clipped counts NX <= 512 dots, NY <= 1024
    lines).
    """
    engine_label = f"{label}.cmd_engine"
    state = check_object(obj, label, _STATE_KEYS)
    engine = check_object(state["cmd_engine"], engine_label, _CMD_ENGINE_KEYS)
    cmd_engine: V9938CmdEngineState = {
        "active": _state_bool(engine, engine_label, "active"),
        "transfer": _state_bool(engine, engine_label, "transfer"),
        "non_bitmap": _state_bool(engine, engine_label, "non_bitmap"),
        "code": _state_int(engine, engine_label, "code", 0, 0x0F),
        "log": _state_int(engine, engine_label, "log", 0, 0x0F),
        "sx": _state_int(engine, engine_label, "sx", 0, 0x1FF),
        "sy": _state_int(engine, engine_label, "sy", 0, 0x3FF),
        "dx": _state_int(engine, engine_label, "dx", 0, 0x1FF),
        "dy": _state_int(engine, engine_label, "dy", 0, 0x3FF),
        "nx": _state_int(engine, engine_label, "nx", 0, 0x200),
        "ny": _state_int(engine, engine_label, "ny", 0, 0x400),
        "x": _state_int(engine, engine_label, "x", 0, 0x200),
        "y": _state_int(engine, engine_label, "y", 0, 0x400),
        "bpl": _state_int(engine, engine_label, "bpl", 1, 256),
        "ppb": _state_int(engine, engine_label, "ppb", 1, 8),
        "bpp": _state_int(engine, engine_label, "bpp", 1, 8),
        "tr_delay": _state_int(engine, engine_label, "tr_delay", _I32_MIN, _I32_MAX),
        "follow": _parse_follow(engine["follow"], f"{engine_label}.follow"),
        "line": _parse_line_follow(engine["line"], f"{engine_label}.line"),
        # A LINE draws up to NX + 1 = 1024 dots along Y.
        "line_units": _state_int(engine, engine_label, "line_units", 0, 1024),
        "cost_set": _state_int(engine, engine_label, "cost_set", 0, 2),
        "minor_steps": _state_int(engine, engine_label, "minor_steps", 0, 1024),
        "prev_dx": _state_int(engine, engine_label, "prev_dx", 0, 0x1FF),
        "prev_dy": _state_int(engine, engine_label, "prev_dy", 0, 0x3FF),
    }
    cmd_remaining = _state_int(state, label, "cmd_remaining", _I32_MIN, _I32_MAX)
    _check_follow(cmd_engine, f"{engine_label}.follow")
    _check_line_follow(cmd_engine, f"{engine_label}.line")
    _check_line_total(cmd_engine, cmd_remaining, engine_label)
    return {
        "palette": _state_int_list(state, label, "palette", 16, 0, 0x1FF),
        "cmd_regs": _state_int_list(state, label, "cmd_regs", 15, 0, 0xFF),
        "status1": _state_int(state, label, "status1", 0, 0xFF),
        "status2": _state_int(state, label, "status2", 0, 0xFF),
        "status8": _state_int(state, label, "status8", 0, 0xFF),
        "status9": _state_int(state, label, "status9", 0, 0xFF),
        "cmd_remaining": cmd_remaining,
        "cmd_engine": cmd_engine,
        "collision_x": _state_int(state, label, "collision_x", 0, 0x3FF),
        "collision_y": _state_int(state, label, "collision_y", 0, 0x3FF),
        "first_byte": _state_int(state, label, "first_byte", 0, 0xFF),
        "control_pending": _state_bool(state, label, "control_pending"),
        "palette_pending": _state_bool(state, label, "palette_pending"),
        "blink_state": _state_bool(state, label, "blink_state"),
        "blink_count": _state_int(state, label, "blink_count", 0, _BLINK_FRAMES_PER_UNIT * 15),
        "sprite_check_line": _state_int(state, label, "sprite_check_line", 0, 255),
        "scan_pending": _state_bool(state, label, "scan_pending"),
        "scan_x": _state_int(state, label, "scan_x", 0, 0x3FF),
        "scan_y": _state_int(state, label, "scan_y", 0, 0x3FF),
    }


@dataclass(frozen=True)
class _CmdOperands:
    """A command's operands, decoded once from the command registers when the
    command starts (R#32-R#46; V9938 data book, section 4)."""

    sx: int
    sy: int
    dx: int
    dy: int
    nx: int
    ny: int
    clr: int
    arg: int
    log: int
    dix: bool
    diy: bool
    xs: int
    ys: int
    src_ext: bool
    dst_ext: bool
    sw: int
    px_mask: int


@dataclass
class V9938:
    """V9938 VDP for MSX2: 128 KB VRAM, 28 registers, 16-colour palette,
    hardware command engine.

    PORT-NOTE: ``vram`` bytes and ``regs`` / ``cmd_regs`` / ``status`` entries
      are u8; the VRAM address (``_addr``) is 17-bit (kept masked
      ``& 0x1FFFF``); palette entries are packed 9-bit GRB
      (``(r << 6) | (g << 3) | b``). Values that are NOT a hardware-register
      width and must be typed signed in a port: screen / sprite / command
      coordinates that can go negative before clipping (e.g. ``x_byte -= 32``,
      the Bresenham error terms); the command T-state countdowns
      ``_cmd_remaining`` / ``_tr_delay``, decremented below zero and tested
      ``<= 0``. The command engine's origins, clipped counts and ``_cmd_x`` /
      ``_cmd_y`` cursors never go negative (at most 1024, so they fit u16; see
      parse_v9938_state's ranges).
    Rust equivalent: u8 fields per above; _addr as u32 masked to 17 bits;
      command origins/counts/cursors as u16; signed coordinates/error terms as
      i16; the countdowns as i32.
    C++ equivalent: uint8_t fields per above; _addr as uint32_t masked to 17
      bits; command origins/counts/cursors as uint16_t; signed
      coordinates/error terms as int16_t; the countdowns as int32_t.
    Kept as-is here because: semantic necessity, not performance — consistent
      with the CPU Registers width contract (msx/cpu/registers.py); a port
      must type each field per this contract since Python's plain int hides
      the fixed hardware width and sign.
    """

    vram: bytearray = field(default_factory=lambda: bytearray(_VRAM_SIZE))
    regs: list[int] = field(default_factory=_power_on_regs)
    # S#0 starts with the sprite number at 31: a real SONY HB-F1XD reads 31
    # until a line overflows (SPR5S2/SPR5S3, 2026-11-25; the value before
    # the BIOS runs is not measured). openMSX starts at 0.
    status: int = _S0_POWER_ON
    palette: list[int] = field(default_factory=lambda: list(_MSX2_DEFAULT_PALETTE))
    # The machine's trace buffer (msx/trace.py), wired at build time; port
    # 0x99 and 0x9B bytes are recorded while TRACE_VDP is on.
    _trace: TraceLog | None = field(default=None, repr=False)
    # Command engine
    cmd_regs: list[int] = field(default_factory=lambda: [0] * 15)  # R32–R46
    _status2: int = field(default=0, init=False, repr=False)
    _cmd_active: bool = field(default=False, init=False, repr=False)
    # OpenMSX 'transfer' latch: set on any R#44 (COL) write, consumed when the
    # command engine writes a dot. HMMC/LMMC do NOT auto-load the first dot on
    # dispatch (that caused a 1-pixel offset — OpenMSX bug#1014); the first dot
    # comes from a pending COL write instead.
    _cmd_transfer: bool = field(default=False, init=False, repr=False)
    _cmd_remaining: int = field(default=0, init=False, repr=False)
    _cmd_code: int = field(default=0, init=False, repr=False)
    # Units per line and table set of the timed command, for the line-kind
    # rescale: set at dispatch (_cmd_cycles; a LINE or SRCH holds its dots
    # tested or drawn, _start_dot_cmd_time), and reset by a followed
    # command's mode switch (_follow_mode).
    _cmd_line_units: int = field(default=0, init=False, repr=False)
    _cmd_cost_set: int = field(default=_COST_SET_BITMAP, init=False, repr=False)
    # Minor-axis steps of the timed LINE (0 for every other command), kept
    # with _cmd_line_units (its dots) for the line-kind rescale.
    _cmd_minor_steps: int = field(default=0, init=False, repr=False)
    _cmd_dx: int = field(default=0, init=False, repr=False)
    # _cmd_dy and _cmd_sy: the Y origin when the command started. The
    # transfers now take Y from the live DY/SY registers; these stay for the
    # save state (cmd_engine sy/dy) and for inspection.
    _cmd_dy: int = field(default=0, init=False, repr=False)
    # DX and DY as the previous command left them (after its write-back).
    # With R#0 = 0x0C, PSET, LMMV and HMMV write at that X and at that Y's
    # bit 0 (real SONY HB-F1XD R0CMD2/R0CMD3; _cmd_undefined_bitmap).
    _prev_dx: int = field(default=0, init=False, repr=False)
    _prev_dy: int = field(default=0, init=False, repr=False)
    # LMCM: the live source X, moved per dot (_advance_transfer_x).
    _cmd_sx: int = field(default=0, init=False, repr=False)
    _cmd_sy: int = field(default=0, init=False, repr=False)
    _cmd_nx: int = field(default=0, init=False, repr=False)
    _cmd_ny: int = field(default=0, init=False, repr=False)
    # CPU transfers: dots (or HMMC bytes' dots) done on the current line.
    _cmd_x: int = field(default=0, init=False, repr=False)
    _cmd_y: int = field(default=0, init=False, repr=False)
    _cmd_log: int = field(default=0, init=False, repr=False)
    _tr_delay: int = field(default=0, init=False, repr=False)  # cycles until TR re-asserts
    # The POINT result and each LMCM dot land in the colour register R#44
    # (cmd_regs[12]) as on hardware, where S#7 simply reads that register back;
    # there is no separate S#7 latch.
    _status8: int = field(default=0, init=False, repr=False)  # S#8: X bits 7-0, last SX / SRCH
    _status9: int = field(default=0, init=False, repr=False)  # S#9: X bit 8, last SX / SRCH
    _cmd_bpl: int = field(default=128, init=False, repr=False)  # bytes per line
    _cmd_ppb: int = field(default=2, init=False, repr=False)  # pixels per byte
    _cmd_bpp: int = field(default=4, init=False, repr=False)  # bits per pixel
    # True when the command was dispatched outside GRAPHIC 4-7: it then works
    # on line bytes (_non_bitmap_line_addr) until it ends, whatever R#0 does.
    _cmd_non_bitmap: bool = field(default=False, init=False, repr=False)
    # The followed block command (_BlockFollow, see _FOLLOW_LINE_BYTES),
    # when _follow_active: its operands and pieces, the undo copy of VRAM
    # (_follow_copy holds page p at p << 8 when _follow_saved[p] is set;
    # _follow_pages lists those pages; one buffer for the machine's life),
    # and its mode-switch segments in three parallel lists: first unit,
    # rule (_SEG_*) and low byte L. Starts rise strictly from 0. Its time is
    # that of the cost set of the mode in force (_cmd_cost_set,
    # _cmd_line_units).
    # PORT-NOTE: the segment and page lists grow on R#0/R#1 and register
    # writes; a native core needs growable arrays (pages: at most 512).
    _follow_active: bool = field(default=False, init=False, repr=False)
    _follow: _BlockFollow = field(default_factory=_BlockFollow, init=False, repr=False)
    _follow_copy: bytearray = field(
        default_factory=lambda: bytearray(_VRAM_SIZE), init=False, repr=False
    )
    _follow_saved: bytearray = field(
        default_factory=lambda: bytearray(_FOLLOW_PAGES), init=False, repr=False
    )
    _follow_pages: list[int] = field(default_factory=list, init=False, repr=False)
    # The followed LINE (_LineFollow), when _line_follow_active. It shares
    # the undo copy (_follow_copy, _follow_saved, _follow_pages) with the
    # block commands: only one command runs at a time.
    _line_follow_active: bool = field(default=False, init=False, repr=False)
    _line_follow: _LineFollow = field(default_factory=_LineFollow, init=False, repr=False)
    _follow_seg_start: list[int] = field(default_factory=list, init=False, repr=False)
    _follow_seg_rule: list[int] = field(default_factory=list, init=False, repr=False)
    _follow_seg_low: list[int] = field(default_factory=list, init=False, repr=False)
    # Standard internals
    _addr: int = field(default=0, init=False, repr=False)
    # Ports 0x99 and 0x9A share one first-byte latch: a single stored byte
    # plus a pending flag per port (a first byte on either port replaces the
    # byte a pair pending on the other port will use).
    _first_byte: int = field(default=0, init=False, repr=False)
    _ctrl_pending: bool = field(default=False, init=False, repr=False)
    _pal_pending: bool = field(default=False, init=False, repr=False)
    _read_buf: int = field(default=0, init=False, repr=False)
    # The emulated time (msx/clock.py): increment_frame() advances its
    # frame count. build_machine gives the machine's record.
    _clock: CoreClock = field(default_factory=CoreClock, repr=False)
    _status1: int = field(default=0, init=False, repr=False)
    # R#13 blink timer, shared by TEXT2 character blink and GRAPHIC4-7 page
    # alternation: blink_state True = ON period (R#12 colours / even page),
    # blink_count = frames left in the current period, 0 = state held.
    blink_state: bool = field(default=False, init=False, repr=False)
    blink_count: int = field(default=0, init=False, repr=False)
    # Sprite collision coordinates (S#3-S#6), already biased by +12 dots / +8
    # lines the way the hardware reports them. Written by the sprite renderer
    # when it flags C, and at a frame start by the scan position an S#5 read
    # took (_scan_pending).
    collision_x: int = field(default=0, init=False, repr=False)
    collision_y: int = field(default=0, init=False, repr=False)
    # The scan position the last S#5 read took, shown in S#3-S#6 from the
    # next begin_scanline(0) unless a render latches a collision first (real
    # SONY HB-F1XD, STATHI2/STATHI3 2026-11-25).
    _scan_pending: bool = field(default=False, init=False, repr=False)
    _scan_x: int = field(default=0, init=False, repr=False)
    _scan_y: int = field(default=0, init=False, repr=False)
    # The first display line of this frame whose sprites are not yet checked
    # for 5S (check_sprite_lines): an S#0 read during the display checks up
    # to its line, the vblank start checks the rest and resets it to 0.
    _sprite_check_line: int = field(default=0, init=False, repr=False)
    display_line: int = field(default=0, init=False, repr=False)
    # Scanlines per frame of the machine's video standard (262 NTSC, 313
    # PAL), for the S#2 VR timing and the S#0 read's line wrap. Machine
    # configuration, not saved state.
    lines_per_frame: int = field(default=NTSC_LINES_PER_FRAME, repr=False)
    _line_cycle: int = field(default=0, init=False, repr=False)  # T-states into current scanline
    # True once hscan() ran for the current line; cleared by begin_scanline.
    _hscan_done: bool = field(default=False, init=False, repr=False)
    _line_kind: int = field(default=_COST_BLANK, init=False, repr=False)  # _COST_* of this line
    # Precomputed interrupt-request line state. A plain attribute (not a
    # @property) so the per-instruction `cpu.int_pending = vdp.irq` read in the
    # machine loop is a slot load, not a descriptor call. Updated only in
    # update_irq()/reset(); read-only by convention for external consumers.
    irq: bool = field(default=False, init=False, repr=False)
    # PORT-NOTE: a fixed array holds this log. Each entry takes at least one OUT
    # (R#17 indirect writes through port 0x9B), and the fastest OUT takes 11
    # T-states, so a PAL frame (71364 T-states) has at most 6488 entries. The
    # log is cleared once per frame.
    _reg_write_log: list[_RegChange | _PaletteChange] = field(
        default_factory=list, init=False, repr=False
    )
    _frame_start_regs: list[int] = field(
        default_factory=_power_on_regs, init=False, repr=False
    )
    _frame_start_palette: list[int] = field(
        default_factory=lambda: list(_MSX2_DEFAULT_PALETTE), init=False, repr=False
    )
    debug_disable_sprites: bool = field(default=False, repr=False)  # render background only
    # Instance-owned RGB24 conversion cache (see to_rgb24): the indexed-mode
    # channel tables and the palette snapshot they were built from. Per-instance
    # rather than a module global so two VDPs / a reset don't collide.
    _rgb_lut_key: tuple[int, ...] = field(default=(), init=False, repr=False)
    _rgb_channels: tuple[bytes, bytes, bytes] = field(
        default_factory=lambda: (b"", b"", b""), init=False, repr=False
    )
    # Memoised RGB24 rows (see Rgb24RowCache): derived data, not emulated state.
    _rgb_rows: Rgb24RowCache = field(
        default_factory=Rgb24RowCache, init=False, repr=False, compare=False
    )

    # Public accessors mirroring the TMS9918A VDP field names, so cross-module
    # code (machine, state save/load) can use the same names for both VDP types.
    @property
    def latch(self) -> int | None:
        """Pending port-0x99 first byte, or None. Read-only: the latch is
        written by the ports and by restore_state()."""
        return self._first_byte if self._ctrl_pending else None

    @property
    def addr(self) -> int:
        return self._addr

    @addr.setter
    def addr(self, value: int) -> None:
        self._addr = value

    def _set_addr_high(self, r14: int) -> None:
        """Writing R#14 relocates A14-A16 of the live VRAM address pointer.

        On the V9938 R#14 IS the top 3 bits of the address counter, so a write
        to it moves the current pointer's bank immediately (some software sets
        the low address first, then selects the bank via R#14 before streaming
        VRAM data). Keeping R#14 only as a static register would leave the
        pointer in the previous bank and write to the wrong VRAM address.
        """
        self._addr = ((r14 & 0x07) << 14) | (self._addr & 0x3FFF)

    def _advance_addr(self) -> None:
        """Advance the VRAM address after a CPU access (A13-A0 wrap at 16 KB).

        On the wrap, M4/M5 modes carry into R#14 (R#14 itself increments) and
        A16-A14; the MSX1-compatible modes stay in the current 16 KB bank.
        Confirmed on a real SONY HB-F1XD (2026-10-07): SCREEN 1 wraps
        0x3FFF -> 0x0000, SCREEN 5 carries to 0x4000 and a later address
        setup without R#14 lands at 0x4010.
        openMSX executeCpuVramAccess agrees; the M4/M5 test for the modes
        not run on the hardware (GRAPHIC 3, TEXT 2, GRAPHIC 5-7) follows it.
        """
        low = (self._addr + 1) & 0x3FFF
        high = self._addr & 0x1C000
        if low == 0 and self.regs[0] & (_R0_M5 | _R0_M4):
            r14 = (self.regs[14] + 1) & 0x07
            self.regs[14] = r14
            high = r14 << 14
        self._addr = high | low

    @property
    def read_buf(self) -> int:
        return self._read_buf

    @read_buf.setter
    def read_buf(self, value: int) -> None:
        self._read_buf = value

    @property
    def display_height(self) -> int:
        """192 lines by default; 212 when R#9 bit 7 (LN) is set."""
        return display_height_of(self.regs)

    @property
    def vblank_start_line(self) -> int:
        """Raster line whose begin_scanline() raises the VBlank F flag (S#0 b7).

        Single source for the vertical-blanking boundary: Machine.run_frame()
        reads it to decide where to split the frame and render."""
        return display_height_of(self.regs)

    @property
    def display_width(self) -> int:
        """Active display width in dots, 256 or 512 (see display_width_of)."""
        return display_width_of(self.regs)

    def increment_frame(self) -> None:
        """Advance the completed-frame counter. Called once per frame."""
        self._clock.frame += 1

    def advance_blink(self) -> None:
        """Step the R#13 blink timer once per frame, where vertical blanking
        starts: after the frame's display is rendered, before the CPU sees
        F. An R#13 write in the VBlank interrupt then starts a full ON
        period (real SONY HB-F1XD, R13RST.BAS 2026-12-11: 10 frames ON and
        5 OFF with a write every 15 frames)."""
        if self.blink_count != 0:
            self.blink_count -= 1
            if self.blink_count == 0:
                self.blink_state = not self.blink_state
                r13 = self.regs[13]
                period = (r13 >> 4) if self.blink_state else (r13 & 0x0F)
                self.blink_count = period * _BLINK_FRAMES_PER_UNIT

    def _restart_blink(self, r13: int) -> None:
        """An R#13 write (even of the held value) restarts the blink timer:
        ON unless the ON time is 0; it alternates only when both times are
        non-zero, otherwise the state just set holds."""
        on_time = r13 >> 4
        off_time = r13 & 0x0F
        self.blink_state = on_time != 0
        if on_time != 0 and off_time != 0:
            self.blink_count = on_time * _BLINK_FRAMES_PER_UNIT
        else:
            self.blink_count = 0

    @property
    def frame_count(self) -> int:
        """The clock record's frame count -- see VdpDevice's own docstring."""
        return self._clock.frame

    @frame_count.setter
    def frame_count(self, value: int) -> None:
        self._clock.frame = value

    def irq_pending(self) -> bool:
        ie0 = bool(self.regs[1] & 0x20)
        f = bool(self.status & _S0_F)
        ie1 = bool(self.regs[0] & _R0_IE1)
        fh = bool(self._status1 & _S1_FH)
        # IE2 alone holds the interrupt with nothing connected: a real SONY
        # HB-F1XD takes it again right after each handler while R#0 bit 5 is
        # 1, whatever FL, LP or MS are, and S#0/S#1 reads do not clear it
        # (S1LPIE.BAS, S1LPIE2.BAS, 2026-12-07). openMSX has no IE2 interrupt.
        ie2 = bool(self.regs[0] & _R0_IE2)
        return (ie0 and f) or (ie1 and fh) or ie2

    def update_irq(self) -> None:
        self.irq = self.irq_pending()

    def _apply_r0_write(self, new_r0: int) -> None:
        """Handle side effects of writing R#0 before the new value is stored.

        IE1 falling edge clears FH (openMSX VDP::changeRegister): a split program that
        re-enables IE1 in the vblank ISR must not see a stale FH latched while
        IE1 was off.

        R#0 also selects the screen mode. Leaving the bitmap modes does NOT
        abort a command in progress: confirmed on a real SONY HB-F1XD
        (2026-10-07: CE still 1 right after R#0 selects GRAPHIC 1 during an
        HMMV, and the page is filled after the return to SCREEN 5). openMSX
        aborts it (updateDisplayMode) instead.
        Whether the real command pauses outside the bitmap modes is not
        known; here it keeps running on its dispatch-time geometry.
        """
        if (self.regs[0] & _R0_IE1) and not (new_r0 & _R0_IE1):
            self._status1 &= ~_S1_FH

    def snapshot_state(self) -> V9938State:
        """Capture every V9938-only field for a save state (see V9938State)."""
        engine: V9938CmdEngineState = {
            "active": self._cmd_active, "transfer": self._cmd_transfer,
            "non_bitmap": self._cmd_non_bitmap,
            "code": self._cmd_code, "log": self._cmd_log,
            "sx": self._cmd_sx, "sy": self._cmd_sy,
            "dx": self._cmd_dx, "dy": self._cmd_dy,
            "nx": self._cmd_nx, "ny": self._cmd_ny,
            "x": self._cmd_x, "y": self._cmd_y,
            "bpl": self._cmd_bpl, "ppb": self._cmd_ppb, "bpp": self._cmd_bpp,
            "tr_delay": self._tr_delay,
            "follow": self._snapshot_follow(),
            "line": self._snapshot_line_follow(),
            "line_units": self._cmd_line_units, "cost_set": self._cmd_cost_set,
            "minor_steps": self._cmd_minor_steps,
            "prev_dx": self._prev_dx, "prev_dy": self._prev_dy,
        }
        return {
            "palette": list(self.palette),
            "cmd_regs": list(self.cmd_regs),
            "status1": self._status1,
            "status2": self._status2,
            "status8": self._status8,
            "status9": self._status9,
            "cmd_remaining": self._cmd_remaining,
            "cmd_engine": engine,
            "collision_x": self.collision_x,
            "collision_y": self.collision_y,
            "first_byte": self._first_byte,
            "control_pending": self._ctrl_pending,
            "palette_pending": self._pal_pending,
            "blink_state": self.blink_state,
            "blink_count": self.blink_count,
            "sprite_check_line": self._sprite_check_line,
            "scan_pending": self._scan_pending,
            "scan_x": self._scan_x,
            "scan_y": self._scan_y,
        }

    def restore_state(self, state: V9938State) -> None:
        """Reinstate snapshot_state() output (validate a file's object with
        parse_v9938_state() first). The caller re-derives the interrupt level
        afterwards (S#1 carries FH)."""
        engine = state["cmd_engine"]
        self.palette[:] = state["palette"]
        self.cmd_regs[:] = state["cmd_regs"]
        self._status1 = state["status1"]
        self._status2 = state["status2"]
        self._status8 = state["status8"]
        self._status9 = state["status9"]
        self._cmd_remaining = state["cmd_remaining"]
        self.collision_x = state["collision_x"]
        self.collision_y = state["collision_y"]
        self._first_byte = state["first_byte"]
        self._ctrl_pending = state["control_pending"]
        self._pal_pending = state["palette_pending"]
        self.blink_state = state["blink_state"]
        self.blink_count = state["blink_count"]
        self._sprite_check_line = state["sprite_check_line"]
        self._scan_pending = state["scan_pending"]
        self._scan_x = state["scan_x"]
        self._scan_y = state["scan_y"]
        self._cmd_active = engine["active"]
        self._cmd_transfer = engine["transfer"]
        self._cmd_non_bitmap = engine["non_bitmap"]
        self._cmd_code = engine["code"]
        self._cmd_log = engine["log"]
        self._cmd_sx = engine["sx"]
        self._cmd_sy = engine["sy"]
        self._cmd_dx = engine["dx"]
        self._cmd_dy = engine["dy"]
        self._cmd_nx = engine["nx"]
        self._cmd_ny = engine["ny"]
        self._cmd_x = engine["x"]
        self._cmd_y = engine["y"]
        self._cmd_bpl = engine["bpl"]
        self._cmd_ppb = engine["ppb"]
        self._cmd_bpp = engine["bpp"]
        self._tr_delay = engine["tr_delay"]
        self._restore_follow(engine["follow"])
        self._restore_line_follow(engine["line"])
        self._cmd_line_units = engine["line_units"]
        self._cmd_cost_set = engine["cost_set"]
        self._cmd_minor_steps = engine["minor_steps"]
        self._prev_dx = engine["prev_dx"]
        self._prev_dy = engine["prev_dy"]
        self._line_kind = self._kind_of_line(self.display_line)

    @property
    def framebuffer_format(self) -> FramebufferFormat:
        """SCREEN 8 (G7, M5+M4+M3, R#1 M1 and M2 clear) stores direct GRB332
        pixels; all other modes, M5+M4 without M3 and G7 with M1 or M2
        included, store 4-bit palette indices."""
        r0 = self.regs[0]
        is_g7 = (r0 & _R0_MODE) == _R0_MODE and not (self.regs[1] & _R1_MODE)
        return FramebufferFormat.GRB332 if is_g7 else FramebufferFormat.PALETTE_INDEX4

    @property
    def status2(self) -> int:
        """S#2 as stored; a status read adds HR, VR and the reserved bits."""
        return self._status2

    def peek_status_registers(self) -> bytes:
        """S#0-S#9 for inspection (core API VDP query), changing nothing.

        S#0 is the stored value, as a port read returns it. S#2 is the stored
        value, without the live HR/VR and reserved bits that a port read adds.
        S#1 and S#3-S#9 are what a port read returns, without its side
        effects (FH, collision and BD clearing, LMCM handshake)."""
        return bytes((
            self.status & 0xFF,
            self._s1_value(),
            self._status2 & 0xFF,
            self.collision_x & 0xFF,
            ((self.collision_x >> 8) & 0x01) | 0xFE,
            self.collision_y & 0xFF,
            ((self.collision_y >> 8) & 0x01) | (self._status2 & _S2_EO) | 0xFC,
            self.cmd_regs[12] & 0xFF,
            self._status8 & 0xFF,
            (self._status9 | 0xFE) & 0xFF,
        ))

    def _s1_value(self) -> int:
        """S#1 as a port read returns it: FH and the latched FL from
        _status1, LPS always 1, and FL while R#8 LP or MS is 1."""
        result = self._status1 | _S1_LPS
        if self.regs[8] & (_R8_LP | _R8_MS):
            result |= _S1_FL
        return result & 0xFF

    def command_progress(self) -> tuple[int, int, int, int, int]:
        """The running command's (x, y, nx, ny, remaining T-states), for
        inspection (core API VDP query)."""
        return (self._cmd_x, self._cmd_y, self._cmd_nx, self._cmd_ny, self._cmd_remaining)

    def commit_render_status(
        self, status: int, collision_x: int, collision_y: int, status2: int,
        collided: bool,
    ) -> None:
        """Apply the status a frame render produced: S#0, the collision
        coordinates (S#3-S#6) and S#2 (v9938_renderer.render_frame). A
        collision the render latched (collided) cancels a pending S#5 scan
        position."""
        self.status = status
        self.collision_x = collision_x
        self.collision_y = collision_y
        self._status2 = status2
        if collided:
            self._scan_pending = False

    def render_preview(self) -> bytearray:
        """Render the current frame without changing emulated state: the
        sprite status, collision coordinates and S#2 EO a render produces are
        discarded (debugger / RPC screenshots and state thumbnails)."""
        return v9938_renderer.render_preview(self)

    def to_rgb24(self, src: bytearray) -> bytes:
        """Convert a palette-index / SCREEN 8 framebuffer to packed RGB24
        (programmable palette, GRB332, and mid-frame banded paths)."""
        return v9938_renderer.to_rgb24(self, src)

    def reset(self) -> None:
        """Restore power-on register/status/command-engine state (VRAM retained)."""
        self.regs = _power_on_regs()
        self.status = _S0_POWER_ON
        self.palette = list(_MSX2_DEFAULT_PALETTE)
        self.cmd_regs = [0] * 15
        self._status1 = 0
        self._status2 = 0
        self._status8 = 0
        self._status9 = 0
        self.blink_state = False
        self.blink_count = 0
        self.collision_x = 0
        self.collision_y = 0
        self._scan_pending = False
        self._scan_x = 0
        self._scan_y = 0
        self._sprite_check_line = 0
        self._cmd_remaining = 0
        self._cmd_active = False
        self._cmd_code = 0
        self._drop_follow()
        self._drop_line_follow()
        self._cmd_line_units = 0
        self._cmd_cost_set = _COST_SET_BITMAP
        self._cmd_minor_steps = 0
        self._prev_dx = 0
        self._prev_dy = 0
        self._cmd_transfer = False
        self._tr_delay = 0
        self._cmd_x = 0
        self._cmd_y = 0
        self._addr = 0
        self._first_byte = 0
        self._ctrl_pending = False
        self._pal_pending = False
        self._read_buf = 0
        self.irq = False
        self.display_line = 0
        self._line_cycle = 0
        self._hscan_done = False
        self._line_kind = self._kind_of_line(0)

    def _kind_of_line(self, line: int) -> int:
        """The _COST_* kind of a line, from BL (R#1 bit 6), the display
        height and SPD (R#8 bit 1)."""
        if not (self.regs[1] & 0x40) or line >= display_height_of(self.regs):
            return _COST_BLANK
        if self.regs[8] & 0x02:
            return _COST_SPRITES_OFF
        return _COST_SPRITES_ON

    def _take_scan_position(self) -> None:
        """Record the scan position for an S#5 read (pending until the next
        frame start). Y is the line of the read, counted as the register write
        log counts it (_log_line()); the X formula is not measured."""
        # The bias goes in before the divide, so the numerator is never
        # negative and a truncating integer divide (Rust, C, Zig) gives the
        # same X as Python's floor divide. 48 is a multiple of 4, so the
        # result equals (cycle * 6 - 32) // 4 + 12.
        ticks = (self._line_cycle * _SCAN_TICKS_PER_CYCLE - _SCAN_DOT0_TICK
                 + _SCAN_X_BIAS * _SCAN_TICKS_PER_DOT)
        self._scan_x = (ticks // _SCAN_TICKS_PER_DOT) & 0x3FF
        self._scan_y = (self._log_line() + _SCAN_Y_BIAS) & 0x3FF
        self._scan_pending = True

    def begin_scanline(self, line: int) -> None:
        if line == 0:
            self._frame_start_regs = self.regs[:]
            self._frame_start_palette = self.palette[:]
            self._reg_write_log.clear()
            if self._scan_pending:
                self.collision_x = self._scan_x
                self.collision_y = self._scan_y
                self._scan_pending = False
        self.display_line = line
        if not self._hscan_done:
            # The machine loop runs hscan only on a line that matched the
            # compare when the line started. A compare that R#0, R#19 or
            # R#23 made match later in the line matches here, at the line
            # end (openspec vdp-interrupts "Line interrupt match").
            if self._line_matches(line):
                self._status1 |= _S1_FH
                self.update_irq()
        self._line_cycle = 0  # new scanline: restart the horizontal-retrace timer
        self._hscan_done = False
        kind = self._kind_of_line(line)
        if kind != self._line_kind:
            if self._cmd_remaining > 0 and self._follow_active and len(self._follow.p_start) > 1:
                self._follow_retime(kind)
            elif self._cmd_remaining > 0:
                # Rescale the remaining T-states to the new line kind's cost,
                # rounded up: a truncated 1 would become 0, and tick() then
                # never clears CE (the command never ends).
                # The ratio is that of the two line totals (units x U + L).
                # PORT-NOTE: the product needs 64 bits (_cmd_remaining up to
                #   about 34 M times a line total up to about 556 K, a LINE
                #   of 1024 dots and 1023 minor steps); the
                #   quotient fits the 32-bit field. _cmd_remaining > 0, so
                #   truncating and floor division agree.
                old_cost = self._line_total_on(self._line_kind)
                new_cost = self._line_total_on(kind)
                self._cmd_remaining = (
                    self._cmd_remaining * new_cost + old_cost - 1
                ) // old_cost
            self._line_kind = kind
        dh = self.vblank_start_line
        if line == dh:
            # The lines no S#0 read reached are checked before F is set.
            self.check_sprite_lines(dh)
            self._sprite_check_line = 0
            self.status |= _S0_F  # VBlank F
            self.update_irq()

    def check_sprite_lines(self, end: int) -> None:
        """Check the display lines from _sprite_check_line up to `end` for a
        sprite overflow, and move the marker to `end`. The topmost overflow
        sets 5S and the number only while F and 5S are both 0 (real SONY
        HB-F1XD SPR5S4.BAS and SPR5S5.BAS; openMSX SpriteChecker, which
        checks up to the current line on an S#0 read)."""
        start = self._sprite_check_line
        if end <= start:
            return
        self._sprite_check_line = end
        if self.status & (_S0_F | _S0_5S):
            return  # F or 5S already set: nothing below could latch
        sprite = v9938_renderer.first_sprite_overflow(self, start, end)
        if sprite >= 0:
            self.status = (self.status & (_S0_F | _S0_C)) | _S0_5S | sprite

    def hr_start(self) -> int:
        """Line cycle at which HR rises and the line match happens: T 160 in
        the text modes (TEXT1, TEXT1Q, TEXT2: M1 set, M2 and M5 clear, not
        both M3 and M4), T 176 in the others."""
        r0 = self.regs[0]
        r1 = self.regs[1]
        m1 = r1 & 0x10
        m2 = r1 & 0x08
        m3 = r0 & 0x02
        m4 = r0 & 0x04
        m5 = r0 & 0x08
        if m1 and not m2 and not m5 and not (m3 and m4):
            return _HR_START_TEXT
        return _HR_START_GFX

    def _line_matches(self, line: int) -> bool:
        """True if `line` matches the line-interrupt compare with IE1 set.

        R#19 is an 8-bit raster line that may target any line in the field
        (0-255), border and vblank included; lines >= 256 never match.
        Subtracting R#23 (vertical scroll) is intentional and matches openMSX
        (VDP.cc scheduleHScan). FH is gated by IE1: openMSX raises
        irqHorizontal only when IE1 is set (VDP::execHScan), so a split
        program that parks the compare in the bottom border with IE1 clear
        does not latch FH. regs are u8; the & 0xFF gives the 8-bit wrapping
        difference (a port uses u8 wrapping_sub)."""
        regs = self.regs
        return bool(regs[0] & _R0_IE1) and line == ((regs[19] - regs[23]) & 0xFF)

    def cycles_to_hscan(self, line: int) -> int:
        """T-states from now to the line match of `line`, or -1 if none.

        The machine runs a matching line in two parts, with hscan(line) at
        the HR start between them (openspec vdp-interrupts); other lines run
        in one part. Called once per line, when the line starts or resumes
        after a break; _hscan_done keeps a resumed line from matching twice.
        0 when the HR start has passed already."""
        if self._hscan_done or not self._line_matches(line):
            return -1
        left = self.hr_start() - self._line_cycle
        if left < 0:
            return 0
        return left

    def hscan(self, line: int) -> None:
        """The line match, called by the machine when the CPU reaches the HR
        start of `line` (before begin_scanline(line))."""
        # The compare and the IE1 gate: _line_matches.
        self._hscan_done = True
        if self._line_matches(line):
            self._status1 |= _S1_FH
            self.update_irq()

    # ------------------------------------------------------------------
    # Command timer
    # ------------------------------------------------------------------

    def tick(self, cycles: int) -> None:
        """Advance VDP command timer. Clears CE when _cmd_remaining reaches 0."""
        self._line_cycle += cycles  # horizontal position within the current scanline
        if self._cmd_remaining > 0:
            self._cmd_remaining -= cycles
            if self._cmd_remaining <= 0:
                if self._follow_active and self._follow.steered:
                    self._follow_end_write_back()
                self._complete_command()
        if self._tr_delay > 0:
            self._tr_delay -= cycles
            if self._tr_delay <= 0 and self._cmd_active:
                self._status2 |= _S2_TR

    # ------------------------------------------------------------------
    # Port I/O
    # ------------------------------------------------------------------

    def _write_command_register(self, index: int, value: int) -> None:
        """Write one of the command registers R#32-R#46.

        R#44 (CLR) is the CPU's data path into a running HMMC/LMMC: every write
        stages a dot, and the engine consumes it at once while a transfer is
        active (openMSX setCmdReg case 0x0C). During an LMCM the write makes
        the engine fetch its next dot over the value written (real SONY
        HB-F1XD, CMDLATCH.BAS 2026-11-25). With no command running the same
        write clears TR instead. R#46 (CMR) dispatches.
        """
        if index == 46:
            self.cmd_regs[14] = value
            self._dispatch_command()
            return
        if index <= _R_NY_HI and self._follow_active and self._cmd_active:
            self._follow_steer(index, value)
            return
        if (_R_LINE_NX_LO <= index <= _R_NY_HI and self._line_follow_active
                and self._cmd_active):
            self._line_steer(index, value)
            return
        self.cmd_regs[index - 32] = value
        if index == 44:
            self._cmd_transfer = True  # COL write → transfer latch
            if self._cmd_active:
                if self._cmd_code in (_CMD_HMMC, _CMD_LMMC):
                    self._cmd_data_write(value)
                elif self._cmd_code == _CMD_LMCM:
                    self._advance_lmcm()
            else:
                self._status2 &= ~_S2_TR

    def write_port(self, port: int, value: int) -> None:
        """Dispatch a V9938 VDP port write.

        The V9938 decodes two address bits, so it has exactly four ports and
        any wider decode on the machine side mirrors them (Handbook Table 4.3;
        openMSX VDP::writeIO switches on `port & 0x03`):
        port 0 = VRAM data (advances the address, see _advance_addr); port 1 =
        control (two-byte latch: register write or VRAM address setup);
        port 2 = palette data; port 3 = indirect register access
        (R#17-pointed register).
        """
        value &= 0xFF
        port &= 0x03
        if port == 0:
            addr = self._addr
            if (self.regs[0] & 0x0A) == 0x0A:  # is_planar, inline on the hot path
                addr = (addr >> 1) | ((addr & 1) << 16)  # planar_addr
            self.vram[addr] = value
            # A data-port write also refills the read-ahead buffer: confirmed
            # on a real SONY HB-F1XD (2026-10-07: IN after OUT returns the
            # written byte); openMSX agrees.
            self._read_buf = value
            addr = self._addr + 1
            if addr & 0x3FFF:  # no A13-A0 wrap: the common case, kept inline
                self._addr = addr
            else:
                self._advance_addr()
            # Any data-port access discards a half-written control pair
            # (openMSX VDP.cc clears registerDataStored here too).
            self._ctrl_pending = False
        elif port == 1:
            self._write_control_port(value)
        elif port == 2:
            if not self._pal_pending:
                self._first_byte = value
                self._pal_pending = True
            else:
                rb = self._first_byte
                self._pal_pending = False
                r = (rb >> 4) & 0x07
                b = rb & 0x07
                g = value & 0x07
                idx = self.regs[16] & 0x0F
                rgb = (r << 6) | (g << 3) | b
                self.palette[idx] = rgb
                self._reg_write_log.append(_PaletteChange(self._log_line(), idx, rgb))
                self.regs[16] = (idx + 1) & 0x0F
        else:
            self._write_indirect_register(value)

    def _log_line(self) -> int:
        """The line a display register or palette write is logged for: the
        next line once HR has started, since this line's display has ended
        (openMSX: a write after the right border starts takes effect on the
        next line)."""
        if self._line_cycle >= self.hr_start():
            return self.display_line + 1
        return self.display_line

    def _write_control_port(self, value: int) -> None:
        """Port 1: two-byte latch, register write or VRAM address setup."""
        trace = self._trace
        if trace is not None and trace.kinds & TRACE_VDP:
            trace.record(TRACE_EVENT_VDP_PORT99, value & 0xFF)
        if not self._ctrl_pending:
            self._first_byte = value  # shared with port 0x9A (see _first_byte)
            self._ctrl_pending = True
        else:
            low = self._first_byte
            self._ctrl_pending = False
            if value & 0x80:
                if not (value & 0x40):
                    self._write_register(value & 0x3F, low)
                # else: second byte 0xC0-0xFF -- unlike an MSX1 VDP, the
                # V9938 does not perform a register write for this pattern
                # (openMSX VDP.cc; confirmed on real hardware, both MSX1
                # and V99x8).
                # The latch is already cleared above; the address pointer
                # is left untouched.
            else:
                # Combine 14-bit address from this write with R#14 high bits.
                self._addr = (self.regs[14] & 0x07) << 14 | (value & 0x3F) << 8 | low
                if not (value & 0x40):  # bit6=0 → read mode: preload buffer
                    self._read_buf = self._cpu_vram_read()
                    self._advance_addr()

    def _write_register(self, reg: int, value: int) -> None:
        """Store a register write from port 0x99 or port 0x9B.

        R#0-R#27 keep their implemented bits (_REG_VALUE_MASKS) and apply
        their side effects; R#32-R#46 go to the command engine; any other
        number is ignored.
        """
        if reg < _NUM_REGS:
            value &= _REG_VALUE_MASKS[reg]
            if reg == 0:
                self._apply_r0_write(value)
            self.regs[reg] = value
            trace = self._trace
            if reg <= 1 and trace is not None and trace.kinds & TRACE_DEBUG:
                trace.record(TRACE_EVENT_VDP_MODE_REG, reg, value)
            if reg in _DISPLAY_REGS:
                self._reg_write_log.append(_RegChange(self._log_line(), reg, value))
            if reg <= 1:  # R#0 (IE1, IE2) / R#1 (IE0) affect the IRQ line
                self.update_irq()
                if self._follow_active:  # R#0 M3-M5 / R#1 M1-M2 select the mode
                    self._follow_mode()
            elif reg == 16:
                # Drops a half-written palette pair (real SONY HB-F1XD
                # PALLAT.BAS 2026-12-11; openMSX changeRegister case 16).
                self._pal_pending = False
            elif reg == 8 and value & _R8_LP:
                self._status1 |= _S1_FL  # held until an S#1 read with LP 0
            elif reg == 13:
                self._restart_blink(value)
            elif reg == 14:
                self._set_addr_high(value)
        elif 32 <= reg <= 46:
            self._write_command_register(reg, value)

    def _write_indirect_register(self, value: int) -> None:
        """Port 3: the byte goes to whichever register R#17 points at.
        Streaming command data to R#44 is just this path with R#17 = 44 and
        AII set, so there is no separate data port."""
        ptr = self.regs[17] & 0x3F
        r17_before = self.regs[17]
        # The byte also lands in the first-byte latch ports 0x99 and 0x9A
        # share; a pending pair then takes it as its first byte (real SONY
        # HB-F1XD PALLAT.BAS 2026-12-11; openMSX writeIO case 3).
        self._first_byte = value
        self._write_register(ptr, value)
        trace = self._trace
        if trace is not None and trace.kinds & TRACE_VDP:
            trace.record(TRACE_EVENT_VDP_PORT9B, value & 0xFF, r17_before)
        # Auto-increment the R#17 pointer from its value BEFORE this write.
        # The MSX2 BIOS writes a full R#0-R#23 table via auto-increment; when
        # the pointer reaches R#17 the table stores a value into R#17 itself,
        # and the sequence must continue to R#18 (not restart from the value
        # just written). The AII bit reflects the post-write R#17.
        if not (r17_before & 0x80):  # AII (bit7) clear → auto-increment
            self.regs[17] = (self.regs[17] & 0xC0) | ((ptr + 1) & 0x3F)

    def read_port(self, port: int) -> int:
        """Dispatch a V9938 VDP port read.

        Two address bits, as in write_port: port 0 = VRAM data (returns the
        read-ahead buffer, refills it, advances the address, see _advance_addr);
        port 1 = status register S#n, where R#15 selects which S#n is returned
        (reading also resets the control latch). Ports 2 and 3 are write-only
        and read as 0xFF (openMSX VDP::readIO cases 2/3).
        """
        port &= 0x03
        if port == 0:
            result = self._read_buf
            addr = self._addr
            if (self.regs[0] & 0x0A) == 0x0A:  # is_planar, inline on the hot path
                addr = (addr >> 1) | ((addr & 1) << 16)  # planar_addr
            self._read_buf = self.vram[addr]
            addr = self._addr + 1
            if addr & 0x3FFF:  # no A13-A0 wrap: the common case, kept inline
                self._addr = addr
            else:
                self._advance_addr()
            self._ctrl_pending = False
            return result
        if port == 1:
            return self._read_status_register()
        return 0xFF  # ports 2 and 3 (palette / indirect register) are write-only

    def _read_status_register(self) -> int:
        """Port 1: S#n selected by R#15. Reading also resets the port-99
        write latch (the second-byte flip-flop) on real V9938 hardware,
        regardless of which status register R#15 selects. Resetting it only
        for S#0 lets a latch desync (e.g. a write interrupted mid-sequence)
        persist forever, corrupting every subsequent R#nn / address write.
        """
        self._ctrl_pending = False
        sel = self.regs[15]
        if sel == 0:
            # S#0: bit7=F (frame flag), bit6=5S, bit5=C, bits4-0 = the 5th/9th
            # sprite number of the last 5S latch, kept while 5S is clear
            # (check_sprite_lines). A read during the display first checks
            # the lines up to the one the CPU runs in: begin_scanline(L)
            # runs at the end of line L, so that is display_line + 1, or 0
            # after the frame's last line. A vblank read checks nothing.
            line = self.display_line + 1
            if line == self.lines_per_frame:
                line = 0
            # The cheap marker test first: a poll on a line already checked
            # skips the display height (hot path for S#0 polling loops).
            if line >= self._sprite_check_line and line < self.display_height:
                self.check_sprite_lines(line + 1)
            result = self.status & 0xFF
            self.status &= ~(_S0_F | _S0_5S | _S0_C)  # clear F, 5S and C together
            self.update_irq()
            return result & 0xFF
        if sel == 1:
            result = self._s1_value()
            self._status1 &= ~_S1_FH  # reading S#1 clears FH
            if not self.regs[8] & _R8_LP:
                self._status1 &= ~_S1_FL  # and a latched FL once LP is 0
            self.update_irq()
            return result & 0xFF
        if sel == 2:
            # S#2 also reports the live horizontal/vertical retrace flags,
            # which software polls to time mid-screen register changes; bits
            # 2,3 always read as 1.
            s2 = self._status2 | _S2_RESERVED
            if self._line_cycle >= self.hr_start():
                s2 |= _S2_HR
            # VR: 1 from the end of the last display line until the end of
            # the second-last line of the frame, so 0 for the display lines
            # and the line before them (real HB-F1XD VREDGE.BAS and
            # HRSYNC3.BAS; matches openMSX's VR window). display_line is the
            # line whose begin_scanline() ran last, so it lags the running
            # line by one.
            line = self.display_line
            if self.display_height - 1 <= line < self.lines_per_frame - 2:
                s2 |= _S2_VR
            return s2
        # S#3-S#6: sprite collision X/Y, as reported by the sprite renderer
        # (Handbook Sec. 5.3.3). The unused high bits read as 1 (openMSX
        # VDP::peekStatusReg cases 3-6: `| 0xFE` / `| 0xFC`; the V9938 data book
        # shows S#4 as 1111111X8).
        if sel == 3:
            return self.collision_x & 0xFF
        if sel == 4:
            return ((self.collision_x >> 8) & 0x01) | 0xFE
        if sel == 5:
            # The read clears nothing; it takes the scan position, which
            # S#3-S#6 show from the next frame start (real HB-F1XD STATHI2,
            # STATHI3). openMSX zeroes the pair instead.
            self._take_scan_position()
            return self.collision_y & 0xFF
        if sel == 6:
            # S#6 = 1 1 1 1 1 1 EO Y8: bit 1 is the display field, the same EO
            # as S#2 bit 1. A real HB-F1XD reports it with R#8 LP clear
            # (2026-10-05), as the data book's status-register
            # summary shows; its sprite-collision section, the Handbook and
            # openMSX give collision Y bit 9 there, which would always be 0.
            return ((self.collision_y >> 8) & 0x01) | (self._status2 & _S2_EO) | 0xFC
        if sel == 7:
            # S#7 reads back the colour register, which holds the POINT
            # result or the dot an LMCM has staged. The read then sets the
            # transfer latch, as an R#44 write does (real SONY HB-F1XD,
            # CMDLATCH.BAS 2026-11-25; openMSX VDPCmdEngine::resetColor):
            # an LMCM fetches its next dot, an LMMC/HMMC takes CLR as its
            # next dot, and any other command leaves the latch set for a
            # later LMMC/HMMC. With no command running the read also clears
            # TR (V9938 data book LMCM note 1: "TR must be reset before the
            # command is executed. Read Status Register #7 ...").
            result = self.cmd_regs[12]
            self._cmd_transfer = True
            if not self._cmd_active:
                self._status2 &= ~_S2_TR
            elif self._cmd_code == _CMD_LMCM:
                self._advance_lmcm()
            elif self._cmd_code in (_CMD_HMMC, _CMD_LMMC):
                self._cmd_data_write(result)
            return result
        if sel == 8:
            return self._follow_running_x() & 0xFF
        if sel == 9:
            # Reading S#9 is the only thing that clears BD (openMSX VDP.cc
            # readStatusReg case 9 → resetBD); a SRCH that finds nothing
            # leaves the previous flag standing.
            # Bits 7-1 are unused and read as 1, also before any SRCH.
            result = (self._follow_running_x() >> 8) | 0xFE
            self._status2 &= ~_S2_BD
            return result
        return 0xFF  # non-existent status register

    # ------------------------------------------------------------------
    # Command engine helpers
    # ------------------------------------------------------------------

    def _cmd_geometry(self) -> tuple[int, int, int]:
        """Return (bytes_per_line, pixels_per_byte, bits_per_pixel) for the
        current screen mode, in CPU-linear byte units, independent of the
        display base register R#2; _vram_byte_addr maps the result to
        planar VRAM in GRAPHIC 6 and GRAPHIC 7.
        """
        r0 = self.regs[0]
        m3 = (r0 >> 1) & 1
        m4 = (r0 >> 2) & 1
        m5 = (r0 >> 3) & 1
        if m5 and m4:      # GRAPHIC 7 (SCREEN 8): 256 wide, 8 bpp
            return 256, 1, 8
        if m5 and m3:      # GRAPHIC 6 (SCREEN 7): 512 wide, 4 bpp
            return 256, 2, 4
        if m5:             # GRAPHIC 5 (SCREEN 6): 512 wide, 2 bpp
            return 128, 4, 2
        return _G4_LINE_BYTES, 2, 4   # GRAPHIC 4 (SCREEN 5): 256 wide, 4 bpp (default)

    def _cpu_vram_read(self) -> int:
        """The VRAM byte at the CPU address pointer (planar in GRAPHIC 6/7)."""
        if is_planar(self.regs[0]):
            return self.vram[planar_addr(self._addr)]
        return self.vram[self._addr]

    def _vram_byte_addr(self, x: int, y: int) -> int:
        """Physical VRAM byte address for command-engine pixel (x, y).

        The X byte offset wraps within its own row so a blit that runs past the
        right edge stays on its row instead of spilling into the next row.
        In-bounds pixels (x < screen width) are unaffected. GRAPHIC 6 and
        GRAPHIC 7 map the linear address to the planar one (is_planar).
        """
        addr = (y * self._cmd_bpl + (x // self._cmd_ppb) % self._cmd_bpl) & 0x1FFFF
        if (self.regs[0] & 0x0A) == 0x0A:  # is_planar, inline on the hot path
            return (addr >> 1) | ((addr & 1) << 16)  # planar_addr
        return addr

    def _vram_byte_addr_col(self, col: int, y: int) -> int:
        """Physical VRAM address of byte column `col` on row y (byte-unit
        commands), planar in GRAPHIC 6 and GRAPHIC 7."""
        addr = (y * self._cmd_bpl + col % self._cmd_bpl) & 0x1FFFF
        if (self.regs[0] & 0x0A) == 0x0A:  # is_planar, inline on the hot path
            return (addr >> 1) | ((addr & 1) << 16)  # planar_addr
        return addr

    def _vram_pixel_read(self, x: int, y: int) -> int:
        """Return the pixel value at (x, y) for the current screen mode."""
        byte = self.vram[self._vram_byte_addr(x, y)]
        shift = (self._cmd_ppb - 1 - (x % self._cmd_ppb)) * self._cmd_bpp
        return (byte >> shift) & ((1 << self._cmd_bpp) - 1)

    def _vram_pixel_write(self, x: int, y: int, color: int, log: int) -> None:
        """Write a pixel at (x, y) applying the V9938 LOG operation."""
        mask = (1 << self._cmd_bpp) - 1
        src = color & mask
        # _log_dot_write's tests, inline on the hot path.
        if (log & 0x7) > 4:  # undefined logical operation: no write (openMSX DummyOp)
            return
        if (log & 0x8) and src == 0:  # transparent: skip zero source pixels
            return
        addr = self._vram_byte_addr(x, y)
        existing = self.vram[addr]
        shift = (self._cmd_ppb - 1 - (x % self._cmd_ppb)) * self._cmd_bpp
        dst = (existing >> shift) & mask
        result = _apply_log(src, dst, log & 0x7, mask) & mask
        self.vram[addr] = (existing & ~(mask << shift) & 0xFF) | (result << shift)

    def _log_dot_write(self, addr: int, shift: int, mask: int, src: int, log: int) -> None:
        """Write dot `src` into the bits `mask << shift` of the byte at
        `addr` through LOG. An undefined logical operation writes nothing
        (openMSX DummyOp), and a T operation skips a source dot of 0."""
        if (log & 0x7) > 4:
            return
        if (log & 0x8) and src == 0:
            return
        old = self.vram[addr]
        result = _apply_log(src, (old >> shift) & mask, log & 0x7, mask) & mask
        self.vram[addr] = (old & ~(mask << shift) & 0xFF) | (result << shift)

    def _cmd_cycles(self, units: int, ny: int, cost_set: int) -> int:
        """CE duration of a timed block command (_cmd_code), in T-states:
        ny lines × (units × U + L) // 16 at the current line kind, (U, L)
        from the cost table of cost_set (in 1/16 T-state).

        units is per line: bytes for HMMV/HMMM/YMMM and dots for LMMV/LMMM
        in GRAPHIC 4-7, NX dots outside them. Both are kept for the
        rescale in begin_scanline, so a mode change does not change them.
        """
        self._cmd_line_units = units
        self._cmd_cost_set = cost_set
        return ny * self._line_total_on(self._line_kind) // 16

    def _dot_cmd_total(self, kind: int) -> int:
        """Time of the timed LINE or SRCH on a line of `kind`, in 1/16
        T-state: dots x U + minor steps x M + L (_LINE_COST16 and
        _SRCH_COST16)."""
        if self._cmd_code == _CMD_LINE:
            unit16, minor16, base16 = _LINE_COST16[kind]
        else:
            unit16, minor16, base16 = _SRCH_COST16[kind]
        return self._cmd_line_units * unit16 + self._cmd_minor_steps * minor16 + base16

    def _start_dot_cmd_time(self) -> None:
        """Hold CE for a LINE or SRCH in GRAPHIC 4-7 (real HB-F1XD
        CMDTIME8). _cmd_line_units and _cmd_minor_steps hold its dots and
        minor steps. VRAM, BD and S#8/S#9 are already final."""
        self._cmd_cost_set = _COST_SET_BITMAP
        self._cmd_active = True
        self._status2 |= _S2_CE
        self._cmd_remaining = self._dot_cmd_total(self._line_kind) // 16

    def _non_bitmap_cycles(self, units: int, lines: int) -> int:
        """CE duration of a timed block command outside GRAPHIC 4-7: units
        NX dots per line (clipped as in GRAPHIC 7), with the character or
        text costs of the mode at dispatch (real HB-F1XD CMDTIME4-6)."""
        return self._cmd_cycles(
            units, lines, _non_bitmap_cost_set(self.regs[1]))

    def _cmd_reg10(self, lo: int) -> int:
        """A coordinate register pair (R#32-R#43) as a 10-bit value."""
        return self.cmd_regs[lo] | ((self.cmd_regs[lo + 1] & 0x03) << 8)

    def _set_cmd_reg10(self, lo: int, value: int) -> None:
        """Write a coordinate register pair back, 10 bits wide.

        PORT-NOTE: `value` may be negative (NY - lines, SY/DY moved up past 0,
        a LINE that stops at y < 0), down to about -1024; it wraps modulo
        1024. A port computes it in a signed type and truncates to 10 bits.
        """
        value &= 0x3FF
        self.cmd_regs[lo] = value & 0xFF
        self.cmd_regs[lo + 1] = value >> 8

    def _write_back_lines(self, lines: int, ys: int, move_sy: bool, move_dy: bool) -> None:
        """Write back what `lines` finished lines leave in the registers.

        Each line moves SY and/or DY one line in the DIY direction and
        decrements NY (real SONY HB-F1XD, CMDREG.BAS 2026-11-25; openMSX
        moves the same registers). SX, DX and NX are not written back.
        """
        if move_sy:
            self._set_cmd_reg10(_REG_SY, self._cmd_reg10(_REG_SY) + lines * ys)
        if move_dy:
            self._set_cmd_reg10(_REG_DY, self._cmd_reg10(_REG_DY) + lines * ys)
        self._set_cmd_reg10(_REG_NY, self._cmd_reg10(_REG_NY) - lines)

    def _advance_transfer_x(self, step: int, move_sx: bool) -> bool:
        """Count `step` dots done on a CPU transfer's line and move its X
        (SX for LMCM, else DX) to the next dot; False at the line end.

        X moves by `step` dots in the current DIX direction (R#45 bit 2), so
        a DIX write turns the dot after the next one (real SONY HB-F1XD,
        CMDREG2.BAS 2026-12-11, for LMMC; openMSX executeLmmc / executeHmmc /
        executeLmcm for HMMC and LMCM). The line ends when its dot count is
        done or the next X leaves the line; X then stays where it is.

        PORT-NOTE: x is signed (DIX steps left past 0); compute it in a
        signed type, then range-check before storing it.
        """
        self._cmd_x += step
        if self._cmd_x >= self._cmd_nx:
            return False
        if self.cmd_regs[13] & _ARG_DIX:
            step = -step
        x = (self._cmd_sx if move_sx else self._cmd_dx) + step
        if x < 0 or x >= self._cmd_bpl * self._cmd_ppb:
            return False
        if move_sx:
            self._cmd_sx = x
        else:
            self._cmd_dx = x
        return True

    def _end_transfer_line(self, y_reg: int) -> bool:
        """Finish one line of a CPU transfer (LMMC/HMMC: DY, LMCM: SY).

        The lines left come from the current Y register, NY and DIY, so a
        write made during the transfer counts. Moves Y by the current DIY and
        NY on, and returns True when this was the last line.
        """
        diy = bool(self.cmd_regs[13] & _ARG_DIY)
        lines_left = _clip_ny(self._cmd_reg10(y_reg), self._cmd_reg10(_REG_NY), diy)
        self._write_back_lines(1, -1 if diy else 1,
                               move_sy=y_reg == _REG_SY, move_dy=y_reg == _REG_DY)
        self._cmd_x = 0
        self._cmd_y += 1
        self._cmd_ny = lines_left - 1
        if lines_left == 1:
            self._record_end_point()
        return lines_left == 1

    def _record_end_point(self) -> None:
        """Keep DX and DY as this command leaves them, for the next R#0 =
        0x0C command (_cmd_undefined_bitmap)."""
        regs = self.cmd_regs
        # DX is 9 bits (R#37 bit 0 only), not the 10-bit _cmd_reg10 pair.
        self._prev_dx = regs[4] | ((regs[5] & 0x01) << 8)
        self._prev_dy = self._cmd_reg10(_REG_DY)

    def _dispatch_command(self) -> None:
        """Execute or start the command written to R46 (cmd_regs[14]).

        Decodes the shared register geometry once into a _CmdOperands record,
        then delegates each command's own body to a private `_cmd_*` method.
        """
        r46 = self.cmd_regs[14]  # R#46: command byte (high nibble) + logic op (low)
        cmd = (r46 >> 4) & 0xF
        log = r46 & 0xF

        # Every command owns _cmd_code, not just the CPU-feed commands (HMMC/
        # LMMC/LMCM). The transfer handlers key off _cmd_code, so a completed
        # synchronous command (LMMV/LMMM/HMMV/HMMM/YMMM/LINE/SRCH) must overwrite
        # any stale HMMC/LMMC code, otherwise a later R#44 write is misrouted
        # into the transfer path and corrupts the just-drawn region.
        # A STOP keeps the X a running LMCM shows in S#8/S#9 (real HB-F1XD
        # CMDSCAN13: 69 FE after the STOP).
        lmcm_x = self._cmd_sx if self._cmd_active and self._cmd_code == _CMD_LMCM else -1
        self._cmd_code = cmd
        self._drop_follow()
        self._drop_line_follow()

        self._cmd_bpl, self._cmd_ppb, self._cmd_bpp = self._cmd_geometry()
        self._cmd_non_bitmap = not _is_command_mode(self.regs[0], self.regs[1])
        regs = self.cmd_regs
        arg = regs[13]
        dix = bool(arg & _ARG_DIX)
        diy = bool(arg & _ARG_DIY)
        ops = _CmdOperands(
            sx=regs[0] | ((regs[1] & 0x01) << 8),
            sy=regs[2] | ((regs[3] & 0x03) << 8),
            dx=regs[4] | ((regs[5] & 0x01) << 8),
            dy=regs[6] | ((regs[7] & 0x03) << 8),
            nx=regs[8] | ((regs[9] & 0x03) << 8),
            ny=regs[10] | ((regs[11] & 0x03) << 8),
            clr=regs[12],
            arg=arg,
            log=log,
            dix=dix,
            diy=diy,
            xs=-1 if dix else 1,  # DIX: 1 = leftward
            ys=-1 if diy else 1,  # DIY: 1 = upward
            src_ext=bool(arg & _ARG_MXS),  # source in (absent) expansion RAM
            dst_ext=bool(arg & _ARG_MXD),  # destination in (absent) expansion RAM
            sw=self._cmd_bpl * self._cmd_ppb,  # screen width in dots
            px_mask=(1 << self._cmd_bpp) - 1,
        )

        self._cmd_active = False
        # A delay left by an overridden HMMC/LMMC must not re-assert TR in the
        # middle of this command (tick() re-asserts TR only while a command is
        # active).
        self._tr_delay = 0
        self._status2 &= ~_S2_CE  # completion leaves TR alone (openMSX commandDone)

        # Commands are only defined in the bitmap modes (Handbook Sec. 6.2).
        # Anywhere else every command still acts on a real HB-F1XD, one byte
        # or dot per line (_dispatch_non_bitmap). Codes 1-3 are reserved
        # and behave as STOP, as does STOP itself.
        if cmd == _CMD_ABRT or cmd < _CMD_POINT:
            self._cmd_code = _CMD_ABRT
            self._cmd_remaining = 0
            if lmcm_x >= 0:
                self._status8 = lmcm_x & 0xFF
                self._status9 = 0xFE | ((lmcm_x >> 8) & 0x01)
            return
        # Every other command loads SX into what S#8/S#9 read, in every mode
        # and with bit 0 kept for the byte commands; SRCH then overwrites it
        # with its result. STOP, the reserved codes and an R#32/R#33 write
        # alone leave it (real SONY HB-F1XD, CMDSCAN8/CMDSCAN9 2026-12-07).
        self._status8 = ops.sx & 0xFF
        self._status9 = 0xFE | ((ops.sx >> 8) & 0x01)
        self._run_command(cmd, ops)
        self._record_end_point()

    def _run_command(self, cmd: int, ops: _CmdOperands) -> None:
        """Run a dispatched command (not STOP or a reserved code)."""
        if self._cmd_non_bitmap:
            self._dispatch_non_bitmap(cmd, ops)
            return
        undefined = (self.regs[0] & _R0_MODE) == _R0_M5 | _R0_M4
        if undefined and cmd in (_CMD_PSET, _CMD_LMMV, _CMD_HMMV):
            self._cmd_undefined_bitmap(cmd, ops)
            return

        if cmd == _CMD_POINT:
            self._cmd_point(ops)
        elif cmd == _CMD_PSET:
            self._cmd_pset(ops)
        elif cmd == _CMD_SRCH:
            self._cmd_srch(ops)
            self._start_dot_cmd_time()
        elif cmd == _CMD_LINE:
            # LINE leaves DY at the Y of its last step (openMSX executeLine
            # moves DY as it draws); NY keeps its value.
            self._set_cmd_reg10(_REG_DY, self._draw_line(ops, non_bitmap=False))
            self._start_dot_cmd_time()
        elif cmd == _CMD_LMCM:
            self._cmd_lmcm(ops)
        elif cmd == _CMD_LMMV:
            self._cmd_lmmv(ops)
        elif cmd == _CMD_LMMM:
            self._cmd_lmmm(ops)
        elif cmd == _CMD_HMMV:
            self._cmd_hmmv(ops)
        elif cmd == _CMD_HMMM:
            self._cmd_hmmm(ops)
        elif cmd == _CMD_YMMM:
            self._cmd_ymmm(ops)
        else:
            # HMMC (0xF) or LMMC (0xB): CPU-feed transfer.
            self._cmd_cpu_feed(cmd, ops)

    def _cmd_undefined_bitmap(self, cmd: int, ops: _CmdOperands) -> None:
        """PSET, LMMV or HMMV with R#0 = 0x0C (M5 and M4, no M3).

        A real SONY HB-F1XD (R0CMD2, R0CMD3) writes one byte per line in
        GRAPHIC 4 geometry, at the X the previous command left in DX and
        with Y bit 0 from the DY it left: every dot of a line lands in that
        byte. PSET and LMMV write the colour's low nibble, HMMV the byte.
        Clipping, write-back and time are those of the GRAPHIC 7 path. The
        logical operation is applied once per line (XOR with several dots
        is not measured).
        """
        if cmd == _CMD_PSET:
            if not ops.dst_ext:
                self._undefined_bitmap_nibble_write(ops.dy, ops.clr, ops.log)
            return
        lines = _clip_ny(ops.dy, ops.ny, ops.diy)
        if cmd == _CMD_LMMV:
            units = _clip_nx_dot(ops.dx, ops.nx, ops.dix, ops.sw)
        else:
            units = _clip_nx_byte(ops.dx, ops.nx, ops.dix, self._cmd_ppb, self._cmd_bpl)
        if not ops.dst_ext and units:
            for row in range(lines):
                y = ops.dy + row * ops.ys
                if cmd == _CMD_LMMV:
                    self._undefined_bitmap_nibble_write(y, ops.clr, ops.log)
                else:
                    self.vram[self._undefined_bitmap_addr(y)] = ops.clr
        self._write_back_lines(lines, ops.ys, move_sy=False, move_dy=True)
        self._cmd_active = True
        self._status2 |= _S2_CE
        self._cmd_remaining = self._cmd_cycles(units, lines, _COST_SET_BITMAP)

    def _undefined_bitmap_addr(self, y: int) -> int:
        """The byte an R#0 = 0x0C command writes for line y: GRAPHIC 4
        geometry at the previous DX, Y bit 0 from the previous DY."""
        row = (y & 0x3FE) | (self._prev_dy & 0x01)
        return (row * _G4_LINE_BYTES + (self._prev_dx >> 1)) & 0x1FFFF

    def _undefined_bitmap_nibble_write(self, y: int, color: int, log: int) -> None:
        """Write the colour's low nibble at line y's byte, high nibble for
        an even previous DX, with the LOG rules of _vram_pixel_write."""
        shift = 0 if self._prev_dx & 1 else 4
        self._log_dot_write(self._undefined_bitmap_addr(y), shift, 0x0F, color & 0x0F, log)

    def _dispatch_non_bitmap(self, cmd: int, ops: _CmdOperands) -> None:
        """Run a command outside GRAPHIC 4-7.

        A real SONY HB-F1XD (CMDSCAN2-5) writes VRAM for HMMV, PSET, LMMV,
        LMMM, LINE, HMMM and YMMM there, one byte or dot per line at
        _non_bitmap_line_addr(Y); DX, SX and NX do not change which byte is
        written, but NX (clipped as in GRAPHIC 7) sets the time. POINT, SRCH,
        LMCM, LMMC and HMMC (CMDSCAN6) run their GRAPHIC 4 paths, which read
        and write the line byte while _cmd_non_bitmap is set (_cmd_dot_read,
        _cmd_data_write); HMMC writes NX - 1 bytes per line, at least one
        (_non_bitmap_hmmc_bytes). openMSX ends every
        command there at once.
        """
        if cmd == _CMD_POINT:
            self._cmd_point(ops)
        elif cmd == _CMD_SRCH:
            self._cmd_srch(ops)
        elif cmd == _CMD_LMCM:
            self._cmd_lmcm(ops)
        elif cmd in (_CMD_LMMC, _CMD_HMMC):
            self._cmd_cpu_feed(cmd, ops)
        elif cmd == _CMD_HMMV:
            self._cmd_hmmv_non_bitmap(ops)
        elif cmd == _CMD_PSET:
            if not ops.dst_ext:
                self._non_bitmap_dot_write(ops.dy, ops.clr, ops.log)
        elif cmd == _CMD_LMMV:
            self._cmd_lmmv_non_bitmap(ops)
        elif cmd == _CMD_LMMM:
            self._cmd_lmmm_non_bitmap(ops)
        elif cmd == _CMD_LINE:
            self._set_cmd_reg10(_REG_DY, self._draw_line(ops, non_bitmap=True))
        elif cmd == _CMD_HMMM:
            self._cmd_byte_copy_non_bitmap(
                ops, _clip_nx_dot_pair(ops.sx, ops.dx, ops.nx, ops.dix, _NON_BITMAP_DOTS))
        elif cmd == _CMD_YMMM:
            self._cmd_byte_copy_non_bitmap(
                ops, _clip_nx_dot(ops.dx, 0, ops.dix, _NON_BITMAP_DOTS))

    def _cmd_dot_read(self, x: int, y: int) -> int:
        """The source dot of POINT, SRCH and LMCM at (x, y). Outside GRAPHIC
        4-7 it is bits 7-6 of line y's byte for every x (real HB-F1XD
        CMDSCAN6: 0xA5 reads 2, 0x5A reads 1)."""
        if self._cmd_non_bitmap:
            return (self.vram[_non_bitmap_line_addr(y)] >> 6) & 0x03
        return self._vram_pixel_read(x, y)

    def _ext_dot(self, x: int) -> int:
        """The source dot at x of an MXS read (absent expansion RAM): in
        GRAPHIC 4-7 the dot at x of the byte _EXT_RAM_READ, as
        _vram_pixel_read takes it from a VRAM byte; outside, 0xFF (the
        caller masks it)."""
        if self._cmd_non_bitmap:
            return 0xFF
        shift = (self._cmd_ppb - 1 - (x % self._cmd_ppb)) * self._cmd_bpp
        return (_EXT_RAM_READ >> shift) & ((1 << self._cmd_bpp) - 1)

    def _non_bitmap_dot_write(self, y: int, colour: int, log: int) -> None:
        """Write one dot of line y outside GRAPHIC 4-7.

        The dot is bits 7-4 of the line's byte and the source dot is
        (colour & 3) << 2 (real HB-F1XD CMDSCAN4/CMDSCAN5); LOG then applies
        at 4-bit width, and a T operation skips a source dot of 0.
        """
        self._log_dot_write(_non_bitmap_line_addr(y), 4, 0x0F, (colour & 0x03) << 2, log)

    def _cmd_lmmv_non_bitmap(self, ops: _CmdOperands) -> None:
        """LMMV outside GRAPHIC 4-7: the CLR dot written once for each of the
        NX dots of a line (clipped as for the time), all to the line's byte
        (real HB-F1XD CMDSCAN11: XOR NX 1, 2, 3 on 0x55 gives 95, 55, 95).

        Every write of a line hits the same byte, so only XOR depends on the
        count: it is applied units & 1 times, every other operation once.
        """
        dy = ops.dy
        ys = ops.ys
        lines = _clip_ny(dy, ops.ny, ops.diy)
        units = _clip_nx_dot(ops.dx, ops.nx, ops.dix, _NON_BITMAP_DOTS)
        writes = units & 1 if (ops.log & 0x7) == 3 else 1
        if not ops.dst_ext and writes:
            for row in range(lines):
                self._non_bitmap_dot_write(dy + row * ys, ops.clr, ops.log)
        self._write_back_lines(lines, ys, move_sy=False, move_dy=True)
        self._cmd_active = True
        self._status2 |= _S2_CE
        self._cmd_remaining = self._non_bitmap_cycles(units, lines)

    def _cmd_lmmm_non_bitmap(self, ops: _CmdOperands) -> None:
        """LMMM outside GRAPHIC 4-7: the SY line's dot to the DY line's dot,
        one per line (SX, DX, NX ignored). The source dot is bits 7-6 of the
        SY line's byte, as POINT reads it (real SONY HB-F1XD CMDSCAN12: FF
        30 C0 0C 03 A5 give C0 00 C0 00 00 80)."""
        sy = ops.sy
        dy = ops.dy
        ys = ops.ys
        lines = _clip_ny_pair(sy, dy, ops.ny, ops.diy)
        if not ops.dst_ext:
            for row in range(lines):
                src = 0xF if ops.src_ext else self.vram[_non_bitmap_line_addr(sy + row * ys)] >> 6
                self._non_bitmap_dot_write(dy + row * ys, src, ops.log)
        self._write_back_lines(lines, ys, move_sy=True, move_dy=True)
        self._cmd_active = True
        self._status2 |= _S2_CE
        self._cmd_remaining = self._non_bitmap_cycles(
            _clip_nx_dot_pair(ops.sx, ops.dx, ops.nx, ops.dix, _NON_BITMAP_DOTS), lines)

    def _cmd_byte_copy_non_bitmap(self, ops: _CmdOperands,
                                  units: int) -> None:
        """HMMM and YMMM outside GRAPHIC 4-7: the SY line's byte to the DY
        line's byte, one per line, timed for `units` dots per line."""
        sy = ops.sy
        dy = ops.dy
        ys = ops.ys
        lines = _clip_ny_pair(sy, dy, ops.ny, ops.diy)
        if not ops.dst_ext:
            for row in range(lines):
                src = 0xFF if ops.src_ext else self.vram[_non_bitmap_line_addr(sy + row * ys)]
                self.vram[_non_bitmap_line_addr(dy + row * ys)] = src
        self._write_back_lines(lines, ys, move_sy=True, move_dy=True)
        self._cmd_active = True
        self._status2 |= _S2_CE
        self._cmd_remaining = self._non_bitmap_cycles(units, lines)

    def _cmd_point(self, ops: _CmdOperands) -> None:
        sx = ops.sx
        sy = ops.sy
        src_ext = ops.src_ext
        px_mask = ops.px_mask
        # The sampled dot lands in the colour register, where S#7 reads it.
        # An MXS source (absent expansion RAM) reads the dot of _ext_dot: on
        # a real SONY HB-F1XD the value is not stable (SCREEN 5, 2026-10-07:
        # 0x00, 0x0F, 0x0D), and 0x0D is the dot 0 of _EXT_RAM_READ.
        # openMSX gives an unmasked 0xFF.
        self.cmd_regs[12] = (self._ext_dot(sx) if src_ext
                             else self._cmd_dot_read(sx, sy)) & px_mask

    def _cmd_pset(self, ops: _CmdOperands) -> None:
        dx = ops.dx
        dy = ops.dy
        clr = ops.clr
        log = ops.log
        dst_ext = ops.dst_ext
        px_mask = ops.px_mask
        if not dst_ext:
            self._vram_pixel_write(dx, dy, clr & px_mask, log)

    def _cmd_srch(self, ops: _CmdOperands) -> None:
        sx = ops.sx
        sy = ops.sy
        clr = ops.clr
        arg = ops.arg
        xs = ops.xs
        sw = ops.sw
        src_ext = ops.src_ext
        px_mask = ops.px_mask
        stop_on_ne = bool(arg & _ARG_EQ)
        clr_px = clr & px_mask
        # The dot at X is tested before the edge, so an SX of 256-511 in a
        # 256-dot mode tests the origin dot once (the dot read wraps X to
        # the line), then steps out: real HB-F1XD SRCHX, as openMSX.
        x = sx
        found = False
        tested = 0
        while True:
            tested += 1
            pix = self._ext_dot(x) if src_ext else self._cmd_dot_read(x, sy)
            hit = (pix != clr_px) if stop_on_ne else (pix == clr_px)
            if hit:
                found = True
                break
            x += xs
            if x < 0 or x >= sw:
                break
        # Result X coordinate goes to S#8/S#9; S#9 upper bits read as 1.
        # Hardware exposes the scan counter whether or not the colour was
        # found. BD is only ever SET here: a search that runs into the
        # border leaves it untouched, and only an S#9 read clears it.
        self._status8 = x & 0xFF
        self._status9 = 0xFE | ((x >> 8) & 0x01)
        if found:
            self._status2 |= _S2_BD
        self._cmd_line_units = tested
        self._cmd_minor_steps = 0

    def _cmd_lmcm(self, ops: _CmdOperands) -> None:
        sx = ops.sx
        sy = ops.sy
        nx = ops.nx
        ny = ops.ny
        dix = ops.dix
        diy = ops.diy
        sw = ops.sw
        self._cmd_sx = sx
        self._cmd_sy = sy
        self._cmd_nx = _clip_nx_dot(sx, nx, dix, sw)
        self._cmd_ny = _clip_ny(sy, ny, diy)
        self._cmd_x = 0
        self._cmd_y = 0
        self._cmd_active = True
        self._cmd_remaining = 0
        self._status2 |= _S2_CE | _S2_TR
        # The first dot is fetched at once (openMSX startLmcm sets its
        # transfer flag); every S#7 read takes one and stages the next. A
        # one-dot LMCM completes here: its first dot is also its last. The
        # fetch consumes the transfer latch, so it is empty afterwards.
        self._advance_lmcm()

    def _cmd_lmmv(self, ops: _CmdOperands) -> None:
        dx = ops.dx
        dy = ops.dy
        nx = ops.nx
        ny = ops.ny
        dix = ops.dix
        diy = ops.diy
        xs = ops.xs
        ys = ops.ys
        sw = ops.sw
        clr = ops.clr
        log = ops.log
        dst_ext = ops.dst_ext
        px_mask = ops.px_mask
        actual_nx = _clip_nx_dot(dx, nx, dix, sw)
        actual_ny = _clip_ny(dy, ny, diy)
        clr_px = clr & px_mask
        if not dst_ext:
            self._start_follow(_CMD_LMMV, ops, dx, actual_nx, actual_ny, clr_px)
        if not dst_ext:
            for row in range(actual_ny):
                yy = dy + row * ys
                for col in range(actual_nx):
                    self._vram_pixel_write(dx + col * xs, yy, clr_px, log)
        self._write_back_lines(actual_ny, ys, move_sy=False, move_dy=True)
        self._cmd_active = True
        self._status2 |= _S2_CE
        self._cmd_remaining = self._cmd_cycles(actual_nx, actual_ny, _COST_SET_BITMAP)

    def _cmd_lmmm(self, ops: _CmdOperands) -> None:
        sx = ops.sx
        sy = ops.sy
        dx = ops.dx
        dy = ops.dy
        nx = ops.nx
        ny = ops.ny
        dix = ops.dix
        diy = ops.diy
        xs = ops.xs
        ys = ops.ys
        sw = ops.sw
        log = ops.log
        src_ext = ops.src_ext
        dst_ext = ops.dst_ext
        actual_nx = _clip_nx_dot_pair(sx, dx, nx, dix, sw)
        actual_ny = _clip_ny_pair(sy, dy, ny, diy)
        if not dst_ext and not src_ext:
            self._start_follow(_CMD_LMMM, ops, dx, actual_nx, actual_ny, 0)
        if not dst_ext:
            for row in range(actual_ny):
                syy = sy + row * ys
                dyy = dy + row * ys
                for col in range(actual_nx):
                    src_pix = (self._ext_dot(sx + col * xs) if src_ext
                               else self._vram_pixel_read(sx + col * xs, syy))
                    self._vram_pixel_write(dx + col * xs, dyy, src_pix, log)
        self._write_back_lines(actual_ny, ys, move_sy=True, move_dy=True)
        self._cmd_active = True
        self._status2 |= _S2_CE
        self._cmd_remaining = self._cmd_cycles(actual_nx, actual_ny, _COST_SET_BITMAP)

    def _cmd_hmmv(self, ops: _CmdOperands) -> None:
        dx = ops.dx
        dy = ops.dy
        nx = ops.nx
        ny = ops.ny
        dix = ops.dix
        diy = ops.diy
        xs = ops.xs
        ys = ops.ys
        clr = ops.clr
        dst_ext = ops.dst_ext
        # Byte-unit: NX is truncated to whole bytes and the engine walks
        # byte columns, so an NX that is not a multiple of ppb covers fewer
        # dots rather than part-writing an extra byte.
        byte_cols = _clip_nx_byte(dx, nx, dix, self._cmd_ppb, self._cmd_bpl)
        actual_ny = _clip_ny(dy, ny, diy)
        start_col = dx // self._cmd_ppb
        if not dst_ext:
            self._start_follow(_CMD_HMMV, ops, start_col, byte_cols, actual_ny, clr)
        if not dst_ext:
            # _vram_byte_addr_col inlined (hot path): R#0 cannot change
            # while this loop runs, so the planar test is made once.
            vram = self.vram
            bpl = self._cmd_bpl
            planar = is_planar(self.regs[0])
            for row in range(actual_ny):
                row_base = (dy + row * ys) * bpl
                for c in range(byte_cols):
                    addr = (row_base + (start_col + c * xs) % bpl) & 0x1FFFF
                    if planar:
                        addr = (addr >> 1) | ((addr & 1) << 16)
                    vram[addr] = clr
        self._write_back_lines(actual_ny, ys, move_sy=False, move_dy=True)
        self._cmd_active = True
        self._status2 |= _S2_CE
        self._cmd_remaining = self._cmd_cycles(byte_cols, actual_ny, _COST_SET_BITMAP)

    # ------------------------------------------------------------------
    # Followed block commands: register writes and mode switches
    # ------------------------------------------------------------------

    def _start_follow(self, cmd: int, ops: _CmdOperands, col: int, cols: int,
                      rows: int, clr: int) -> None:
        """Make the dispatched block command a followed command, before it
        writes VRAM: one piece from the dispatch registers (`col`, `cols`
        and `rows` clipped by the caller) and a copy of the VRAM pages of
        its lines. Only a command dispatched in GRAPHIC 4 or 5 (128-byte
        lines) follows R#0 and R#1 (_follow_mode)."""
        bpl = self._cmd_bpl
        self._follow = _BlockFollow(
            cmd=cmd, ppb=self._cmd_ppb, bpl=bpl, planar=is_planar(self.regs[0]),
            mode=bpl == _FOLLOW_LINE_BYTES and cmd != _CMD_LMMM and cmd != _CMD_YMMM,
            xs=ops.xs, ys=ops.ys, clr=clr, log=ops.log, rows=rows,
            p_start=[0], p_skip=[0], p_line=[0], p_col=[col], p_cols=[cols],
            p_sx=[ops.sx], p_dy=[ops.dy], p_sy=[ops.sy], p_ny=[ops.ny & 0x3FF])
        self._follow_save_lines(ops.dy, rows)
        # The segment lists are reused for the machine's life (see the
        # field PORT-NOTE): cleared, not rebound.
        self._follow_seg_start.clear()
        self._follow_seg_rule.clear()
        self._follow_seg_low.clear()
        self._follow_seg_start.append(0)  # bitmap from the first unit
        self._follow_seg_rule.append(_SEG_BITMAP)
        self._follow_seg_low.append(0)
        self._follow_active = True

    def _drop_follow(self) -> None:
        if not self._follow_active:
            return
        self._follow_active = False
        self._follow = _BlockFollow()
        self._follow_clear_pages()
        self._follow_seg_start.clear()
        self._follow_seg_rule.clear()
        self._follow_seg_low.clear()

    def _snapshot_follow(self) -> V9938FollowState:
        follow = self._follow
        pages: list[int] = []
        copy = bytearray()
        if self._follow_active:  # else the pages are a followed LINE's
            pages = sorted(self._follow_pages)
            for page in pages:
                copy += self._follow_copy[page << 8:(page + 1) << 8]
        return {
            "active": self._follow_active, "cmd": follow.cmd,
            "ppb": follow.ppb, "bpl": follow.bpl, "planar": follow.planar,
            "mode": follow.mode, "xs": follow.xs, "ys": follow.ys,
            "clr": follow.clr, "log": follow.log, "rows": follow.rows,
            "steered": follow.steered,
            "p_start": list(follow.p_start), "p_skip": list(follow.p_skip),
            "p_line": list(follow.p_line), "p_col": list(follow.p_col),
            "p_cols": list(follow.p_cols), "p_sx": list(follow.p_sx),
            "p_dy": list(follow.p_dy), "p_sy": list(follow.p_sy),
            "p_ny": list(follow.p_ny),
            "pages": pages, "copy": copy,
            "seg_start": list(self._follow_seg_start),
            "seg_rule": list(self._follow_seg_rule),
            "seg_low": list(self._follow_seg_low),
        }

    def _restore_follow(self, saved: V9938FollowState) -> None:
        self._follow_active = saved["active"]
        self._follow = _BlockFollow(
            cmd=saved["cmd"], ppb=saved["ppb"], bpl=saved["bpl"],
            planar=saved["planar"], mode=saved["mode"], xs=saved["xs"],
            ys=saved["ys"], clr=saved["clr"], log=saved["log"],
            rows=saved["rows"], steered=saved["steered"],
            p_start=list(saved["p_start"]), p_skip=list(saved["p_skip"]),
            p_line=list(saved["p_line"]), p_col=list(saved["p_col"]),
            p_cols=list(saved["p_cols"]), p_sx=list(saved["p_sx"]),
            p_dy=list(saved["p_dy"]), p_sy=list(saved["p_sy"]),
            p_ny=list(saved["p_ny"]),
        )
        self._follow_clear_pages()
        copy = saved["copy"]
        pages = saved["pages"]
        for k in range(len(pages)):
            page = pages[k]
            self._follow_copy[page << 8:(page + 1) << 8] = copy[k << 8:(k + 1) << 8]
            self._follow_saved[page] = 1
            self._follow_pages.append(page)
        self._follow_seg_start = list(saved["seg_start"])
        self._follow_seg_rule = list(saved["seg_rule"])
        self._follow_seg_low = list(saved["seg_low"])

    # --- The undo copy --------------------------------------------------

    def _follow_clear_pages(self) -> None:
        saved = self._follow_saved
        for page in self._follow_pages:
            saved[page] = 0
        self._follow_pages.clear()

    def _follow_save_pages(self, first: int, last: int) -> None:
        """Copy VRAM pages first..last that are not copied yet."""
        saved = self._follow_saved
        copy = self._follow_copy
        vram = memoryview(self.vram)
        for page in range(first, last + 1):
            if not saved[page]:
                base = page << 8
                copy[base:base + 256] = vram[base:base + 256]
                saved[page] = 1
                self._follow_pages.append(page)

    def _follow_save_line_span(self, first: int, last: int) -> None:
        """Copy the pages of lines first..last (no wrap between them)."""
        follow = self._follow
        if follow.planar:  # a 256-byte line is 128 bytes in each bank
            self._follow_save_pages(first >> 1, last >> 1)
            half = _FOLLOW_PAGES >> 1
            self._follow_save_pages(half + (first >> 1), half + (last >> 1))
            return
        bpl = follow.bpl
        self._follow_save_pages((first * bpl) >> 8, ((last + 1) * bpl - 1) >> 8)

    def _follow_save_lines(self, y: int, count: int) -> None:
        """Copy the pages of `count` lines from line y in the DIY
        direction: the VRAM as it is before the command writes them. A
        line number wraps where its address passes 128 KB."""
        follow = self._follow
        lines = _VRAM_SIZE // follow.bpl  # 1024 or 512
        if count >= lines:
            self._follow_save_pages(0, _FOLLOW_PAGES - 1)
            return
        last = y + (count - 1) * follow.ys
        low = (y if y < last else last) % lines
        high = (last if y < last else y) % lines
        if low <= high:
            self._follow_save_line_span(low, high)
        else:
            self._follow_save_line_span(low, lines - 1)
            self._follow_save_line_span(0, high)

    def _follow_save_from(self, k: int) -> None:
        """Copy the pages of the lines of pieces k and later."""
        follow = self._follow
        count = len(follow.p_start)
        for j in range(k, count):
            if j + 1 < count:
                end = follow.p_line[j + 1] + (1 if follow.p_skip[j + 1] else 0)
            else:
                end = follow.rows
            self._follow_save_lines(follow.p_dy[j], end - follow.p_line[j])

    def _follow_restore_pages(self) -> None:
        copy = memoryview(self._follow_copy)
        for page in self._follow_pages:
            base = page << 8
            self.vram[base:base + 256] = copy[base:base + 256]

    # --- Units and pieces -----------------------------------------------

    def _follow_total(self) -> int:
        """The units of the followed command."""
        follow = self._follow
        last = len(follow.p_start) - 1
        return (follow.p_start[last] - follow.p_skip[last]
                + (follow.rows - follow.p_line[last]) * follow.p_cols[last])

    def _follow_piece(self, index: int) -> int:
        """The piece that holds unit `index`."""
        starts = self._follow.p_start
        k = len(starts) - 1
        while k > 0 and starts[k] > index:
            k -= 1
        return k

    def _follow_row_col(self, k: int, index: int) -> tuple[int, int]:
        """The line in piece k (0 = its first line) and the column in that
        line of unit `index`."""
        follow = self._follow
        pos = follow.p_skip[k] + index - follow.p_start[k]
        cols = follow.p_cols[k]
        return pos // cols, pos % cols

    def _follow_spans(self, lo: int, hi: int) -> list[tuple[int, int, int]]:
        """Units lo..hi-1 as runs on one line of one piece: (piece, first
        unit, end unit)."""
        follow = self._follow
        starts = follow.p_start
        count = len(starts)
        spans: list[tuple[int, int, int]] = []
        k = self._follow_piece(lo)
        index = lo
        while index < hi:
            while k + 1 < count and starts[k + 1] <= index:
                k += 1
            cols = follow.p_cols[k]
            end = index + cols - (follow.p_skip[k] + index - starts[k]) % cols
            if k + 1 < count and starts[k + 1] < end:
                end = starts[k + 1]
            if end > hi:
                end = hi
            spans.append((k, index, end))
            index = end
        return spans

    def _follow_addr(self, col: int, y: int) -> int:
        """The VRAM address of byte column `col` on line y in the dispatch
        geometry (planar in GRAPHIC 6 and 7)."""
        follow = self._follow
        addr = (y * follow.bpl + col % follow.bpl) & 0x1FFFF
        if follow.planar:
            return (addr >> 1) | ((addr & 1) << 16)
        return addr

    def _follow_dots(self) -> bool:
        """True when the followed command works in dots (LMMV, LMMM)."""
        cmd = self._follow.cmd
        return cmd == _CMD_LMMV or cmd == _CMD_LMMM

    def _follow_unit_addr(self, x: int, y: int) -> int:
        """The VRAM address of the unit at X x (dot or byte column) on line y."""
        if self._follow_dots():
            return self._follow_addr(x // self._follow.ppb, y)
        return self._follow_addr(x, y)

    def _follow_index_xy(self, index: int) -> tuple[int, int]:
        """The X (dot or byte column) and line Y of unit `index`."""
        follow = self._follow
        k = self._follow_piece(index)
        row, col = self._follow_row_col(k, index)
        return follow.p_col[k] + col * follow.xs, follow.p_dy[k] + row * follow.ys

    def _follow_dot_read(self, x: int, y: int) -> int:
        """The dot at (x, y) in the dispatch geometry."""
        ppb = self._follow.ppb
        bpp = 8 // ppb
        shift = (ppb - 1 - x % ppb) * bpp
        return (self.vram[self._follow_addr(x // ppb, y)] >> shift) & ((1 << bpp) - 1)

    def _follow_dot_write(self, addr: int, x: int, color: int, log: int) -> None:
        """Write a dot of X `x` into the byte at `addr`, with the LOG rules
        of _vram_pixel_write in the dispatch geometry."""
        ppb = self._follow.ppb
        bpp = 8 // ppb
        shift = (ppb - 1 - x % ppb) * bpp
        self._log_dot_write(addr, shift, (1 << bpp) - 1, color, log)

    def _follow_put(self, k: int, row: int, col: int, addr: int, x: int) -> None:
        """Write the unit at line `row`, column `col` of piece k at `addr`:
        HMMV CLR, HMMM and YMMM its source byte, LMMV CLR and LMMM its source
        dot as the dot of X `x` through LOG."""
        follow = self._follow
        cmd = follow.cmd
        if cmd == _CMD_HMMV:
            self.vram[addr] = follow.clr
            return
        if cmd == _CMD_LMMV:
            self._follow_dot_write(addr, x, follow.clr, follow.log)
            return
        sy = follow.p_sy[k] + row * follow.ys
        if cmd == _CMD_LMMM:
            dot = self._follow_dot_read(follow.p_sx[k] + col * follow.xs, sy)
            self._follow_dot_write(addr, x, dot, follow.log)
            return
        if cmd == _CMD_HMMM:
            source = follow.p_sx[k] // follow.ppb + col * follow.xs
        else:  # YMMM: the source byte is in the destination's column
            source = follow.p_col[k] + col * follow.xs
        self.vram[addr] = self.vram[self._follow_addr(source, sy)]

    def _follow_write_span(self, k: int, lo: int, hi: int) -> None:
        """Write units lo..hi-1, all on one line of piece k, by the bitmap
        rule."""
        follow = self._follow
        row, col = self._follow_row_col(k, lo)
        y = follow.p_dy[k] + row * follow.ys
        for i in range(hi - lo):
            x = follow.p_col[k] + (col + i) * follow.xs
            self._follow_put(k, row, col + i, self._follow_unit_addr(x, y), x)

    def _follow_write_units(self, lo: int, hi: int) -> None:
        for k, first, end in self._follow_spans(lo, hi):
            self._follow_write_span(k, first, end)

    # --- Time -----------------------------------------------------------

    def _follow_line_time(self, cols: int) -> int:
        """The time of a followed line of `cols` units on the current line
        kind and cost set, in 1/16 T-state."""
        follow = self._follow
        unit16, line16 = _cost16_of(follow.cmd, self._cmd_cost_set)[self._line_kind]
        units = _follow_line_units(follow.cmd, cols, follow.ppb, self._cmd_cost_set)
        return units * unit16 + line16

    def _follow_time_after(self, line: int) -> int:
        """The time of the lines after `line`, in 1/16 T-state. A line that
        two pieces share counts in the later one (both have its width)."""
        follow = self._follow
        count = len(follow.p_start)
        total = 0
        for k in range(count):
            end = follow.p_line[k + 1] if k + 1 < count else follow.rows
            first = follow.p_line[k]
            if first <= line:
                first = line + 1
            if end > first:
                total += (end - first) * self._follow_line_time(follow.p_cols[k])
        return total

    def _follow_units_done(self) -> int:
        """The units the followed command has reached, from its time left:
        a line's time is spread evenly over its units."""
        follow = self._follow
        total = self._follow_total()
        if self._cmd_remaining <= 0:
            return total
        count = len(follow.p_start)
        # PORT-NOTE: the products need 64 bits.
        if count == 1:
            cols = follow.p_cols[0]
            line_total = self._cmd_line_total()
            left = (self._cmd_remaining * 16 * cols + line_total - 1) // line_total
            return 0 if left >= total else total - left
        # Pieces of several widths: walk back from the last line.
        time16 = self._cmd_remaining * 16
        left = 0
        end = follow.rows
        for k in range(count - 1, -1, -1):
            cols = follow.p_cols[k]
            line_time = self._follow_line_time(cols)
            lines = end - follow.p_line[k]
            if time16 > lines * line_time:
                time16 -= lines * line_time
                left += lines * cols
                end = follow.p_line[k]
                continue
            left += (time16 * cols + line_time - 1) // line_time
            break
        return 0 if left >= total else total - left

    def _follow_remaining_from(self, done: int) -> int:
        """The T-states of units done.. on the current line kind and cost
        set (rounded up, at least 1: CE must still clear)."""
        follow = self._follow
        k = self._follow_piece(done)
        row, col = self._follow_row_col(k, done)
        cols = follow.p_cols[k]
        line_time = self._follow_line_time(cols)
        part = ((cols - col) * line_time + cols - 1) // cols
        time16 = part + self._follow_time_after(follow.p_line[k] + row)
        return max(1, (time16 + 15) // 16)

    def _follow_retime(self, kind: int) -> None:
        """Move the time left of a followed command whose pieces differ in
        width to line kind `kind`, from the units reached (begin_scanline;
        one width keeps the ratio of the line totals)."""
        done = self._follow_units_done()
        self._line_kind = kind
        self._cmd_remaining = self._follow_remaining_from(done)

    # --- Mode switches --------------------------------------------------

    def _follow_mode(self) -> None:
        """Apply an R#0 or R#1 write to a command that follows mode
        switches: a move between the bitmap and the other modes starts a
        new segment at the unit reached, and a new cost set rescales the
        time left (real HB-F1XD CMDG1F: the time outside GRAPHIC 4-7 is
        the command's character or text cost for NX dots per line)."""
        follow = self._follow
        if not follow.mode:
            return
        bitmap = _is_command_mode(self.regs[0], self.regs[1])
        if bitmap:
            cost_set = _COST_SET_BITMAP
        else:
            cost_set = _non_bitmap_cost_set(self.regs[1])
        last = len(self._follow_seg_rule) - 1
        if bitmap != (self._follow_seg_rule[last] == _SEG_BITMAP):
            done = self._follow_units_done()
            if bitmap:
                self._add_follow_seg(done, _SEG_BITMAP, 0)
            else:
                self._add_follow_seg(done, _SEG_LINE_PAIR, self._follow_last_low_byte(done))
            self._rebuild_follow()
        if cost_set == self._cmd_cost_set:
            return
        cols = follow.p_cols[len(follow.p_cols) - 1]
        if len(follow.p_start) > 1:
            done = self._follow_units_done()
            self._cmd_cost_set = cost_set
            self._cmd_line_units = _follow_line_units(follow.cmd, cols, follow.ppb, cost_set)
            if self._cmd_remaining > 0:
                self._cmd_remaining = self._follow_remaining_from(done)
            return
        old_total = self._cmd_line_total()
        self._cmd_cost_set = cost_set
        self._cmd_line_units = _follow_line_units(follow.cmd, cols, follow.ppb, cost_set)
        new_total = self._cmd_line_total()
        if self._cmd_remaining > 0:
            # Rounded up, as the line-kind rescale (CE must still clear).
            # PORT-NOTE: the product needs 64 bits.
            self._cmd_remaining = (
                self._cmd_remaining * new_total + old_total - 1
            ) // old_total

    def _cmd_line_total(self) -> int:
        """The running command's time per line on the current line kind,
        in 1/16 T-state (_line_total_on)."""
        return self._line_total_on(self._line_kind)

    def _line_total_on(self, kind: int) -> int:
        """The running timed command's time per line on a line of `kind`,
        in 1/16 T-state: LINE and SRCH by _dot_cmd_total, a block command
        line units x U + L of its cost set."""
        if self._cmd_code == _CMD_LINE or self._cmd_code == _CMD_SRCH:
            return self._dot_cmd_total(kind)
        unit16, line16 = _cost16_of(self._cmd_code, self._cmd_cost_set)[kind]
        return self._cmd_line_units * unit16 + line16

    def _add_follow_seg(self, done: int, rule: int, low: int) -> None:
        """Start a segment at unit `done`, keeping the starts strictly
        rising: segments from `done` on are dropped (the rounded-up rescales
        can move `done` back by a unit), and the new one merges into the one
        before when it has the same rule and L."""
        starts = self._follow_seg_start
        rules = self._follow_seg_rule
        lows = self._follow_seg_low
        last = len(starts) - 1
        while last >= 0 and starts[last] >= done:
            starts.pop()
            rules.pop()
            lows.pop()
            last -= 1
        if last >= 0 and rules[last] == rule and lows[last] == low:
            return
        starts.append(done)
        rules.append(rule)
        lows.append(low)

    def _follow_last_bitmap_index(self, done: int) -> int:
        """The last unit before `done` written by the bitmap rule, or -1
        when none was."""
        starts = self._follow_seg_start
        index = done - 1
        i = len(starts) - 1
        while index >= 0:
            while i > 0 and starts[i] > index:  # the segment holding index
                i -= 1
            if self._follow_seg_rule[i] == _SEG_BITMAP:
                return index
            index = starts[i] - 1
        return -1

    def _follow_last_low_byte(self, done: int) -> int:
        """L for a line-pair segment starting at unit `done`: the low
        address byte of the last bitmap write, or 0xFF when none was (not
        measured)."""
        index = self._follow_last_bitmap_index(done)
        if index < 0:
            return 0xFF
        x, y = self._follow_index_xy(index)
        return self._follow_unit_addr(x, y) & 0xFF

    def _rebuild_follow(self) -> None:
        """Restore the followed command's VRAM from the undo copy, then
        write each segment's units by its rule. A line-pair segment writes
        once per line run, with the run's last unit (an LMMV applies LOG
        once per line; several dots with XOR are not measured)."""
        self._follow_restore_pages()
        follow = self._follow
        total = self._follow_total()
        starts = self._follow_seg_start
        count = len(starts)
        for s in range(count):
            start = starts[s]
            end = starts[s + 1] if s + 1 < count else total
            if start >= end:
                continue
            if self._follow_seg_rule[s] == _SEG_BITMAP:
                self._follow_write_units(start, end)
                continue
            low = self._follow_seg_low[s]
            last = self._follow_last_bitmap_index(start)
            if last >= 0:
                x = self._follow_index_xy(last)[0]
            else:
                x = _FOLLOW_LINE_BYTES * follow.ppb - 1  # L 0xFF: the last dot
            for k, _first, span_end in self._follow_spans(start, end):
                row, col = self._follow_row_col(k, span_end - 1)
                y = follow.p_dy[k] + row * follow.ys
                self._follow_put(k, row, col, (((y >> 1) << 8) | low) & 0x1FFFF, x)

    # --- Register writes ------------------------------------------------

    def _follow_steer(self, index: int, value: int) -> None:
        """Take a write to R#`index` (R#32-R#43) while the followed command
        runs (real HB-F1XD CMDREG2 case N, CMDREG3; SX and SY as openMSX,
        not measured). A register the command does not use is only stored.

        NY, DY and SY are live values: the write replaces bits 7-0 or 9-8 of
        the value at the line in progress (_merge_reg10), and the register
        holds that value until the command ends (_follow_end_write_back).
        From the unit reached, the command then takes the new values
        (_follow_replan), VRAM is redrawn (_follow_redraw), and the time of
        the lines after the line in progress changes with their widths.
        """
        follow = self._follow
        cmd = follow.cmd
        reg = (index - 32) & 0x0E  # the pair: _REG_SX .. _REG_NY
        copies = cmd == _CMD_HMMM or cmd == _CMD_LMMM or cmd == _CMD_YMMM
        if ((reg == _REG_SX and cmd != _CMD_HMMM and cmd != _CMD_LMMM)
                or (reg == _REG_SY and not copies)
                or (reg == _REG_NX and cmd == _CMD_YMMM)):
            self.cmd_regs[index - 32] = value
            return
        done = self._follow_units_done()
        k = self._follow_piece(done)
        row, col = self._follow_row_col(k, done)
        line = follow.p_line[k] + row
        dy = (follow.p_dy[k] + row * follow.ys) & 0x3FF
        sy = (follow.p_sy[k] + row * follow.ys) & 0x3FF
        ny = (follow.p_ny[k] - row) & 0x3FF
        if reg == _REG_DY:
            dy = _merge_reg10(dy, index, value)
            self._set_cmd_reg10(_REG_DY, dy)
        elif reg == _REG_SY:
            sy = _merge_reg10(sy, index, value)
            self._set_cmd_reg10(_REG_SY, sy)
        elif reg == _REG_NY:
            ny = _merge_reg10(ny, index, value)
            self._set_cmd_reg10(_REG_NY, ny)
        else:
            self.cmd_regs[index - 32] = value
        follow.steered = True
        old = _clone_follow(follow)
        old_after = self._follow_time_after(line)
        self._follow_replan(k, done, col, line, dy, sy, ny)
        if (follow.rows == old.rows and follow.p_start == old.p_start
                and follow.p_col == old.p_col and follow.p_cols == old.p_cols
                and follow.p_sx == old.p_sx and follow.p_dy == old.p_dy
                and follow.p_sy == old.p_sy):
            return  # the same units in the same places (p_ny alone may differ)
        self._follow_save_from(k)
        self._follow_redraw(old, done)
        delta = self._follow_time_after(line) - old_after
        # The line in progress keeps its width, so its time does not
        # change; rounded up when time is added (CE must still clear).
        # PORT-NOTE: the products need 64 bits.
        if delta >= 0:
            remaining = self._cmd_remaining + (delta + 15) // 16
        else:
            remaining = self._cmd_remaining - (-delta) // 16
        self._cmd_remaining = max(1, remaining)
        last = len(follow.p_cols) - 1
        self._cmd_line_units = _follow_line_units(
            cmd, follow.p_cols[last], follow.ppb, self._cmd_cost_set)

    def _follow_replan(self, k: int, done: int, col: int, line: int,
                       dy: int, sy: int, ny: int) -> None:
        """Make the pieces after unit `done` (column `col` of line `line`,
        in piece k) run from live DY, SY and NY at that line: the rest of
        the line keeps piece k's X and width, and the lines after it take
        the X and width of the registers (_follow_register_x)."""
        follow = self._follow
        ys = follow.ys
        diy = ys < 0
        if follow.cmd == _CMD_HMMM or follow.cmd == _CMD_LMMM or follow.cmd == _CMD_YMMM:
            left = _clip_ny_pair(sy, dy, ny, diy)
        else:
            left = _clip_ny(dy, ny, diy)
        if left > _FOLLOW_MAX_ROWS - line:
            left = _FOLLOW_MAX_ROWS - line
        self._follow_cut_after(k)
        row = line - follow.p_line[k]
        same_y = (dy == (follow.p_dy[k] + row * ys) & 0x3FF
                  and sy == (follow.p_sy[k] + row * ys) & 0x3FF)
        if same_y:
            follow.p_ny[k] = (ny + row) & 0x3FF
        elif done == follow.p_start[k]:  # row is 0
            follow.p_dy[k] = dy
            follow.p_sy[k] = sy
            follow.p_ny[k] = ny
        else:
            self._follow_add_piece(done, col, line, follow.p_col[k], follow.p_cols[k],
                                   follow.p_sx[k], dy, sy, ny)
        follow.rows = line + left
        if left == 1:
            return
        x, cols, sx = self._follow_register_x()
        j = len(follow.p_start) - 1
        if x == follow.p_col[j] and cols == follow.p_cols[j] and sx == follow.p_sx[j]:
            return
        self._follow_add_piece(done + follow.p_cols[j] - col, 0, line + 1, x, cols, sx,
                               (dy + ys) & 0x3FF, (sy + ys) & 0x3FF, (ny - 1) & 0x3FF)

    def _follow_cut_after(self, k: int) -> None:
        """Drop the pieces after piece k."""
        follow = self._follow
        while len(follow.p_start) > k + 1:
            follow.p_start.pop()
            follow.p_skip.pop()
            follow.p_line.pop()
            follow.p_col.pop()
            follow.p_cols.pop()
            follow.p_sx.pop()
            follow.p_dy.pop()
            follow.p_sy.pop()
            follow.p_ny.pop()

    def _follow_add_piece(self, start: int, skip: int, line: int, col: int, cols: int,
                          sx: int, dy: int, sy: int, ny: int) -> None:
        follow = self._follow
        follow.p_start.append(start)
        follow.p_skip.append(skip)
        follow.p_line.append(line)
        follow.p_col.append(col)
        follow.p_cols.append(cols)
        follow.p_sx.append(sx)
        follow.p_dy.append(dy)
        follow.p_sy.append(sy)
        follow.p_ny.append(ny)

    def _follow_register_x(self) -> tuple[int, int, int]:
        """The first X (dot or byte column), the units and the source X of
        a line that starts now, from DX, SX and NX, clipped as at dispatch.
        A command without a source keeps the source X of its last piece."""
        follow = self._follow
        regs = self.cmd_regs
        dix = follow.xs < 0
        dx = regs[4] | ((regs[5] & 0x01) << 8)
        nx = regs[8] | ((regs[9] & 0x03) << 8)
        ppb = follow.ppb
        bpl = follow.bpl
        cmd = follow.cmd
        if cmd == _CMD_HMMM or cmd == _CMD_LMMM:
            sx = regs[0] | ((regs[1] & 0x01) << 8)
            if cmd == _CMD_HMMM:
                return dx // ppb, _clip_nx_byte_pair(sx, dx, nx, dix, ppb, bpl), sx
            return dx, _clip_nx_dot_pair(sx, dx, nx, dix, bpl * ppb), sx
        sx = follow.p_sx[len(follow.p_sx) - 1]
        if cmd == _CMD_LMMV:
            return dx, _clip_nx_dot(dx, nx, dix, bpl * ppb), sx
        if cmd == _CMD_YMMM:  # to the line edge, NX unused
            return dx // ppb, _clip_nx_byte(dx, 0, dix, ppb, bpl), sx
        return dx // ppb, _clip_nx_byte(dx, nx, dix, ppb, bpl), sx

    def _follow_redraw(self, old: _BlockFollow, done: int) -> None:
        """Redraw VRAM after the plan changed from unit `done` on (`old` is
        the plan before). After a mode switch the whole area is rebuilt
        from the undo copy. Else the bytes the old plan wrote from `done` on
        get their copied values back, the units before `done` on those lines
        are written again (they may share a byte with them), and the new
        units from `done` on are written; CPU writes elsewhere stay."""
        if len(self._follow_seg_rule) > 1 or self._follow_seg_rule[0] != _SEG_BITMAP:
            self._rebuild_follow()
            return
        new = self._follow
        line_mask = _VRAM_SIZE // new.bpl - 1
        # PORT-NOTE: `restored` (VRAM byte addresses) and `lines` (line
        #   numbers) are sets only for membership: a port uses a bitset of
        #   _VRAM_SIZE bits and one of 1024 bits. The restore copies each
        #   byte back from _follow_copy, so the order does not matter.
        restored: set[int] = set()
        lines: set[int] = set()
        self._follow = old  # address the old plan's units
        for k, lo, hi in self._follow_spans(done, self._follow_total()):
            row, col = self._follow_row_col(k, lo)
            y = old.p_dy[k] + row * old.ys
            lines.add(y & line_mask)
            for i in range(hi - lo):
                restored.add(self._follow_unit_addr(old.p_col[k] + (col + i) * old.xs, y))
        self._follow = new
        copy = self._follow_copy
        for addr in restored:
            self.vram[addr] = copy[addr]
        for k, lo, hi in self._follow_spans(0, done):
            row = self._follow_row_col(k, lo)[0]
            if (new.p_dy[k] + row * new.ys) & line_mask in lines:
                self._follow_write_span(k, lo, hi)
        self._follow_write_units(done, self._follow_total())

    def _follow_end_write_back(self) -> None:
        """At the natural end of a followed command that took a register
        write, leave DY (and SY for a copy) past its last line, NY counted
        down from the live NY of its last piece, and (HMMM, LMMM) the X
        that S#8/S#9 read at SX, as openMSX reloads it at each line end."""
        follow = self._follow
        k = len(follow.p_start) - 1
        lines = follow.rows - follow.p_line[k]
        self._set_cmd_reg10(_REG_DY, follow.p_dy[k] + lines * follow.ys)
        cmd = follow.cmd
        if cmd == _CMD_HMMM or cmd == _CMD_LMMM or cmd == _CMD_YMMM:
            self._set_cmd_reg10(_REG_SY, follow.p_sy[k] + lines * follow.ys)
        self._set_cmd_reg10(_REG_NY, follow.p_ny[k] - lines)
        if cmd == _CMD_HMMM or cmd == _CMD_LMMM:
            regs = self.cmd_regs
            self._status8 = regs[0]
            self._status9 = 0xFE | (regs[1] & 0x01)

    def _follow_running_x(self) -> int:
        """The 9-bit X that S#8/S#9 read. During a followed HMMM or LMMM it
        is the source X reached: SX plus the dots done in the line in
        progress (real HB-F1XD CMDSCAN10 case 1, CMDSCAN13: SX after the
        end). During an LMCM it is the X of the next dot to fetch
        (CMDSCAN13). Else it is the X the last command left."""
        x = ((self._status9 & 1) << 8) | self._status8
        if not self._cmd_active:
            return x
        if self._cmd_code == _CMD_LMCM:
            return self._cmd_sx & 0x1FF
        follow = self._follow
        if self._follow_active and (follow.cmd == _CMD_HMMM or follow.cmd == _CMD_LMMM):
            done = self._follow_units_done()
            k = self._follow_piece(done)
            col = self._follow_row_col(k, done)[1]
            step = follow.ppb if follow.cmd == _CMD_HMMM else 1
            # PORT-NOTE: x is signed (xs -1 steps left past 0); compute it
            # in a signed type before the 9-bit mask.
            x = follow.p_sx[k] + col * step * follow.xs
        return x & 0x1FF

    def _cmd_hmmv_non_bitmap(self, ops: _CmdOperands) -> None:
        """HMMV outside GRAPHIC 4-7: one CLR byte per line at
        (Y * 128) | 0xFF, so a pair of lines shares a byte (DX, NX ignored)."""
        dy = ops.dy
        ys = ops.ys
        clr = ops.clr
        lines = _clip_ny(dy, ops.ny, ops.diy)
        if not ops.dst_ext:
            for row in range(lines):
                self.vram[_non_bitmap_line_addr(dy + row * ys)] = clr
        self._write_back_lines(lines, ys, move_sy=False, move_dy=True)
        self._cmd_active = True
        self._status2 |= _S2_CE
        self._cmd_remaining = self._non_bitmap_cycles(
            _clip_nx_dot(ops.dx, ops.nx, ops.dix, _NON_BITMAP_DOTS), lines)

    def _cmd_hmmm(self, ops: _CmdOperands) -> None:
        sx = ops.sx
        sy = ops.sy
        dx = ops.dx
        dy = ops.dy
        nx = ops.nx
        ny = ops.ny
        dix = ops.dix
        diy = ops.diy
        xs = ops.xs
        ys = ops.ys
        src_ext = ops.src_ext
        dst_ext = ops.dst_ext
        byte_cols = _clip_nx_byte_pair(sx, dx, nx, dix, self._cmd_ppb, self._cmd_bpl)
        actual_ny = _clip_ny_pair(sy, dy, ny, diy)
        src_col = sx // self._cmd_ppb
        dst_col = dx // self._cmd_ppb
        if not dst_ext and not src_ext:
            self._start_follow(_CMD_HMMM, ops, dst_col, byte_cols, actual_ny, 0)
        if not dst_ext:
            # _vram_byte_addr_col inlined (hot path): R#0 cannot change
            # while this loop runs, so the planar test is made once.
            vram = self.vram
            bpl = self._cmd_bpl
            planar = is_planar(self.regs[0])
            for row in range(actual_ny):
                src_base = (sy + row * ys) * bpl
                dst_base = (dy + row * ys) * bpl
                for c in range(byte_cols):
                    dst = (dst_base + (dst_col + c * xs) % bpl) & 0x1FFFF
                    if planar:
                        dst = (dst >> 1) | ((dst & 1) << 16)
                    if src_ext:
                        vram[dst] = _EXT_RAM_READ
                        continue
                    src = (src_base + (src_col + c * xs) % bpl) & 0x1FFFF
                    if planar:
                        src = (src >> 1) | ((src & 1) << 16)
                    vram[dst] = vram[src]
        self._write_back_lines(actual_ny, ys, move_sy=True, move_dy=True)
        self._cmd_active = True
        self._status2 |= _S2_CE
        self._cmd_remaining = self._cmd_cycles(byte_cols, actual_ny, _COST_SET_BITMAP)

    def _cmd_ymmm(self, ops: _CmdOperands) -> None:
        sy = ops.sy
        dx = ops.dx
        dy = ops.dy
        ny = ops.ny
        dix = ops.dix
        diy = ops.diy
        xs = ops.xs
        ys = ops.ys
        src_ext = ops.src_ext
        dst_ext = ops.dst_ext
        # Y-direction copy: vertical strip at X=DX (NX ignored, the strip
        # runs to whichever screen edge DIX points at); source row SY →
        # destination row DY, both at the same X.
        byte_cols = _clip_nx_byte(dx, 0, dix, self._cmd_ppb, self._cmd_bpl)
        actual_ny = _clip_ny_pair(sy, dy, ny, diy)
        start_col = dx // self._cmd_ppb
        if not dst_ext and not src_ext:
            self._start_follow(_CMD_YMMM, ops, start_col, byte_cols, actual_ny, 0)
        if not dst_ext:
            # _vram_byte_addr_col inlined (hot path): R#0 cannot change
            # while this loop runs, so the planar test is made once.
            vram = self.vram
            bpl = self._cmd_bpl
            planar = is_planar(self.regs[0])
            for row in range(actual_ny):
                src_base = (sy + row * ys) * bpl
                dst_base = (dy + row * ys) * bpl
                for c in range(byte_cols):
                    col = (start_col + c * xs) % bpl
                    dst = (dst_base + col) & 0x1FFFF
                    if planar:
                        dst = (dst >> 1) | ((dst & 1) << 16)
                    if src_ext:
                        # MXS: the absent expansion RAM (real HB-F1XD
                        # CMDMXS2: a YMMM with MXS reads 0xD9, not VRAM).
                        vram[dst] = _EXT_RAM_READ
                        continue
                    src = (src_base + col) & 0x1FFFF
                    if planar:
                        src = (src >> 1) | ((src & 1) << 16)
                    vram[dst] = vram[src]
        self._write_back_lines(actual_ny, ys, move_sy=True, move_dy=True)
        self._cmd_active = True
        self._status2 |= _S2_CE
        self._cmd_remaining = self._cmd_cycles(byte_cols, actual_ny, _COST_SET_BITMAP)

    def _cmd_cpu_feed(self, cmd: int, ops: _CmdOperands) -> None:
        dx = ops.dx
        dy = ops.dy
        nx = ops.nx
        ny = ops.ny
        dix = ops.dix
        diy = ops.diy
        sw = ops.sw
        log = ops.log
        clr = ops.clr
        # HMMC (0xF) or LMMC (0xB): CPU-feed transfer; tick() must not time out via _cmd_remaining.
        self._cmd_remaining = 0
        self._cmd_active = True
        self._cmd_dx = dx
        self._cmd_dy = dy
        if cmd == _CMD_HMMC and self._cmd_non_bitmap:
            # One step per byte, so X stays on the line for the clipped count.
            self._cmd_nx = _non_bitmap_hmmc_bytes(dx, nx, dix)
        elif cmd == _CMD_HMMC:
            self._cmd_nx = _clip_nx_byte(dx, nx, dix, self._cmd_ppb,
                                         self._cmd_bpl) * self._cmd_ppb
        else:
            self._cmd_nx = _clip_nx_dot(dx, nx, dix, sw)
        self._cmd_ny = _clip_ny(dy, ny, diy)
        self._cmd_x = 0
        self._cmd_y = 0
        self._cmd_log = log
        self._status2 |= _S2_CE
        # V9938 does NOT auto-load the first dot from R#44 at command start
        # (OpenMSX startLmmc/startHmmc set TR only; the V9938 data book's HMMC
        # execution order has the program put the first byte in CLR before
        # writing CMR, and send the rest after). Writing R#44 (COL) sets the
        # transfer latch; if that happened during command setup the pending COL
        # is the first dot, otherwise the first CPU data-port write supplies it.
        # Unconditionally consuming CLR here shifted every transfer by one dot
        # (OpenMSX bug#1014, "one pixel offset").
        if self._cmd_transfer:
            self._cmd_data_write(clr)
        if self._cmd_active:
            self._tr_delay = 0
            self._status2 |= _S2_TR

    def _draw_line(self, ops: _CmdOperands, non_bitmap: bool) -> int:
        """Draw a LINE from (DX, DY) along the path of _line_walk and return
        the Y of its last step, which the caller writes back to DY. With
        non_bitmap (outside GRAPHIC 4-7) each step writes
        _non_bitmap_dot_write at its Y. In GRAPHIC 4-7 the LINE is followed
        (_LineFollow): the VRAM pages of its dots are copied before it
        writes them, so an NX or NY write can redraw it (_line_steer). The
        dots drawn and the minor-axis steps go to _cmd_line_units and
        _cmd_minor_steps (the CE time in GRAPHIC 4-7).
        """
        line = _LineFollow(
            dx=ops.dx, dy=ops.dy, nx=ops.nx & 0x3FF, ny=ops.ny & 0x3FF,
            colour=ops.clr & ops.px_mask, log=ops.log, arg=ops.arg, sw=ops.sw,
            planar=is_planar(self.regs[0]))
        path_x, path_y, minors, end_y = self._line_walk(line)
        self._cmd_line_units = len(path_x)
        self._cmd_minor_steps = sum(minors)
        if non_bitmap:
            if not ops.dst_ext:
                for y in path_y:
                    self._non_bitmap_dot_write(y, line.colour, line.log)
            return end_y
        self._line_follow = line
        self._line_follow_active = True
        if not ops.dst_ext:
            saved = self._follow_saved
            for i in range(len(path_x)):
                addr = self._line_dot_addr(path_x[i], path_y[i])
                if not saved[addr >> 8]:
                    self._follow_save_pages(addr >> 8, addr >> 8)
                self._line_put(addr, path_x[i])
        return end_y

    def _line_walk(self, line: _LineFollow) -> tuple[list[int], list[int], list[int], int]:
        """The path of a LINE: the X and Y of each dot, 1 for each dot whose
        step moved the minor axis (else 0), and the Y of the last step.
        Rule as openMSX executeLine: NX is the major side and NY the minor
        one, MAJ (ARG bit 0) picks the screen axis of the major side, the
        10-bit error term starts at (NX - 1) / 2, and the line ends when its
        step count equals NX, when X crosses the line width (an AND with the
        width, after the first dot) or when an upward DIY passes the top. A
        write in w_dot/w_reg/w_value changes NX or NY from its dot on
        (real HB-F1XD CMDREG3L).
        PORT-NOTE: x and y are signed (DIX/DIY -1 steps below 0 before the
          edge and top tests); compute them in a signed type."""
        nx = line.nx
        ny = line.ny
        err = (nx - 1) // 2 if nx else 0  # openMSX ASX
        x = line.dx
        y = line.dy
        xs = -1 if line.arg & _ARG_DIX else 1
        ys = -1 if line.arg & _ARG_DIY else 1
        sw = line.sw
        maj_y = bool(line.arg & _ARG_MAJ)
        steps = 0  # openMSX ANX
        writes = len(line.w_dot)
        w = 0
        path_x: list[int] = []
        path_y: list[int] = []
        minors: list[int] = []
        while len(path_x) < _LINE_MAX_DOTS:
            dot = len(path_x)
            while w < writes and line.w_dot[w] <= dot:
                reg = line.w_reg[w]
                if reg >= _R_LINE_NY_LO:
                    ny = _merge_reg10(ny, reg, line.w_value[w])
                else:
                    nx = _merge_reg10(nx, reg, line.w_value[w])
                w += 1
            path_x.append(x)
            path_y.append(y)
            minor = 0
            done = False
            if not maj_y:
                # X is the major axis: the end test happens before Y advances.
                x += xs
                done = steps == nx or bool(x & sw)
                steps += 1
                if not done:
                    if err < ny:
                        err += nx
                        y += ys
                        minor = 1
                        done = ys < 0 and y < 0  # above the top border: stop
                    if not done:
                        err = (err - ny) & 0x3FF
            else:
                # Y is the major axis: Y advances before the end test.
                y += ys
                if ys < 0 and y < 0:
                    done = True
                else:
                    if err < ny:
                        err += nx
                        x += xs
                        minor = 1
                    err = (err - ny) & 0x3FF
                    done = steps == nx or bool(x & sw)
                    steps += 1
            minors.append(minor)
            if done:
                break
        return path_x, path_y, minors, y

    def _line_dot_addr(self, x: int, y: int) -> int:
        """The VRAM address of the dot (x, y) of the followed LINE, in the
        geometry of its dispatch (_vram_byte_addr)."""
        addr = (y * self._cmd_bpl + (x // self._cmd_ppb) % self._cmd_bpl) & 0x1FFFF
        if self._line_follow.planar:
            return (addr >> 1) | ((addr & 1) << 16)  # planar_addr
        return addr

    def _line_put(self, addr: int, x: int) -> None:
        """Write the followed LINE's colour as the dot of X `x` into the
        byte at `addr`, through its LOG."""
        ppb = self._cmd_ppb
        bpp = self._cmd_bpp
        shift = (ppb - 1 - x % ppb) * bpp
        line = self._line_follow
        self._log_dot_write(addr, shift, (1 << bpp) - 1, line.colour, line.log)

    def _line_dots_done(self, minors: list[int]) -> int:
        """The dots of the followed LINE done, from its time left: the
        command's base time first, then each dot's time, with the minor-step
        time for a dot whose step moved the minor axis (_LINE_COST16)."""
        unit16, minor16, base16 = _LINE_COST16[self._line_kind]
        used16 = self._dot_cmd_total(self._line_kind) - self._cmd_remaining * 16
        elapsed = base16
        done = 0
        for minor in minors:
            elapsed += unit16 + minor * minor16
            if elapsed > used16:
                break
            done += 1
        return done

    def _line_steer(self, index: int, value: int) -> None:
        """Take an R#40-R#43 write while the followed LINE runs (real
        HB-F1XD CMDREG3L): the register holds the value written, and the
        dots after the dots done use the new NX or NY. The dots after them
        get their copied bytes back, the LINE is walked again from the start
        with the writes taken, and the new dots are drawn; DY and the CE
        time follow."""
        self.cmd_regs[index - 32] = value
        line = self._line_follow
        old_x, old_y, old_minors, _ = self._line_walk(line)
        done = self._line_dots_done(old_minors)
        if line.w_dot:  # a rescale can round the dots done down by one
            done = max(done, line.w_dot[len(line.w_dot) - 1])
        if done >= len(old_x):
            return  # all dots done: the LINE only waits for CE to clear
        old_total = self._dot_cmd_total(self._line_kind)
        line.w_dot.append(done)
        line.w_reg.append(index)
        line.w_value.append(value)
        new_x, new_y, new_minors, end_y = self._line_walk(line)
        if not line.arg & _ARG_MXD:
            self._line_redraw(old_x, old_y, new_x, new_y, done)
        self._set_cmd_reg10(_REG_DY, end_y)
        self._cmd_line_units = len(new_x)
        self._cmd_minor_steps = sum(new_minors)
        delta = self._dot_cmd_total(self._line_kind) - old_total
        # Rounded up when time is added (CE must still clear).
        if delta >= 0:
            remaining = self._cmd_remaining + (delta + 15) // 16
        else:
            remaining = self._cmd_remaining - (-delta) // 16
        self._cmd_remaining = max(1, remaining)

    def _line_redraw(self, old_x: list[int], old_y: list[int], new_x: list[int],
                     new_y: list[int], done: int) -> None:
        """Give the bytes of the old dots from `done` on their copied values
        back, write the dots before `done` that share those bytes again (in
        order, for LOG), and draw the new dots from `done` on, copying their
        pages first. CPU writes elsewhere stay."""
        # PORT-NOTE: a set only for membership, as in _follow_redraw: a port
        #   uses a bitset of _VRAM_SIZE bits; the restore order does not
        #   matter.
        restored: set[int] = set()
        for i in range(done, len(old_x)):
            restored.add(self._line_dot_addr(old_x[i], old_y[i]))
        copy = self._follow_copy
        for addr in restored:
            self.vram[addr] = copy[addr]
        for i in range(done):
            addr = self._line_dot_addr(new_x[i], new_y[i])
            if addr in restored:
                self._line_put(addr, new_x[i])
        saved = self._follow_saved
        for i in range(done, len(new_x)):
            addr = self._line_dot_addr(new_x[i], new_y[i])
            if not saved[addr >> 8]:
                self._follow_save_pages(addr >> 8, addr >> 8)
            self._line_put(addr, new_x[i])

    def _drop_line_follow(self) -> None:
        if not self._line_follow_active:
            return
        self._line_follow_active = False
        self._line_follow = _LineFollow()
        self._follow_clear_pages()

    def _snapshot_line_follow(self) -> V9938LineFollowState:
        line = self._line_follow
        pages: list[int] = []
        copy = bytearray()
        if self._line_follow_active:
            pages = sorted(self._follow_pages)
            for page in pages:
                copy += self._follow_copy[page << 8:(page + 1) << 8]
        return {
            "active": self._line_follow_active, "dx": line.dx, "dy": line.dy,
            "nx": line.nx, "ny": line.ny, "colour": line.colour, "log": line.log,
            "arg": line.arg, "sw": line.sw, "planar": line.planar,
            "w_dot": list(line.w_dot), "w_reg": list(line.w_reg),
            "w_value": list(line.w_value), "pages": pages, "copy": copy,
        }

    def _restore_line_follow(self, saved: V9938LineFollowState) -> None:
        self._line_follow_active = saved["active"]
        self._line_follow = _LineFollow(
            dx=saved["dx"], dy=saved["dy"], nx=saved["nx"], ny=saved["ny"],
            colour=saved["colour"], log=saved["log"], arg=saved["arg"],
            sw=saved["sw"], planar=saved["planar"], w_dot=list(saved["w_dot"]),
            w_reg=list(saved["w_reg"]), w_value=list(saved["w_value"]))
        if not saved["active"]:
            return  # the block follow restores the shared pages
        self._follow_clear_pages()
        copy = saved["copy"]
        pages = saved["pages"]
        for k in range(len(pages)):
            page = pages[k]
            self._follow_copy[page << 8:(page + 1) << 8] = copy[k << 8:(k + 1) << 8]
            self._follow_saved[page] = 1
            self._follow_pages.append(page)

    def _cmd_data_write(self, value: int) -> None:
        """Consume one CPU transfer byte (an R#44 write) for an active HMMC/LMMC."""
        if not self._cmd_active or self._cmd_code == _CMD_LMCM:
            return
        # A pending byte is being consumed → clear the transfer latch.
        self._cmd_transfer = False
        # TR=0 while VDP processes; tick() re-asserts TR after _TR_REASSERT_CYCLES
        self._status2 &= ~_S2_TR
        self._tr_delay = _TR_REASSERT_CYCLES
        # Y is the current DY, so a DY write during the transfer moves the
        # next dot at once (real SONY HB-F1XD, CMDREG.BAS 2026-11-25).
        px = self._cmd_dx
        py = self._cmd_reg10(_REG_DY)
        dst_ext = bool(self.cmd_regs[13] & _ARG_MXD)
        if self._cmd_code == _CMD_LMMC:
            # LMMC: CPU sends one byte per pixel; color in lower bpp bits.
            mask = (1 << self._cmd_bpp) - 1
            if dst_ext:
                pass
            elif self._cmd_non_bitmap and not _is_command_mode(self.regs[0], self.regs[1]):
                self._non_bitmap_dot_write(py, value, self._cmd_log)
            else:
                # Bitmap geometry: a bitmap-mode LMMC, and an LMMC dispatched
                # outside GRAPHIC 4-7 while R#0 now selects a bitmap mode,
                # which writes in the dispatch (GRAPHIC 4) geometry (real
                # HB-F1XD CMDSCAN11 case 7).
                self._vram_pixel_write(px, py, value & mask, self._cmd_log)
            step = 1
        else:
            # HMMC: high-speed byte copy, no logical operation; one byte = ppb pixels.
            if dst_ext:
                pass
            elif self._cmd_non_bitmap:
                self.vram[_non_bitmap_line_addr(py)] = value
            else:
                self.vram[self._vram_byte_addr(px, py)] = value
            # Outside GRAPHIC 4-7 every byte goes to the line byte: count
            # one step a byte (_non_bitmap_hmmc_bytes).
            step = 1 if self._cmd_non_bitmap else self._cmd_ppb
        if not self._advance_transfer_x(step, move_sx=False):
            if self._end_transfer_line(_REG_DY):
                self._tr_delay = 0
                self._complete_command()
                # The completing byte leaves TR set: confirmed on a real SONY
                # HB-F1XD (2026-10-07: a 2-byte HMMC reads TR/CE 80 after its
                # last byte, 00 after an idle R#44 write); openMSX agrees.
                self._status2 |= _S2_TR
                return
            # The next line starts at the current DX and runs the current NX
            # (real SONY HB-F1XD, CMDREG.BAS 2026-11-25).
            dx = self._cmd_reg10(_REG_DX) & 0x1FF
            nx = self._cmd_reg10(_REG_NX)
            dix = bool(self.cmd_regs[13] & _ARG_DIX)
            self._cmd_dx = dx
            if self._cmd_code == _CMD_HMMC and self._cmd_non_bitmap:
                self._cmd_nx = _non_bitmap_hmmc_bytes(dx, nx, dix)
            elif self._cmd_code == _CMD_HMMC:
                self._cmd_nx = _clip_nx_byte(dx, nx, dix, self._cmd_ppb,
                                             self._cmd_bpl) * self._cmd_ppb
            else:
                self._cmd_nx = _clip_nx_dot(dx, nx, dix, self._cmd_bpl * self._cmd_ppb)

    def _advance_lmcm(self) -> None:
        """Take the staged LMCM dot and fetch the next one.

        Driven by the transfer latch, set by an S#7 read or an R#44 write:
        one dot each time, walking the source rectangle in the DIX/DIY
        directions. The fetch consumes the latch (openMSX executeLmcm).
        """
        self._cmd_transfer = False
        self._fetch_lmcm_dot()

    def _fetch_lmcm_dot(self) -> None:
        """Stage the dot at the LMCM cursor in CLR and move the cursor on.

        Y is the current SY, so an SY write during the transfer moves the
        next dot; a new line starts at the current SX and runs the current
        NX (openMSX executeLmcm). An MXS source reads the dot of _ext_dot,
        as in _cmd_point.

        LMCM completes once its last dot is staged; TR stays 1, and the S#7
        read that then takes the dot runs with no command active, so it
        clears TR. Confirmed on a real SONY HB-F1XD (2026-10-07: TR/CE 81
        after the start, then 81 81 80 00 over the four reads of a four-dot
        LMCM); openMSX executeLmcm agrees.
        """
        x = self._cmd_sx
        y = self._cmd_reg10(_REG_SY)
        src_ext = bool(self.cmd_regs[13] & _ARG_MXS)
        dot_mask = (1 << self._cmd_bpp) - 1
        self.cmd_regs[12] = (self._ext_dot(x) if src_ext
                             else self._cmd_dot_read(x, y)) & dot_mask
        if self._advance_transfer_x(1, move_sx=True):
            return
        if self._end_transfer_line(_REG_SY):
            self._complete_command()
            return
        sx = self._cmd_reg10(_REG_SX) & 0x1FF
        self._cmd_sx = sx
        self._cmd_nx = _clip_nx_dot(sx, self._cmd_reg10(_REG_NX),
                                    bool(self.cmd_regs[13] & _ARG_DIX),
                                    self._cmd_bpl * self._cmd_ppb)

    def _complete_command(self) -> None:
        """End the running command: CE clears, TR keeps its value.

        TR is cleared only by the next R#44 write or S#7 read taken with no
        command running (openMSX commandDone(), which never touches TR; V9938
        data book LMCM note 2: the command completes with CE = 0 even while
        TR = 1). A caller that must also set TR does so after this call.
        """
        self._cmd_active = False
        self._cmd_code = _CMD_ABRT
        self._status2 &= ~_S2_CE
        self._drop_follow()
        self._drop_line_follow()
