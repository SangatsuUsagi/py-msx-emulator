import pytest

from msx.cpu import flags as F
from msx.cpu.z80 import Z80
from msx.mapper import FlatMapper
from msx.memory import Memory


def make_cpu(rom: list[int]) -> Z80:
    mem = Memory(
        rom=bytes(rom + [0] * (32768 - len(rom))),
        ram=bytearray(32768),
        mapper1=FlatMapper(None),
    )
    cpu = Z80(read_byte=mem.read, write_byte=mem.write)
    cpu.registers.SP = 0xFFFF
    return cpu


def test_int_mode1() -> None:
    cpu = make_cpu([0x00])  # NOP at 0x0000
    cpu.im = 1
    cpu.iff1 = True
    cpu.int_pending = True
    saved_pc = cpu.registers.PC
    cycles = cpu.step()
    assert cpu.registers.PC == 0x0038
    assert cycles == 13
    assert cpu.iff1 is False
    # previous PC should be on the stack
    sp = cpu.registers.SP
    lo = cpu.read_byte(sp)
    hi = cpu.read_byte((sp + 1) & 0xFFFF)
    assert (hi << 8) | lo == saved_pc


def test_int_mode1_ignored_when_di() -> None:
    cpu = make_cpu([0x00])
    cpu.im = 1
    cpu.iff1 = False
    cpu.int_pending = True
    cpu.step()
    assert cpu.registers.PC == 1  # NOP executed normally
    assert cpu.int_pending is True  # still pending


def test_int_mode2() -> None:
    rom = [0x00] * 32768
    # vector table at 0x3E00 (I=0x1F, so addr = 0x1FFF; read two bytes there)
    # Use I=0x00, addr=0x00FF, write jump target there
    rom[0x00FF] = 0x00
    rom[0x0100] = 0x20  # target PC = 0x2000
    cpu = make_cpu(rom)
    cpu.im = 2
    cpu.iff1 = True
    cpu.int_pending = True
    cpu.registers.I = 0x00
    cpu.step()
    assert cpu.registers.PC == 0x2000


def test_nmi_fires_when_di() -> None:
    cpu = make_cpu([0x00])
    cpu.iff1 = False
    cpu.nmi_pending = True
    cycles = cpu.step()
    assert cpu.registers.PC == 0x0066
    assert cpu.iff1 is False
    assert cycles == 11


def test_nmi_fires_when_ei() -> None:
    cpu = make_cpu([0x00])
    cpu.iff1 = True
    cpu.nmi_pending = True
    cpu.step()
    assert cpu.registers.PC == 0x0066
    assert cpu.iff1 is False


def _nmi_retn_cpu() -> Z80:
    rom = [0x00] * 0x0068
    rom[0x0066] = 0xED
    rom[0x0067] = 0x45  # RETN at the NMI vector
    return make_cpu(rom)


def test_nmi_clears_iff1_and_keeps_iff2() -> None:
    # Spec "NMI acceptance keeps IFF2": UM0080 p.18, only IFF1 resets.
    cpu = _nmi_retn_cpu()
    cpu.registers.PC = 0x0010
    cpu.iff1 = True
    cpu.iff2 = True
    cpu.nmi_pending = True
    cpu.step()
    assert cpu.iff1 is False
    assert cpu.iff2 is True
    assert cpu.registers.PC == 0x0066
    sp = cpu.registers.SP
    assert cpu.read_byte(sp) | (cpu.read_byte((sp + 1) & 0xFFFF) << 8) == 0x0010


def test_retn_restores_the_pre_nmi_enable_state() -> None:
    cpu = _nmi_retn_cpu()
    cpu.iff1 = True
    cpu.iff2 = True
    cpu.nmi_pending = True
    cpu.step()  # accept NMI
    cpu.step()  # RETN: IFF1 <- IFF2
    assert cpu.iff1 is True


def test_nmi_taken_with_interrupts_disabled_stays_disabled_after_retn() -> None:
    cpu = _nmi_retn_cpu()
    cpu.iff1 = False
    cpu.iff2 = False
    cpu.nmi_pending = True
    cpu.step()  # accept NMI
    cpu.step()  # RETN
    assert cpu.iff1 is False


def test_a_nested_nmi_keeps_the_first_saved_state() -> None:
    cpu = _nmi_retn_cpu()
    cpu.iff1 = True
    cpu.iff2 = True
    cpu.nmi_pending = True
    cpu.step()  # first NMI: IFF1 <- False, IFF2 kept
    cpu.nmi_pending = True
    cpu.step()  # second NMI inside the handler
    assert cpu.iff2 is True
    cpu.step()  # RETN of the second handler
    assert cpu.iff1 is True


def _ld_a_ir_cpu(op: int) -> Z80:
    cpu = make_cpu([0xED, op, 0x00])  # LD A,I or LD A,R, then NOP
    cpu.im = 1
    cpu.iff1 = True
    cpu.iff2 = True
    return cpu


@pytest.mark.parametrize("op", [0x57, 0x5F])  # LD A,I / LD A,R
def test_an_interrupt_accepted_after_ld_a_ir_clears_pv(op: int) -> None:
    # Spec "LD A,I and LD A,R read P/V 0 when an interrupt is accepted after
    # them": UM0080 p.92-93.
    cpu = _ld_a_ir_cpu(op)
    cpu.step()  # LD A,I / LD A,R: P/V <- IFF2 (1)
    assert cpu.registers.F & F.FLAG_PV
    cpu.int_pending = True
    cpu.step()  # interrupt accepted directly after it
    assert cpu.registers.PC == 0x0038
    assert not cpu.registers.F & F.FLAG_PV


def test_no_interrupt_keeps_pv_after_ld_a_i() -> None:
    cpu = _ld_a_ir_cpu(0x57)
    cpu.step()  # LD A,I
    cpu.step()  # NOP, no interrupt
    assert cpu.registers.F & F.FLAG_PV


def test_an_interrupt_after_a_later_instruction_keeps_pv() -> None:
    cpu = _ld_a_ir_cpu(0x57)
    cpu.step()  # LD A,I
    cpu.step()  # NOP
    cpu.int_pending = True
    cpu.step()  # interrupt accepted after the NOP
    assert cpu.registers.PC == 0x0038
    assert cpu.registers.F & F.FLAG_PV


def test_an_nmi_after_ld_a_i_keeps_pv_and_ends_the_effect() -> None:
    cpu = _ld_a_ir_cpu(0x57)
    cpu.step()  # LD A,I
    cpu.nmi_pending = True
    cpu.int_pending = True
    cpu.step()  # NMI accepted: P/V unchanged
    assert cpu.registers.F & F.FLAG_PV
    cpu.iff1 = True  # let the maskable interrupt in right after the NMI
    cpu.step()
    assert cpu.registers.PC == 0x0038
    assert cpu.registers.F & F.FLAG_PV


def test_halt_nop_loop() -> None:
    cpu = make_cpu([0x76])  # HALT
    cpu.step()
    assert cpu.halted is True
    cycles = cpu.step()
    assert cpu.halted is True
    assert cycles == 4
    assert cpu.registers.PC == 1  # PC stays after HALT


def test_nmi_wakes_cpu_from_halt() -> None:
    cpu = make_cpu([0x76])  # HALT
    cpu.step()
    assert cpu.halted is True
    cpu.nmi_pending = True
    cpu.step()
    assert cpu.halted is False
    assert cpu.registers.PC == 0x0066


def test_maskable_interrupt_wakes_cpu_from_halt() -> None:
    cpu = make_cpu([0x76])  # HALT
    cpu.im = 1
    cpu.iff1 = True
    cpu.step()  # HALT
    assert cpu.halted is True
    cpu.int_pending = True
    cpu.step()
    assert cpu.halted is False
    assert cpu.registers.PC == 0x0038


def test_di_clears_iff1_and_iff2() -> None:
    cpu = make_cpu([0xF3])  # DI
    cpu.iff1 = True
    cpu.iff2 = True
    cpu.step()
    assert cpu.iff1 is False
    assert cpu.iff2 is False
    assert cpu.registers.PC == 1


def test_ei_sets_iff1_iff2_and_ei_pending() -> None:
    cpu = make_cpu([0xFB])  # EI
    cpu.iff1 = False
    cpu.iff2 = False
    cpu.step()
    assert cpu.iff1 is True
    assert cpu.iff2 is True
    assert cpu.ei_pending is True
    assert cpu.registers.PC == 1


# ===========================================================================
# EI one-instruction interrupt-enable delay (Z80 User Manual — EI: "the
# maskable interrupt is not accepted until after the instruction following
# EI is executed"; see openspec/specs/cpu-z80/spec.md, "EI interrupt-enable
# delay").
# ===========================================================================


def test_interrupt_after_ei_is_delayed_one_instruction() -> None:
    cpu = make_cpu([0xFB, 0x00])  # EI; NOP
    cpu.im = 1
    cpu.int_pending = True
    cpu.step()  # EI: iff1/iff2 -> True, ei_pending -> True
    assert cpu.registers.PC == 1
    assert cpu.int_pending is True  # not yet taken
    cpu.step()  # NOP: interrupt gated by ei_pending, executes normally
    assert cpu.registers.PC == 2
    assert cpu.int_pending is True  # still not taken
    assert cpu.ei_pending is False  # cleared once this step elapsed
    cpu.step()  # interrupt accepted on the next boundary
    assert cpu.registers.PC == 0x0038
    assert cpu.int_pending is False


def test_interrupt_not_taken_during_ei_itself() -> None:
    cpu = make_cpu([0xFB])  # EI
    cpu.im = 1
    cpu.iff1 = False
    cpu.int_pending = True
    cpu.step()  # EI executes normally; not vectored to 0x0038
    assert cpu.registers.PC == 1
    assert cpu.iff1 is True
    assert cpu.int_pending is True  # still pending, not consumed


# --- R refresh on interrupt acceptance and HALT (openMSX incR per M1) -------

def test_maskable_interrupt_acceptance_increments_r() -> None:
    for im in (1, 2):
        cpu = make_cpu([0x00])
        cpu.im = im
        cpu.iff1 = True
        cpu.int_pending = True
        cpu.registers.R = 0x7F
        cpu.step()
        assert cpu.registers.R == 0x00, f"IM {im}"  # bit 7 kept, low 7 bits wrap


def test_nmi_acceptance_increments_r() -> None:
    cpu = make_cpu([0x00])
    cpu.nmi_pending = True
    cpu.registers.R = 0x80
    cpu.step()
    assert cpu.registers.R == 0x81


def test_each_halted_nop_increments_r() -> None:
    cpu = make_cpu([0x76])  # HALT
    cpu.step()
    cpu.registers.R = 0x10
    for _ in range(3):
        cpu.step()
    assert cpu.registers.R == 0x13


# --- step_halted_batch: equivalent to unrolled step() calls while halted ----
# (Machine._run_lines_fast's HALT-batching optimization; see openspec cpu-z80
# "Batched HALT execution is externally transparent".)


def _run_unrolled(cpu: Z80, budget: int) -> int:
    """Reference behavior step_halted_batch / step_idle_batch must match: keep
    calling step() (CPU already idle -- halted or just past a JR $ -- with no
    interrupt pending) until at least `budget` T-states have elapsed, exactly
    as Machine's un-batched loop does."""
    total = 0
    while total < budget:
        total += cpu.step()
    return total


def test_batch_matches_unrolled_steps_exact_multiple() -> None:
    cpu = make_cpu([0x76])  # HALT
    cpu.step()
    cpu.registers.R = 0x10
    budget = 4 * 5  # exactly 5 HALT-NOPs at stride 4 (m1_wait_states=0)
    n = cpu.step_halted_batch(budget)
    assert n == budget
    assert cpu.registers.R == 0x15


def test_batch_matches_unrolled_steps_non_multiple_budget() -> None:
    # budget not a multiple of the stride: batch must overshoot by the same
    # amount an unrolled `while total < budget: total += step()` loop would.
    reference = make_cpu([0x76])
    reference.step()
    reference.registers.R = 0x20
    budget = 4 * 3 + 1
    expected_total = _run_unrolled(reference, budget)

    batched = make_cpu([0x76])
    batched.step()
    batched.registers.R = 0x20
    n = batched.step_halted_batch(budget)

    assert n == expected_total
    assert batched.registers.R == reference.registers.R


def test_batch_respects_m1_wait_states() -> None:
    cpu = make_cpu([0x76])
    cpu.m1_wait_states = 1
    cpu.step()
    cpu.registers.R = 0x00
    budget = 7  # stride is 5 (4 + 1); ceil(7/5) = 2 steps
    n = cpu.step_halted_batch(budget)
    assert n == 10
    assert cpu.registers.R == 0x02


def test_batch_preserves_r_bit7_across_wraparound() -> None:
    cpu = make_cpu([0x76])
    cpu.step()
    cpu.registers.R = 0x80 | 0x7E  # bit 7 set, low bits near wraparound
    n = cpu.step_halted_batch(4 * 4)  # 4 HALT-NOPs: 0x7E -> 0x02 (mod 128)
    assert n == 16
    assert cpu.registers.R == 0x82


# --- step_idle_batch: JR $ repeats equivalent to unrolled step() calls -------
# (openspec cpu-z80 "Batched JR-to-self execution is externally transparent"
# and "A JR-to-self batch re-checks the code at PC".)

_JR_AT = 0x4000
_JR_COST = 12 + 1  # JR $ T-states at _ram_cpu's default m1_wait=1


def _ram_cpu(code: list[int], m1_wait: int = 1) -> tuple[Z80, bytearray]:
    """CPU over flat 64 KB RAM with `code` at _JR_AT, PC there."""
    mem = bytearray(0x10000)
    mem[_JR_AT : _JR_AT + len(code)] = bytes(code)
    cpu = Z80(read_byte=mem.__getitem__, write_byte=mem.__setitem__)
    cpu.m1_wait_states = m1_wait
    cpu.registers.PC = _JR_AT
    cpu.registers.SP = 0xFF00
    return cpu, mem


def _registers(cpu: Z80) -> tuple[int, ...]:
    r = cpu.registers
    return (r.AF, r.BC, r.DE, r.HL, r.IX, r.IY, r.SP, r.PC, r.WZ, r.I, r.R,
            cpu._clock.instruction_pc, cpu.q, cpu.q_next, int(cpu.ei_pending))


def test_jr_self_sets_the_idle_hint() -> None:
    cpu, _ = _ram_cpu([0x18, 0xFE])
    cpu.step()
    assert cpu.idle_hint is True
    other, _ = _ram_cpu([0x18, 0x00])  # JR +0: not a jump to itself
    other.step()
    assert other.idle_hint is False


def test_halt_sets_the_idle_hint() -> None:
    cpu = make_cpu([0x76])
    cpu.step()
    assert cpu.idle_hint is True


def test_jr_self_batch_matches_unrolled_steps() -> None:
    # Spec "A batch of k JR $ repeats matches k unrolled step() calls".
    k = 7
    reference, _ = _ram_cpu([0x37, 0x18, 0xFE])  # SCF (sets Q) then JR $
    batched, _ = _ram_cpu([0x37, 0x18, 0xFE])
    for cpu in (reference, batched):
        cpu.step()
        cpu.step()
        cpu.registers.R = 0x10
    expected = _run_unrolled(reference, _JR_COST * k)

    n = batched.step_idle_batch(_JR_COST * k)

    assert n == expected == _JR_COST * k
    assert _registers(batched) == _registers(reference)
    assert batched.registers.R == 0x10 + k


def test_jr_self_batch_non_multiple_budget_overshoots_the_same_way() -> None:
    # Spec "A budget not a multiple of the repeat cost overshoots the same way".
    reference, _ = _ram_cpu([0x18, 0xFE])
    batched, _ = _ram_cpu([0x18, 0xFE])
    reference.step()
    batched.step()
    budget = _JR_COST * 3 + 5
    expected = _run_unrolled(reference, budget)

    n = batched.step_idle_batch(budget)

    assert n == expected == _JR_COST * 4
    assert _registers(batched) == _registers(reference)


def test_jr_self_batch_respects_m1_wait_states() -> None:
    cpu, _ = _ram_cpu([0x18, 0xFE], m1_wait=0)
    cpu.step()
    cpu.registers.R = 0x00
    assert cpu.step_idle_batch(25) == 36  # stride 12: ceil(25/12) = 3
    assert cpu.registers.R == 0x03


def test_jr_self_batch_preserves_r_bit7_across_wraparound() -> None:
    cpu, _ = _ram_cpu([0x18, 0xFE])
    cpu.step()
    cpu.registers.R = 0x80 | 0x7E
    cpu.step_idle_batch(_JR_COST * 4)
    assert cpu.registers.R == 0x82


def test_jr_self_batch_falls_back_when_code_at_pc_changed() -> None:
    # Spec "Changed code at PC falls back to one step".
    cpu, mem = _ram_cpu([0x18, 0xFE])
    cpu.step()
    mem[_JR_AT] = 0x00  # NOP

    n = cpu.step_idle_batch(_JR_COST * 10)

    assert n == 5  # one NOP: 4 + M1 wait
    assert cpu.registers.PC == _JR_AT + 1
    assert cpu.idle_hint is False


def test_jr_self_batch_falls_back_when_pc_moved() -> None:
    cpu, _ = _ram_cpu([0x18, 0xFE, 0x00])
    cpu.step()
    cpu.registers.PC = _JR_AT + 2  # e.g. a debugger register write: NOP there

    n = cpu.step_idle_batch(_JR_COST * 10)

    assert n == 5  # one NOP: 4 + M1 wait
    assert cpu.registers.PC == _JR_AT + 3
    assert cpu.idle_hint is False


def test_prefixed_jr_self_is_not_batched() -> None:
    # Spec "A prefixed JR $ is not batched": DD 18 FE jumps to the 18, so PC
    # is not the start of the instruction just executed.
    cpu, _ = _ram_cpu([0xDD, 0x18, 0xFE])
    cpu.step()
    assert cpu.registers.PC == _JR_AT + 1
    reference, _ = _ram_cpu([0xDD, 0x18, 0xFE])
    reference.step()
    expected = reference.step()

    n = cpu.step_idle_batch(_JR_COST * 10)

    assert n == expected
    assert _registers(cpu) == _registers(reference)


def test_interrupt_acceptance_clears_the_idle_hint() -> None:
    cpu, _ = _ram_cpu([0x18, 0xFE])
    cpu.im = 1
    cpu.iff1 = True
    cpu.step()
    assert cpu.idle_hint is True
    cpu.int_pending = True
    cpu.step()
    assert cpu.registers.PC == 0x0038
    assert cpu.idle_hint is False


def test_nmi_and_reset_clear_the_idle_hint() -> None:
    cpu, _ = _ram_cpu([0x18, 0xFE])
    cpu.step()
    cpu.nmi_pending = True
    cpu.step()
    assert cpu.idle_hint is False
    cpu.idle_hint = True
    cpu.reset()
    assert cpu.idle_hint is False


# --- MEMPTR (WZ) ---------------------------------------------------------


def test_interrupt_acceptance_sets_memptr_to_handler_address() -> None:
    # Spec "Interrupt acceptance sets MEMPTR to the handler address".
    cpu = make_cpu([0x00])
    cpu.im = 1
    cpu.iff1 = True
    cpu.int_pending = True
    cpu.step()
    assert cpu.registers.WZ == 0x0038


def test_im2_acceptance_sets_memptr_to_vector_target() -> None:
    rom = [0x00] * 32768
    rom[0x00FF] = 0x34
    rom[0x0100] = 0x12
    cpu = make_cpu(rom)
    cpu.im = 2
    cpu.iff1 = True
    cpu.int_pending = True
    cpu.registers.I = 0x00
    cpu.step()
    assert cpu.registers.WZ == 0x1234


def test_nmi_acceptance_sets_memptr() -> None:
    cpu = make_cpu([0x00])
    cpu.nmi_pending = True
    cpu.step()
    assert cpu.registers.WZ == 0x0066
