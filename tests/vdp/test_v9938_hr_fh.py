"""V9938 HR start, the line match at the HR start (hscan) and the log line of
a write during HR (openspec vdp-interrupts "Line interrupt match", vdp-v9938
"V9938 S#2 HR follows the display mode", vdp-banded-renderer "A write during
HR is logged for the next line")."""
from msx.machine import Machine
from msx.vdp._v9938_defs import _RegChange
from msx.vdp.v9938 import V9938
from msx.vdp.v9938_renderer import _build_bands
from tests.factories import make_machine_msx2

_DUMMY_EXTROM = bytes(16384)


def _write_r7(vdp: V9938, value: int) -> None:
    vdp.write_port(0x99, value)
    vdp.write_port(0x99, 0x80 | 7)


def _g4_vdp() -> V9938:
    vdp = V9938()
    vdp.regs[0] = 0x06  # GRAPHIC4
    vdp.regs[1] = 0x40  # BL
    return vdp


def test_a_write_before_hr_keeps_the_line() -> None:
    vdp = _g4_vdp()
    vdp.display_line = 30
    vdp._line_cycle = 100
    _write_r7(vdp, 0x05)
    assert _RegChange(30, 7, 0x05) in vdp._reg_write_log


def test_a_write_during_hr_goes_to_the_next_line() -> None:
    vdp = _g4_vdp()
    vdp.display_line = 30
    vdp._line_cycle = 200
    _write_r7(vdp, 0x05)
    assert _RegChange(31, 7, 0x05) in vdp._reg_write_log


def test_a_palette_write_during_hr_goes_to_the_next_line() -> None:
    vdp = _g4_vdp()
    vdp.display_line = 30
    vdp._line_cycle = 200
    vdp.regs[16] = 3
    vdp.write_port(0x9A, 0x77)
    vdp.write_port(0x9A, 0x07)
    entries = [e for e in vdp._reg_write_log if getattr(e, "idx", None) == 3]
    assert entries and entries[0].line == 31


# ---------------------------------------------------------------------------
# Machine level
# ---------------------------------------------------------------------------

def _rom_with_split_isr() -> bytes:
    """EI; HALT; JR $-2 at 0x0000. The IM 1 handler at 0x0038 writes R#7 = 5
    as soon as it runs, reads S#1 (R#15 = 1, clears FH), then EI; JP 0000h
    (the test machine has no RAM for a return address)."""
    rom = bytearray(32768)
    rom[0:4] = bytes([0xFB, 0x76, 0x18, 0xFC])
    rom[0x38:0x38 + 14] = bytes([
        0x3E, 0x05, 0xD3, 0x99,  # LD A,5; OUT (99h),A
        0x3E, 0x87, 0xD3, 0x99,  # LD A,87h; OUT (99h),A  -> R#7
        0xDB, 0x99,              # IN A,(99h)  (S#1: clears FH)
        0xFB, 0xC3, 0x00, 0x00,  # EI; JP 0000h
    ])
    return bytes(rom)


def _line_interrupt_machine(rom: bytes) -> tuple[Machine, V9938]:
    machine = make_machine_msx2(rom, _DUMMY_EXTROM)
    vdp = machine.vdp
    assert isinstance(vdp, V9938)
    vdp.regs[0] = 0x16    # GRAPHIC4 + IE1
    vdp.regs[1] = 0x40    # BL, IE0 clear
    vdp.regs[15] = 1
    vdp.regs[19] = 100
    vdp.regs[23] = 0
    machine.cpu.registers.SP = 0xF000
    machine.cpu.im = 1
    return machine, vdp


def test_the_machine_sets_fh_at_the_hr_start_of_the_line() -> None:
    machine, vdp = _line_interrupt_machine(bytes(32768))
    seen: list[tuple[int, int, int, int]] = []
    hscan = vdp.hscan

    def record(line: int) -> None:
        before = vdp._status1 & 0x01
        hscan(line)
        if (vdp._status1 & 0x01) and not before:
            seen.append((line, vdp.display_line, vdp._line_cycle, len(seen)))

    vdp.hscan = record  # type: ignore[method-assign]
    machine.run_frame(skip_render=True)

    assert len(seen) == 1
    line, display_line, line_cycle, _ = seen[0]
    assert line == 100
    assert display_line == 99  # begin_scanline(100) has not run yet
    assert 176 <= line_cycle < 228


def test_a_line_interrupt_split_starts_on_the_line_after_the_match() -> None:
    machine, vdp = _line_interrupt_machine(_rom_with_split_isr())
    machine.run_frame(skip_render=True)

    r7 = [e for e in vdp._reg_write_log if isinstance(e, _RegChange) and e.reg == 7]
    assert r7 == [_RegChange(100, 7, 0x05)]
    bands = _build_bands(vdp)
    assert [b.y0 for b in bands] == [0, 101]
    assert bands[1].regs[7] == 0x05


def test_stepping_matches_each_line_once() -> None:
    machine, vdp = _line_interrupt_machine(bytes(32768))
    calls: dict[int, int] = {}
    hscan = vdp.hscan

    def count(line: int) -> None:
        calls[line] = calls.get(line, 0) + 1
        hscan(line)

    vdp.hscan = count  # type: ignore[method-assign]
    while vdp.display_line < 102 or vdp.display_line >= 200:
        machine.step()

    # Only the matching line is split, and a step resumed after its HR start
    # does not match it again.
    assert calls == {100: 1}
    assert vdp._status1 & 0x01


# The all-NOP ROM reaches 0x1644 when line 100's CPU cycles start (4 T per
# NOP on this test machine); the write code sits a few NOPs later.
_R19_WRITE_AT = 0x164E


def test_a_compare_written_during_the_line_matches_at_the_line_end() -> None:
    rom = bytearray(32768)
    rom[_R19_WRITE_AT:_R19_WRITE_AT + 10] = bytes([
        0xDB, 0x99,              # IN A,(99h): S#1 (R#15 = 1), clears FH from line 0
        0x3E, 100, 0xD3, 0x99,   # LD A,100; OUT (99h),A
        0x3E, 0x93, 0xD3, 0x99,  # LD A,93h; OUT (99h),A  -> R#19 = 100
    ])
    machine, vdp = _line_interrupt_machine(bytes(rom))
    vdp.regs[19] = 0
    seen: list[tuple[int, int]] = []
    begin = vdp.begin_scanline

    def on_begin(line: int) -> None:
        before = vdp._status1 & 0x01
        begin(line)
        if line == 100:
            seen.append((before, vdp._status1 & 0x01))

    vdp.begin_scanline = on_begin  # type: ignore[method-assign]
    machine.run_frame(skip_render=True)

    # The write ran in line 100's cycles (display_line 99), before its HR start.
    assert _RegChange(99, 19, 100) in vdp._reg_write_log
    assert seen == [(0, 1)]  # not set at the HR start, set at the line end
