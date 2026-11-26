from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

from msx.clock import CoreClock
from msx.cpu import flags as F
from msx.cpu import opcodes_main as _opcodes_main
from msx.cpu.registers import Registers

if TYPE_CHECKING:
    from msx.trace import TraceLog


# PORT-NOTE: this module-level binding aliases opcodes_main._DISPATCH so the
#   hot fetch path does a single indexed call instead of the two-stage
#   _execute -> execute -> _DISPATCH lookup a naive translation would produce.
#   opcodes_main references Z80 only for type checking (TYPE_CHECKING-guarded),
#   so this top-level import does not create a runtime import cycle; the list
#   is populated in place by opcodes_main._build_dispatch() at import, so this
#   reference stays valid for the module's lifetime.
# Rust equivalent: no separate alias needed — call the dispatch function/table
#   directly from the fetch loop; module-level `static`/`const` tables are
#   already directly nameable without an indirection layer.
# C++ equivalent: same — reference the dispatch table directly, or hold a
#   pointer/reference to it as a member if ownership needs to be explicit.
# Kept as-is here because: avoids one extra Python attribute lookup per
#   instruction fetch; this indirection exists only to work around Python's
#   two-hop module-attribute-then-call cost, which Rust/C++ don't have.
_DISPATCH: list[Callable[[Z80], int]] = _opcodes_main._DISPATCH


def _noop_read(_port: int) -> int:
    return 0xFF


def _noop_write(_port: int, _value: int) -> None:
    pass


@dataclass(slots=True)
class Z80:
    """The Z80 core. step() runs one instruction, or accepts an interrupt, and
    returns the T-states it took. The bus is the read_byte/write_byte hooks."""

    # PORT-NOTE: these bus hooks are stored as Python closures (bound methods
    #   assigned at wiring time by Machine.__post_init__).
    # Rust equivalent: a trait object (`Box<dyn Bus>`) or a feature-flagged
    #   field resolved once at construction, not a runtime method swap.
    # C++ equivalent: a virtual `Bus` interface pointer, or a `std::function`
    #   assigned once at construction — Rust/C++ have no equivalent of
    #   reassigning an instance's bound method at runtime.
    # Kept as-is here because: read on every memory/port access (the hottest
    #   accessor pattern after opcode dispatch itself); CPython's bound-method
    #   call here is already close to the cheapest indirection Python offers,
    #   and resolving it once at construction (as Machine.__post_init__ does)
    #   keeps the per-access cost to a single call with no branch.
    read_byte: Callable[[int], int]
    write_byte: Callable[[int, int], None]
    read_port: Callable[[int], int] = field(default=_noop_read)
    write_port: Callable[[int, int], None] = field(default=_noop_write)
    registers: Registers = field(default_factory=Registers)
    halted: bool = False
    # Performance hint for step_idle_batch(), not CPU state: set by HALT and
    # by JR $ (18 FE); cleared on interrupt/NMI acceptance, reset, and when
    # step_idle_batch() falls back to step(). A stale True only costs one
    # fallback step().
    # PORT-NOTE: never serialized -- MachineSnapshot is built field by field
    #   without it, and msx/state.py _restore_snapshot sets it from halted.
    # Rust equivalent: #[serde(skip)] (or keep it out of the serialized CPU
    #   state struct) and set it from `halted` in the restore path.
    # C++ equivalent: leave it out of the save-state struct; set it on load.
    # Kept as-is here because: the hand-built snapshot already excludes it.
    idle_hint: bool = False
    iff1: bool = False
    iff2: bool = False
    im: int = 0
    int_pending: bool = False
    nmi_pending: bool = False
    ei_pending: bool = False
    # Q (u8): the flags the ALU latched in the previous instruction (its new F
    # if it wrote F, else 0), read by SCF/CCF. Each step() moves q_next (u8)
    # into q and clears q_next; every handler whose ALU writes F sets q_next
    # to the new F. POP AF and EX AF,AF' load F without the ALU and leave it.
    q: int = 0
    q_next: int = 0
    # Set by LD A,I / LD A,R, cleared when the next instruction starts or an
    # NMI is accepted. A maskable interrupt accepted while it is set clears
    # the P/V flag the instruction set from IFF2 (UM0080 p.92-93).
    ld_a_ir_pending: bool = False
    # Extra T-states added per M1 (opcode fetch). 0 = pure datasheet Z80 (keeps
    # the core reusable for non-MSX systems); MSX machines configure 1 (the MSX
    # M1 wait state -- Sony MSX Technical Handbook: "1 WAIT in M1 CYCLE" --
    # matching openMSX Z80 WAIT_CYCLES=1). Supplied at construction
    # from the machine config.
    m1_wait_states: int = 0
    # The machine's trace buffer while TRACE_DEBUG is on, None otherwise
    # (Machine.set_trace_kinds): step() keeps the instruction history in
    # it, so the per-instruction cost with the kind off is one None check.
    _trace: TraceLog | None = field(default=None, repr=False)
    # The emulated time (msx/clock.py): step() writes the address of each
    # instruction into it. build_machine gives the machine's record.
    _clock: CoreClock = field(default_factory=CoreClock, repr=False)

    def reset(self) -> None:
        self.registers.reset()
        self.halted = False
        self.idle_hint = False
        self.iff1 = False
        self.iff2 = False
        self.im = 0
        self.int_pending = False
        self.nmi_pending = False
        self.ei_pending = False
        self.q = 0
        self.q_next = 0
        self.ld_a_ir_pending = False

    def _fetch(self) -> int:
        """Read an operand/address/displacement byte at PC (not an M1 cycle: R unchanged)."""
        b = self.read_byte(self.registers.PC)
        self.registers.PC = (self.registers.PC + 1) & 0xFFFF
        return b

    def _fetch_opcode(self) -> int:
        """Read the opcode byte after a CB/DD/ED/FD prefix: an M1 cycle, so R refreshes.

        Not used for the DDCB/FDCB displacement and opcode bytes, which are
        not M1 reads (read with _fetch()).

        R counts M1 cycles only: confirmed on a real SONY HB-F1XD
        (2026-10-07: NOP, LD HL,nn, LD A,(nn), LD (IX+d),n and RLC B add
        1 1 1 2 2), as the Z80 documentation and
        references/z80 (on_m1_fetch_cycle vs on_fetch_cycle) say. R is a 7-bit
        refresh counter: bit 7 is kept and only changes via LD R,A.
        """
        b = self.read_byte(self.registers.PC)
        self.registers.PC = (self.registers.PC + 1) & 0xFFFF
        r = self.registers.R
        self.registers.R = (r & 0x80) | ((r + 1) & 0x7F)
        return b

    def _inc_r(self) -> None:
        """Refresh R for an M1 cycle with no opcode fetch (interrupt
        acknowledge, halted NOP): low 7 bits increment, bit 7 kept."""
        r = self.registers.R
        self.registers.R = (r & 0x80) | ((r + 1) & 0x7F)

    def step_halted_batch(self, budget: int) -> int:
        """Advance a run of consecutive halted-NOP M1 cycles in one call.

        Equivalent to calling step() ceil(budget / (4 + m1_wait_states)) times
        in a row while halted (same R value and T-state total afterwards,
        including the same "last step overshoots budget" behavior an unrolled
        caller loop already has) -- valid ONLY while, for the whole span:
        self.halted is True, self.nmi_pending is False, and
        (self.int_pending and self.iff1 and not self.ei_pending) is False (the
        exact negation of step()'s own NMI/interrupt-accept conditions, which
        are the only things step() checks before its halted branch and which
        the halted branch itself never mutates). The caller must also confirm
        nothing else can flip int_pending mid-span (e.g. a V9938 command
        engine interrupt) before choosing to call this instead of step().
        budget must be >= 1 (callers pass line_end - total while total <
        line_end); the result is in [budget, budget + stride - 1].
        """
        stride = 4 + self.m1_wait_states
        steps = (budget + stride - 1) // stride  # ceil division
        reg = self.registers
        reg.R = (reg.R & 0x80) | ((reg.R + steps) & 0x7F)
        return steps * stride

    def step_idle_batch(self, budget: int) -> int:
        """Advance an idle CPU (self.idle_hint set) by about budget T-states.

        Halted: step_halted_batch(budget). Otherwise the hint says the last
        instruction was JR $ (18 FE); after one JR $ the state is a fixed
        point except R (that JR $ already cleared ei_pending), so
        k = ceil(budget / (12 + m1_wait_states)) repeats only advance R by k
        and leave Q = 0, as k step() calls would. The caller must guarantee
        step_halted_batch()'s NMI / interrupt-accept / int_pending-stability
        conditions, with self.idle_hint in place of self.halted, and
        budget >= 1. If PC is not the start of the last instruction or the
        code at PC is no longer 18 FE (debugger write, DD/FD-prefixed JR),
        the hint is dropped and one step() runs.
        """
        if self.halted:
            return self.step_halted_batch(budget)
        reg = self.registers
        pc = reg.PC
        if (
            pc != self._clock.instruction_pc
            or self.read_byte(pc) != 0x18
            or self.read_byte((pc + 1) & 0xFFFF) != 0xFE
        ):
            self.idle_hint = False
            return self.step()
        stride = 12 + self.m1_wait_states
        steps = (budget + stride - 1) // stride  # ceil division
        # PORT-NOTE: compute R + steps in u32 (as in step_halted_batch); R is
        #   u8 and only the low 7 bits of steps matter, so narrowing steps to
        #   u8 before the add would overflow.
        # Rust equivalent: ((reg.r as u32 + steps) & 0x7F) as u8.
        # C++ equivalent: the same with uint32_t; Zig widens u8 + u32 itself.
        # Kept as-is here because: Python ints do not overflow.
        reg.R = (reg.R & 0x80) | ((reg.R + steps) & 0x7F)
        self.q = 0
        return steps * stride

    def _fetch_word(self) -> int:
        lo = self._fetch()
        hi = self._fetch()
        return (hi << 8) | lo

    def _push(self, value: int) -> None:
        r = self.registers
        r.SP = (r.SP - 1) & 0xFFFF
        self.write_byte(r.SP, (value >> 8) & 0xFF)
        r.SP = (r.SP - 1) & 0xFFFF
        self.write_byte(r.SP, value & 0xFF)

    def _pop(self) -> int:
        r = self.registers
        lo = self.read_byte(r.SP)
        r.SP = (r.SP + 1) & 0xFFFF
        hi = self.read_byte(r.SP)
        r.SP = (r.SP + 1) & 0xFFFF
        return (hi << 8) | lo

    def step(self) -> int:
        if self.nmi_pending:
            self.nmi_pending = False
            self.halted = False
            self.idle_hint = False
            # Only IFF1 is cleared: IFF2 keeps the pre-NMI enable state for
            # RETN (IFF1<-IFF2), also across a nested NMI (UM0080 p.18).
            self.iff1 = False
            self.ld_a_ir_pending = False
            self._inc_r()
            self.q_next = 0  # returns before the Q shift: next instruction sees Q = 0
            self._push(self.registers.PC)
            self.registers.PC = 0x0066
            self.registers.WZ = 0x0066  # MEMPTR = handler address (openMSX nmi)
            return 11

        # EI enables interrupts only *after* the instruction following it, so an
        # interrupt accepted here is suppressed for exactly one instruction when
        # ei_pending is set. ei_pending is cleared below so the delay lasts a
        # single instruction (e.g. the RET in C-BIOS's EI;RET interrupt epilogue
        # must run before the next interrupt is taken).
        # KEEP IN SYNC: this condition's negation (the "would_accept_interrupt"
        #   local) is re-derived in msx/machine.py's two _run_lines_fast loop
        #   bodies, to decide when step_idle_batch() is safe to use instead
        #   of calling step() once per HALT-NOP or JR $ -- see the
        #   step_halted_batch / step_idle_batch docstrings for the
        #   equivalence this depends on.
        if self.int_pending and self.iff1 and not self.ei_pending:
            self.int_pending = False
            self.halted = False
            self.idle_hint = False
            self.iff1 = False
            self.iff2 = False
            if self.ld_a_ir_pending:
                # Accepted directly after LD A,I / LD A,R: P/V reads 0.
                self.registers.F &= ~F.FLAG_PV & 0xFF
                self.ld_a_ir_pending = False
            # Interrupt acknowledge is an M1 cycle: R refreshes (openMSX irqN).
            self._inc_r()
            self.q_next = 0  # returns before the Q shift: next instruction sees Q = 0
            if self.im == 0 or self.im == 1:
                # IM 0: MSX always places 0xFF (RST 38H) on the data bus
                self._push(self.registers.PC)
                self.registers.PC = 0x0038
                self.registers.WZ = 0x0038
                return 13
            if self.im == 2:
                vec_addr = (self.registers.I << 8) | 0xFF
                lo = self.read_byte(vec_addr)
                hi = self.read_byte((vec_addr + 1) & 0xFFFF)
                self._push(self.registers.PC)
                self.registers.PC = (hi << 8) | lo
                self.registers.WZ = self.registers.PC
                return 19

        # One instruction has now elapsed since EI (this step); allow the next
        # interrupt check to fire normally.
        self.ei_pending = False

        if self.halted:
            # A halted CPU keeps executing internal NOPs, each an M1 cycle
            # that refreshes R. Inlined rather than calling _inc_r(): this
            # branch runs every T-state a program spends idling in HALT
            # (the most common execution pattern in MSX software), and the
            # extra Python call overhead measured as a ~15% fps regression
            # on a representative title.
            reg = self.registers
            reg.R = (reg.R & 0x80) | ((reg.R + 1) & 0x7F)
            return 4 + self.m1_wait_states

        r = self.registers
        pc = r.PC
        self._clock.instruction_pc = pc
        self.q = self.q_next
        self.q_next = 0
        self.ld_a_ir_pending = False
        opcode = self.read_byte(pc)
        r.PC = (pc + 1) & 0xFFFF
        r.R = (r.R & 0x80) | ((r.R + 1) & 0x7F)
        if self._trace is not None:
            self._trace.push_history(pc, opcode)
        # + the M1 wait for this opcode fetch. Prefixed instructions add one more
        # per prefix byte inside their prefix handlers (each is its own M1).
        return _DISPATCH[opcode](self) + self.m1_wait_states
