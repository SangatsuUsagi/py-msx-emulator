"""The V9938 checks 5S line by line (openspec vdp-sprites "The V9938 checks
5S line by line"): real SONY HB-F1XD SPR5S4.BAS and SPR5S5.BAS."""
import copy

from msx.vdp.v9938 import V9938

_SAT2 = (0x77 << 7) & ~0x1FF  # sprite mode 2 attribute table
_SAT1 = 0x20 << 7  # sprite mode 1 attribute table (R#5 = 0x20)


def _mode2_vdp() -> V9938:
    """GRAPHIC 3 (sprite mode 2): sprites 0-8 on display lines 51-58, entry 9
    ends the list."""
    vdp = V9938()
    vdp.regs[0] = 0x04  # GRAPHIC3 (SCREEN 4)
    vdp.regs[1] = 0x40  # BL
    vdp.regs[5] = 0x77
    for i in range(9):
        vdp.vram[_SAT2 + i * 4] = 50
        vdp.vram[_SAT2 + i * 4 + 1] = i * 16
    vdp.vram[_SAT2 + 9 * 4] = 216
    return vdp


def _read_s0_during(vdp: V9938, line: int) -> int:
    """An S#0 read made while the CPU runs in display line `line`
    (begin_scanline(line - 1) ran last)."""
    vdp.display_line = line - 1
    vdp.regs[15] = 0
    return vdp.read_port(0x99)


def _read_s0(vdp: V9938) -> int:
    vdp.regs[15] = 0
    return vdp.read_port(0x99)


def _vblank_start(vdp: V9938) -> None:
    vdp.begin_scanline(vdp.vblank_start_line)


def test_a_read_after_the_overflow_line_sees_5s_in_sprite_mode_2() -> None:
    assert _read_s0_during(_mode2_vdp(), 55) == 0x48


def test_a_read_after_the_overflow_line_sees_5s_in_sprite_mode_1() -> None:
    vdp = V9938()
    vdp.regs[1] = 0x40  # GRAPHIC1, BL
    vdp.regs[5] = 0x20
    for i in range(5):
        vdp.vram[_SAT1 + i * 4] = 50
        vdp.vram[_SAT1 + i * 4 + 1] = i * 16
    vdp.vram[_SAT1 + 5 * 4] = 0xD0
    assert _read_s0_during(vdp, 55) == 0x44


def test_a_read_before_the_overflow_line_does_not_see_it() -> None:
    vdp = _mode2_vdp()
    assert vdp.status == 0x1F
    assert _read_s0_during(vdp, 30) == 0x1F
    _vblank_start(vdp)
    assert _read_s0(vdp) == 0xC8


def test_a_later_overflow_line_sets_5s_again_after_a_read() -> None:
    vdp = _mode2_vdp()
    _read_s0_during(vdp, 55)
    _vblank_start(vdp)
    assert _read_s0(vdp) == 0xC8


def test_a_pending_f_blocks_the_next_frames_overflow() -> None:
    vdp = _mode2_vdp()
    assert _read_s0_during(vdp, 100) == 0x48
    _vblank_start(vdp)  # F set, not read
    vdp.begin_scanline(0)
    assert _read_s0_during(vdp, 100) == 0x88


def test_a_save_state_keeps_the_checked_lines() -> None:
    vdp = _mode2_vdp()
    _read_s0_during(vdp, 55)
    state = copy.deepcopy(vdp.snapshot_state())
    # VRAM, the registers and S#0 are saved by the common VDP state; the
    # V9938 state carries the check marker.
    restored = _mode2_vdp()
    restored.status = vdp.status
    restored.restore_state(state)
    assert restored._sprite_check_line == 56
    _vblank_start(restored)
    assert _read_s0(restored) == 0xC8
