"""Test helpers for the V9938 planar VRAM of GRAPHIC 6 and GRAPHIC 7.

Many tests build VRAM at CPU-linear addresses. In GRAPHIC 6/7 the chip keeps
the byte of linear address A at physical address planar_addr(A), so such a
test reorders its VRAM once before it renders, or maps the address it reads.
"""

from msx.vdp._v9938_defs import is_planar, planar_addr
from msx.vdp.v9938 import V9938


def planar_from_linear(vdp: V9938) -> None:
    """Reorder VRAM built at linear addresses into the planar layout: even
    linear bytes to the first 64 KB bank, odd ones to the second."""
    linear = bytes(vdp.vram)
    vdp.vram[0:0x10000] = linear[0::2]
    vdp.vram[0x10000:0x20000] = linear[1::2]


def phys(r0: int, addr: int) -> int:
    """The physical VRAM address of linear `addr` with R#0 = `r0`."""
    if is_planar(r0):
        return planar_addr(addr)
    return addr
