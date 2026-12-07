"""Tests for V9938 S#1 (status register 1) and irq_pending()."""
from msx.vdp._geometry import NTSC_LINES_PER_FRAME
from msx.vdp.v9938 import V9938


def make_vdp() -> V9938:
    vdp = V9938()
    vdp.regs[1] |= 0x40  # BL
    return vdp


# ---------------------------------------------------------------------------
# S#1: FH read/clear
# ---------------------------------------------------------------------------

def test_s1_fh_read_returns_1_when_set() -> None:
    vdp = make_vdp()
    vdp._status1 = 0x01
    vdp.regs[15] = 1
    result = vdp.read_port(0x99)
    assert result & 0x01


def test_s1_fh_cleared_after_read() -> None:
    vdp = make_vdp()
    vdp._status1 = 0x01
    vdp.regs[15] = 1
    vdp.read_port(0x99)
    assert not (vdp._status1 & 0x01)


def test_s1_read_does_not_affect_s0_f_flag() -> None:
    vdp = make_vdp()
    vdp.status |= 0x80
    vdp._status1 = 0x01
    vdp.regs[15] = 1
    vdp.read_port(0x99)
    assert vdp.status & 0x80


def test_s0_read_does_not_affect_s1_fh() -> None:
    vdp = make_vdp()
    vdp._status1 = 0x01
    vdp.regs[15] = 0
    vdp.read_port(0x99)
    assert vdp._status1 & 0x01


def test_s1_vdp_id_bits_zero_when_fh_clear() -> None:
    # vdp-interrupts "S#1 VDP ID bits read as zero": bit 6 (LPS) reads 1
    # (real SONY HB-F1XD, STATHI.BAS 2026-11-25).
    vdp = make_vdp()
    vdp._status1 = 0x00
    vdp.regs[15] = 1
    result = vdp.read_port(0x99)
    assert result == 0x40


def test_s1_bit_6_stays_1_after_a_read() -> None:
    # vdp-interrupts "S#1 bit 6 stays 1 after a read".
    vdp = make_vdp()
    vdp._status1 = 0x01
    vdp.regs[15] = 1
    assert vdp.read_port(0x99) == 0x41
    assert vdp.read_port(0x99) == 0x40
    assert vdp._status1 == 0x00


def test_s1_peek_matches_a_port_read() -> None:
    vdp = make_vdp()
    vdp._status1 = 0x01
    assert vdp.peek_status_registers()[1] == 0x41
    vdp.regs[15] = 1
    assert vdp.read_port(0x99) == 0x41


# ---------------------------------------------------------------------------
# irq_pending: all source combinations
# ---------------------------------------------------------------------------

def test_irq_pending_true_ie0_and_f() -> None:
    vdp = make_vdp()
    vdp.regs[1] |= 0x20  # IE0
    vdp.status |= 0x80
    assert vdp.irq_pending()


def test_irq_pending_true_ie1_and_fh() -> None:
    vdp = make_vdp()
    vdp.regs[0] |= 0x10  # IE1
    vdp._status1 |= 0x01  # FH
    assert vdp.irq_pending()


def test_irq_pending_true_both_sources() -> None:
    vdp = make_vdp()
    vdp.regs[1] |= 0x20
    vdp.regs[0] |= 0x10
    vdp.status |= 0x80
    vdp._status1 |= 0x01
    assert vdp.irq_pending()


def test_irq_pending_false_no_flags() -> None:
    vdp = make_vdp()
    assert not vdp.regs[0] & 0x20  # IE2 clear
    assert not vdp.irq_pending()


def _write_reg(vdp: V9938, reg: int, value: int) -> None:
    vdp.write_port(0x99, value)
    vdp.write_port(0x99, 0x80 | reg)


def test_ie2_asserts_irq_on_its_own() -> None:
    """R#0 IE2 alone raises the interrupt (real HB-F1XD, S1LPIE.BAS, 2026-12-07)."""
    vdp = make_vdp()
    assert not vdp.irq_pending()
    _write_reg(vdp, 0, vdp.regs[0] | 0x20)
    assert vdp.irq_pending()
    assert vdp.irq


def test_status_reads_do_not_clear_ie2() -> None:
    """S#0 and S#1 reads leave the IE2 interrupt asserted (real HB-F1XD,
    S1LPIE2.BAS cases 2 and 3, 2026-12-07)."""
    vdp = make_vdp()
    _write_reg(vdp, 0, vdp.regs[0] | 0x20)
    vdp.regs[15] = 0
    vdp.read_port(0x99)
    assert vdp.irq_pending()
    vdp.regs[15] = 1
    vdp.read_port(0x99)
    assert vdp.irq_pending()
    assert vdp.irq


def test_clearing_ie2_deasserts_irq() -> None:
    vdp = make_vdp()
    _write_reg(vdp, 0, vdp.regs[0] | 0x20)
    assert vdp.irq
    _write_reg(vdp, 0, vdp.regs[0] & ~0x20 & 0xFF)
    assert not vdp.irq
    assert not vdp.irq_pending()


def test_fl_raises_no_interrupt_without_ie2() -> None:
    """LP sets FL but no interrupt without IE2 (real HB-F1XD, S1LPIE.BAS case 5)."""
    vdp = make_vdp()
    _write_reg(vdp, 8, vdp.regs[8] | 0x40)  # LP
    assert vdp.peek_status_registers()[1] & 0x80  # FL
    assert not vdp.irq_pending()
    assert not vdp.irq


def test_irq_deasserts_after_s0_read() -> None:
    vdp = make_vdp()
    vdp.regs[1] |= 0x20
    vdp.status |= 0x80
    assert vdp.irq_pending()
    vdp.regs[15] = 0
    vdp.read_port(0x99)
    assert not vdp.irq_pending()


def test_irq_deasserts_after_s1_read() -> None:
    vdp = make_vdp()
    vdp.regs[0] |= 0x10
    vdp._status1 |= 0x01
    assert vdp.irq_pending()
    vdp.regs[15] = 1
    vdp.read_port(0x99)
    assert not vdp.irq_pending()


def test_irq_cache_updates_on_ie0_register_write() -> None:
    # The machine loop reads the cached vdp.irq; enabling IE0 via a register
    # write while F is already set must refresh the cache immediately.
    vdp = make_vdp()
    vdp.status |= 0x80          # F (VBlank) already pending
    vdp.update_irq()
    assert not vdp.irq         # IE0 not set yet
    vdp.write_port(0x99, 0x40 | 0x20)  # data = BL|IE0
    vdp.write_port(0x99, 0x80 | 1)     # commit to R#1
    assert vdp.irq             # cache refreshed → IRQ pending


def test_irq_cache_updates_on_ie1_register_write() -> None:
    vdp = make_vdp()
    vdp._status1 |= 0x01        # FH pending
    vdp.update_irq()
    assert not vdp.irq         # IE1 not set yet
    vdp.write_port(0x99, 0x10)         # data = IE1 (R#0 bit4)
    vdp.write_port(0x99, 0x80 | 0)     # commit to R#0
    assert vdp.irq


def test_irq_stays_when_one_source_remains() -> None:
    vdp = make_vdp()
    vdp.regs[1] |= 0x20
    vdp.regs[0] |= 0x10
    vdp.status |= 0x80
    vdp._status1 |= 0x01
    # Clear only F (S#0 read)
    vdp.regs[15] = 0
    vdp.read_port(0x99)
    assert vdp.irq_pending()  # FH still pending


# ---------------------------------------------------------------------------
# S#2: HR (horizontal retrace, bit5) and VR (vertical retrace, bit6)
# ---------------------------------------------------------------------------

def test_s2_hr_set_late_in_scanline() -> None:
    vdp = make_vdp()
    vdp.regs[15] = 2
    vdp._line_cycle = 220  # past the display, in horizontal blanking
    assert vdp.read_port(0x99) & 0x20  # HR


def test_s2_hr_clear_early_in_scanline() -> None:
    vdp = make_vdp()
    vdp.regs[15] = 2
    vdp._line_cycle = 10  # active display region
    assert not (vdp.read_port(0x99) & 0x20)


def test_s2_hr_in_a_text_mode() -> None:
    # vdp-v9938 "HR in a text mode": HR is 404 of 1368 VDP ticks, so with
    # 228 T-states per line it rises at T-state 160.
    vdp = make_vdp()
    vdp.regs[1] |= 0x10  # M1: TEXT1
    vdp.regs[15] = 2
    vdp._line_cycle = 159
    assert not (vdp.read_port(0x99) & 0x20)
    vdp._line_cycle = 160
    assert vdp.read_port(0x99) & 0x20


def test_s2_hr_in_a_graphics_mode() -> None:
    # vdp-v9938 "HR in a graphics mode": 312 of 1368 ticks, from T-state 176.
    vdp = make_vdp()
    vdp.regs[0] |= 0x06  # M4 + M3: GRAPHIC4
    vdp.regs[15] = 2
    vdp._line_cycle = 175
    assert not (vdp.read_port(0x99) & 0x20)
    vdp._line_cycle = 176
    assert vdp.read_port(0x99) & 0x20


def test_hr_start_per_mode() -> None:
    # TEXT1, TEXT1Q (M1 + M3) and TEXT2 (M1 + M4) are text modes; M1 + M2 and
    # M1 + M5 are not.
    vdp = make_vdp()
    cases = [
        (0x00, 0x00, 176),  # GRAPHIC1
        (0x00, 0x10, 160),  # TEXT1
        (0x02, 0x10, 160),  # TEXT1Q
        (0x04, 0x10, 160),  # TEXT2
        (0x06, 0x10, 176),  # M1 + M3 + M4
        (0x08, 0x10, 176),  # M1 + M5
        (0x00, 0x18, 176),  # M1 + M2
        (0x0E, 0x00, 176),  # GRAPHIC7
    ]
    for r0, m1m2, want in cases:
        vdp.regs[0] = r0
        vdp.regs[1] = 0x40 | m1m2
        assert vdp.hr_start() == want, (r0, m1m2)


def test_s2_hr_advances_with_tick_and_resets_each_line() -> None:
    vdp = make_vdp()
    vdp.regs[15] = 2
    vdp.tick(220)
    assert vdp.read_port(0x99) & 0x20  # HR set after enough T-states
    vdp.begin_scanline(5)
    assert not (vdp.read_port(0x99) & 0x20)  # reset at the new scanline


def test_s2_hr_preserves_command_bits() -> None:
    vdp = make_vdp()
    vdp._status2 = 0x81  # CE + TR
    vdp._line_cycle = 220
    vdp.regs[15] = 2
    assert vdp.read_port(0x99) == 0x81 | 0x20 | 0x0C  # +HR, +reserved bits 2,3
    assert vdp._status2 == 0x81  # underlying field unchanged


def test_s2_vr_set_during_vblank() -> None:
    vdp = make_vdp()
    vdp.regs[15] = 2
    vdp.begin_scanline(200)  # >= 192 → vertical blanking
    assert vdp.read_port(0x99) & 0x40  # VR


def test_s2_vr_clear_during_active_display() -> None:
    vdp = make_vdp()
    vdp.regs[15] = 2
    vdp.begin_scanline(100)  # active display
    assert not (vdp.read_port(0x99) & 0x40)


# S#2 VR timing (openspec vdp-v9938 "V9938 S#2 VR timing"): real HB-F1XD
# VREDGE.BAS and HRSYNC3.BAS.


def _vr(vdp: V9938) -> bool:
    vdp.regs[15] = 2
    return bool(vdp.read_port(0x99) & 0x40)


def _vr_after_fh(fh_line: int) -> bool:
    """Read S#2 60 T after the FH of fh_line, with the line loop the machine
    runs: hscan at the HR start, begin_scanline at the line end."""
    vdp = make_vdp()
    vdp.regs[0] |= 0x10  # IE1
    vdp.regs[19] = fh_line
    vdp.begin_scanline(fh_line - 1)
    vdp._line_cycle = vdp.hr_start()
    vdp.hscan(fh_line)
    assert vdp._status1 & 0x01  # FH
    elapsed = 60
    left = 228 - vdp.hr_start()
    if elapsed >= left:
        vdp.begin_scanline(fh_line)
        vdp._line_cycle = elapsed - left
    else:
        vdp._line_cycle += elapsed
    return _vr(vdp)


def _vr_lines(height_212: bool, lines: int) -> int:
    vdp = V9938(lines_per_frame=lines)
    vdp.regs[1] |= 0x40
    if height_212:
        vdp.regs[9] |= 0x80
    count = 0
    for line in range(lines):
        vdp.begin_scanline(line)
        if _vr(vdp):
            count += 1
    return count


def test_vr_rises_after_the_fh_of_the_last_display_line() -> None:
    assert _vr_after_fh(191)


def test_vr_is_still_0_after_the_fh_of_the_line_before() -> None:
    assert not _vr_after_fh(190)


def test_vr_length_per_ntsc_frame() -> None:
    assert _vr_lines(False, 262) == 69
    assert _vr_lines(True, 262) == 49


def test_vr_length_in_a_pal_frame() -> None:
    assert _vr_lines(False, 313) == 120


def test_vr_falls_one_line_before_the_display() -> None:
    vdp = make_vdp()
    # The second-last line runs after begin_scanline of the third-last.
    vdp.begin_scanline(262 - 3)
    assert _vr(vdp)
    vdp.begin_scanline(262 - 2)  # now in the last line
    assert not _vr(vdp)


# ---------------------------------------------------------------------------
# S#1 bit 7 (FL) with no light pen or mouse: vdp-interrupts "The V9938 S#1
# FL with no light pen or mouse" (real SONY HB-F1XD, S1LPMS.BAS-S1LPMS3.BAS)
# ---------------------------------------------------------------------------

def _write_r8(vdp: V9938, value: int) -> None:
    vdp.write_port(0x99, value)
    vdp.write_port(0x99, 0x80 | 8)


def _read_s1(vdp: V9938) -> int:
    vdp.regs[15] = 1
    return vdp.read_port(0x99)


def _latch_fl(vdp: V9938) -> None:
    _write_r8(vdp, 0x48)
    _write_r8(vdp, 0x08)


def test_fl_reads_1_while_lp_is_1() -> None:
    vdp = make_vdp()
    _write_r8(vdp, 0x48)
    assert _read_s1(vdp) == 0xC0
    assert _read_s1(vdp) == 0xC0


def test_a_latched_fl_is_read_once_after_lp_is_cleared() -> None:
    vdp = make_vdp()
    _latch_fl(vdp)
    assert _read_s1(vdp) == 0xC0
    assert _read_s1(vdp) == 0x40


def test_time_does_not_clear_fl() -> None:
    vdp = make_vdp()
    _latch_fl(vdp)
    for _ in range(60):
        for line in range(NTSC_LINES_PER_FRAME):
            vdp.begin_scanline(line)
    assert _read_s1(vdp) == 0xC0


def test_ms_latches_nothing() -> None:
    vdp = make_vdp()
    _write_r8(vdp, 0x88)
    assert _read_s1(vdp) == 0xC0
    _write_r8(vdp, 0x08)
    assert _read_s1(vdp) == 0x40


def test_a_reset_clears_fl() -> None:
    vdp = make_vdp()
    _latch_fl(vdp)
    vdp.reset()
    assert _read_s1(vdp) == 0x40


def test_a_save_state_keeps_fl() -> None:
    vdp = make_vdp()
    _latch_fl(vdp)
    restored = make_vdp()
    restored.regs[8] = vdp.regs[8]  # the common VDP state carries R#0-R#27
    restored.restore_state(vdp.snapshot_state())
    assert _read_s1(restored) == 0xC0


def test_an_inspection_read_does_not_clear_fl() -> None:
    vdp = make_vdp()
    _latch_fl(vdp)
    assert vdp.peek_status_registers()[1] == 0xC0
    assert _read_s1(vdp) == 0xC0
