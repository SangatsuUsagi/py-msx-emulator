"""S1985 MSX-ENGINE switched I/O device, ID 0xFE (openspec io-s1985).

Port 0x40 selects a switched I/O device by ID. With ID 0xFE the S1985
answers on 0x40-0x47: 0x40 reads the inverted ID (0x01), 0x41 sets the
4-bit address of a 16-byte backup RAM read and written through 0x42,
0x46 shifts a colour pair and 0x47 holds a pattern whose bit 7 picks the
colour on each read, then rotates left. 0x41 and 0x43-0x46 read 0x8B.
With another ID, and on 0x48-0x4F always, reads give 0xFF and writes do
nothing. Power-on and reset: ID 0, address 0, colours 0x00 and 0xFF; a
reset keeps the pattern and the RAM.

Verified on a real SONY HB-F1XD (S1985IO, S1985IO2 and S1985IO3,
2026-12-07 and 2026-12-08). The select, RAM and colour logic match
openMSX's MSXS1985; the 0x8B reads and the reset colours differ from it.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from msx.boundary import S1985_RAM_SIZE
from msx.sram import SramImage

S1985_ID = 0xFE
S1985_ID_READ = 0x01           # the inverted ID, as port 0x40 reads it
S1985_UNUSED_READ = 0x8B       # 0x41, 0x43-0x46 (as the S1985 RTC ports 0xB4/0xB6/0xB7)
S1985_RESET_COLOUR1 = 0x00
S1985_RESET_COLOUR2 = 0xFF
S1985_STATE_LENGTH = 5 + S1985_RAM_SIZE   # selected, address, colours, pattern, RAM

_OPEN_BUS = 0xFF
_ADDRESS_MASK = 0x0F


@dataclass
class S1985SwitchedIo:
    """The selected ID, the RAM address, the colour pair, the pattern and
    the battery-backed RAM (`ram`, the medium MediaId.S1985_RAM)."""

    ram: SramImage = field(default_factory=lambda: SramImage.blank(S1985_RAM_SIZE))
    selected: int = 0
    address: int = 0
    colour1: int = S1985_RESET_COLOUR1
    colour2: int = S1985_RESET_COLOUR2
    pattern: int = 0

    @classmethod
    def with_image(cls, image: bytes | None) -> S1985SwitchedIo:
        """A device whose RAM is `image` when it is S1985_RAM_SIZE bytes,
        otherwise blank."""
        return cls(ram=SramImage.of(S1985_RAM_SIZE, image))

    def read_port(self, port: int) -> int:
        """A read of 0x40-0x4F."""
        offset = port & 0x0F
        if self.selected != S1985_ID or offset > 7:
            return _OPEN_BUS
        if offset == 0:
            return S1985_ID_READ
        if offset == 2:
            return self.ram.read(self.address)
        if offset == 7:
            return self._read_pattern()
        return S1985_UNUSED_READ

    def write_port(self, port: int, value: int) -> None:
        """A write to 0x40-0x4F."""
        offset = port & 0x0F
        value &= 0xFF
        if offset == 0:
            self.selected = value
            return
        if self.selected != S1985_ID:
            return
        if offset == 1:
            self.address = value & _ADDRESS_MASK
        elif offset == 2:
            self.ram.write(self.address, value)
        elif offset == 6:
            self.colour2 = self.colour1
            self.colour1 = value
        elif offset == 7:
            self.pattern = value

    def _read_pattern(self) -> int:
        """Colour 2 for pattern bit 7 set, else colour 1; then rotate the
        pattern left by one bit."""
        colour = self.colour2 if self.pattern & 0x80 else self.colour1
        self.pattern = ((self.pattern << 1) | (self.pattern >> 7)) & 0xFF
        return colour

    def reset(self) -> None:
        """Machine reset: ID, address and colours to the power-on values.
        The pattern and the RAM stay (real HB-F1XD S1985IO2/S1985IO3)."""
        self.selected = 0
        self.address = 0
        self.colour1 = S1985_RESET_COLOUR1
        self.colour2 = S1985_RESET_COLOUR2

    def snapshot(self) -> list[int]:
        """selected, address, colour 1, colour 2, pattern, then the RAM."""
        state = [self.selected, self.address, self.colour1, self.colour2, self.pattern]
        state.extend(self.ram.data())
        return state

    def apply_state(self, state: list[int]) -> None:
        """Assign an already-validated snapshot (see snapshot): ints 0-255,
        S1985_STATE_LENGTH of them, the address 0-15."""
        self.selected = state[0]
        self.address = state[1]
        self.colour1 = state[2]
        self.colour2 = state[3]
        self.pattern = state[4]
        self.ram.restore(bytes(state[5:]))
