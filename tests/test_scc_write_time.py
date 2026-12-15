"""An SCC write carries its instruction's time (openspec audio-scc "An SCC
write carries its instruction's time"; real SONY HB-F1XD with an SCC-I,
SCCCNT.BAS, 2026-12-15)."""
from __future__ import annotations

from host.machine_config import load_machine_config
from msx.machine import Machine
from msx.machine_loader import build_machine
from tests.factories import _msx1_spec

# DI; slot 1 on page 2 (BIOS on 0-1, RAM slot 3 on page 3); enable the SCC
# (0x3F to 0x9000); two writes of channel 1's frequency, back to back.
_TWO_WRITES = bytes([
    0xF3,              # DI
    0x3E, 0xD4,        # LD A,0D4h
    0xD3, 0xA8,        # OUT (0A8h),A
    0x3E, 0x3F,        # LD A,3Fh
    0x32, 0x00, 0x90,  # LD (9000h),A
    0x32, 0x80, 0x98,  # LD (9880h),A
    0x32, 0x80, 0x98,  # LD (9880h),A
    0x18, 0xFE,        # JR $
])


def _machine(code: bytes) -> Machine:
    rom = code + bytes(32768 - len(code))
    config = load_machine_config(
        _msx1_spec(), cartridge1=bytes(131072), mapper1="KonamiSCC",
        bios_override=rom,
    )
    return build_machine(config.config)


def test_two_writes_in_one_scanline_get_their_own_cycles() -> None:
    machine = _machine(_TWO_WRITES)
    scc = machine.scc
    assert scc is not None
    cycles: list[int] = []
    write = scc.write

    def record(addr: int, value: int) -> None:
        if addr == 0x80:
            cycles.append(machine.clock.cycle)
        write(addr, value)

    scc.write = record  # type: ignore[method-assign]
    machine.run_frame()
    first, second = cycles
    # LD (nn),A is 13 T-states (this test machine adds no M1 wait). With the
    # scanline clock both writes had the scanline's start cycle.
    assert second - first == 13
