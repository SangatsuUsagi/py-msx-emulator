"""Definitions shared by the V9938 chip (msx/vdp/v9938.py) and its renderer
(msx/vdp/v9938_renderer.py).

A leaf module: both the chip and the renderer import it at load time, and the
renderer imports the chip only under TYPE_CHECKING, so the chip can import the
renderer at module level without an import cycle.
"""
from __future__ import annotations

from dataclasses import dataclass

# S#0 bits: F (vertical scan interrupt), 5S (5th/9th sprite), C (sprite
# coincidence).
_S0_F = 0x80
_S0_5S = 0x40
_S0_C = 0x20

# S#2 bit 1: current field (even/odd), toggles once per frame. Computed by
# v9938_renderer._update_field_parity into the render status (once per render)
# and committed only by render_frame -- the renderer owns frame-parity tracking
# for interlace mode.
_S2_EO = 0x02

# Mode bits: M3-M5 in R#0, M1 and M2 in R#1. The planar test on the CPU and
# command VRAM paths keeps its literal (is_planar) for speed.
_R0_M3 = 0x02
_R0_M4 = 0x04
_R0_M5 = 0x08
_R0_MODE = _R0_M5 | _R0_M4 | _R0_M3
_R1_M1 = 0x10
_R1_M2 = 0x08
_R1_MODE = _R1_M1 | _R1_M2


# Register-derived geometry, as functions of a register list so the renderer
# can evaluate them for a band's snapshot as well as the live registers (the
# V9938 properties named without the `_of` suffix call these).


def display_height_of(regs: list[int]) -> int:
    """192 lines by default; 212 when R#9 bit 7 (LN) is set."""
    return 212 if (regs[9] & 0x80) else 192


def is_mode_bit_mix(r0: int, r1: int) -> bool:
    """True for M4 or M5 (R#0) with M1 or M2 (R#1) set, other than TEXT2
    (M4 and M1 only) and R#0 = 0x0C (M5+M4 without M3, its own rule). The
    V9938 shows palette colour 15 over 256 dots with no sprite plane (real
    SONY HB-F1XD MIXED8.BAS, 2026-12-11; openMSX: not a defined base mode)."""
    if not (r0 & (_R0_M5 | _R0_M4)) or not (r1 & _R1_MODE):
        return False
    if (r0 & _R0_MODE) == _R0_M5 | _R0_M4:
        return False
    return not is_text2(r0, r1)


def is_text2(r0: int, r1: int) -> bool:
    """TEXT2: M4 (R#0) and M1 (R#1) set, M3, M5 and M2 clear."""
    return (r0 & _R0_MODE) == _R0_M4 and (r1 & _R1_MODE) == _R1_M1


def display_width_of(regs: list[int]) -> int:
    """256 normally; 512 for the wide bitmap modes SCREEN 6 (G5) and
    SCREEN 7 (G6) (M5 set, M4 clear; SCREEN 8/G7, M5+M4, is 256), and for
    TEXT2 (M1 and M4 set, M3 and M5 clear; M5+M4+M1 without M3 is 256),
    each only with no other R#1 mode bit (M1 or M2 make G5/G6 a 256-dot mix,
    M2 makes TEXT2 one; real HB-F1XD MIXED8.BAS)."""
    r0 = regs[0]
    r1 = regs[1]
    is_wide_bitmap = (r0 & (_R0_M5 | _R0_M4)) == _R0_M5 and not (r1 & _R1_MODE)
    return 512 if (is_wide_bitmap or is_text2(r0, r1)) else 256


def is_planar(r0: int) -> bool:
    """GRAPHIC 6 and GRAPHIC 7 (R#0 M5 and M3 set) store VRAM planar: the
    byte at CPU-linear address A sits at planar_addr(A). M1, M2 and M4 take no
    part, so R#0 = 0x0C (M5 and M4 without M3) is not planar (openMSX
    DisplayMode::isPlanar; real HB-F1XD R0CMD, 2026-12-08)."""
    return (r0 & (_R0_M5 | _R0_M3)) == _R0_M5 | _R0_M3


def planar_addr(addr: int) -> int:
    """Physical VRAM address of CPU-linear address `addr` in a planar mode:
    even bytes in the first 64 KB bank, odd bytes in the second."""
    return ((addr >> 1) | ((addr & 1) << 16)) & 0x1FFFF


def even_odd_enabled_of(regs: list[int]) -> bool:
    """R#9 bit 2 (EO): automatic even/odd page alternation enable."""
    return bool(regs[9] & 0x04)


@dataclass(slots=True)
class _RegChange:
    """A tracked register write, logged per scanline for banded rendering.

    Tagged-union alternative to the old (line, reg, int | tuple) log entry:
    a _RegChange sets regs[reg] = value; a _PaletteChange sets palette[idx] = rgb.
    Consumers dispatch by type (isinstance) rather than a reg == -1 sentinel,
    which maps directly to a Rust enum / C++ variant.
    """

    line: int
    reg: int
    value: int


@dataclass(slots=True)
class _PaletteChange:
    """A palette write, logged per scanline for banded rendering (see _RegChange)."""

    line: int
    idx: int
    rgb: int
