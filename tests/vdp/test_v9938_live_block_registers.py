"""Register writes while a followed block command runs, and S#8/S#9 during
a copy or LMCM (openspec vdp-command-engine "An NY write steers a running
block fill or copy", "DX, DY, NX, SX and SY writes steer a running block
command", "S#8 and S#9 follow a running copy or LMCM"; real SONY HB-F1XD
CMDREG3 and CMDSCAN13, 2026-12-14)."""
from __future__ import annotations

from msx.vdp.v9938 import V9938
from tests.planar_vram import phys

_G4 = 0x06
_G6 = 0x0A
_G7 = 0x0E
_R1_BASE = 0x60
_CE = 0x01
_HMMV = 0xC0
_LMMV = 0x80
_HMMM = 0xD0
_LMMM = 0x90
_YMMM = 0xE0
_LMCM = 0xA0
_DIX = 0x04


def _write_reg(vdp: V9938, reg: int, value: int) -> None:
    vdp.write_port(0x99, value & 0xFF)
    vdp.write_port(0x99, 0x80 | (reg & 0x3F))


def _read_status(vdp: V9938, reg: int) -> int:
    _write_reg(vdp, 15, reg)
    value = vdp.read_port(0x99)
    _write_reg(vdp, 15, 0)
    return value


def _command(vdp: V9938, cmd: int, sx: int = 0, sy: int = 0, dx: int = 0,
             dy: int = 0, nx: int = 0, ny: int = 0, clr: int = 0,
             arg: int = 0) -> None:
    _write_reg(vdp, 17, 32)  # R#17 at R#32, auto-increment on
    for value in (sx & 0xFF, sx >> 8, sy & 0xFF, sy >> 8, dx & 0xFF, dx >> 8,
                  dy & 0xFF, dy >> 8, nx & 0xFF, nx >> 8, ny & 0xFF, ny >> 8,
                  clr, arg, cmd):
        vdp.write_port(0x9B, value)


def _make_vdp(r0: int = _G4) -> V9938:
    vdp = V9938()
    _write_reg(vdp, 0, r0)
    _write_reg(vdp, 1, _R1_BASE)
    return vdp


def _tick_to(vdp: V9938, lines: int, units: int) -> None:
    """Tick until the followed command, still one piece, has done `lines`
    lines and `units` units of the next one."""
    follow = vdp._follow
    assert len(follow.p_start) == 1
    cols = follow.p_cols[0]
    done = lines * cols + units
    target = (cols * follow.rows - done) * vdp._cmd_line_total() // (16 * cols)
    vdp.tick(vdp._cmd_remaining - target)
    assert vdp._follow_units_done() == done


def _finish(vdp: V9938) -> None:
    while vdp._status2 & _CE:
        vdp.tick(64)


def _reg10(vdp: V9938, lo: int) -> int:
    return vdp.cmd_regs[lo] | ((vdp.cmd_regs[lo + 1] & 0x03) << 8)


def _g4_row(vdp: V9938, y: int) -> bytes:
    return bytes(vdp.vram[y * 128:y * 128 + 128])


def _row(vdp: V9938, r0: int, y: int) -> bytes:
    """Line y of a 256-byte-line mode, in linear order."""
    return bytes(vdp.vram[phys(r0, y * 256 + c)] for c in range(256))


# --- NY ------------------------------------------------------------------

def _ny_in_256_byte_mode(r0: int, nx: int, lines: int, units: int) -> V9938:
    vdp = _make_vdp(r0)
    _command(vdp, _HMMV, dy=100, nx=nx, ny=100, clr=0xFF)
    _tick_to(vdp, lines, units)
    _write_reg(vdp, 42, 10)
    _finish(vdp)
    return vdp


def test_graphic_7_takes_the_write() -> None:
    vdp = _ny_in_256_byte_mode(_G7, 256, 13, 115)
    for y in range(100, 123):
        assert _row(vdp, _G7, y) == b"\xFF" * 256
    assert not any(_row(vdp, _G7, 123))
    assert _reg10(vdp, 6) == 123
    assert _reg10(vdp, 10) == 0


def test_graphic_6_takes_the_write() -> None:
    vdp = _ny_in_256_byte_mode(_G6, 512, 26, 128)
    for y in range(100, 136):
        assert _row(vdp, _G6, y) == b"\xFF" * 256
    assert not any(_row(vdp, _G6, 136))
    assert _reg10(vdp, 6) == 136
    assert _reg10(vdp, 10) == 0


def _fill_source(vdp: V9938, value: int) -> None:
    for y in range(300, 400):
        vdp.vram[y * 128:y * 128 + 128] = bytes([value]) * 128


def test_lmmm_takes_the_write() -> None:
    vdp = _make_vdp()
    _fill_source(vdp, 0x33)
    _command(vdp, _LMMM, sy=300, dy=100, nx=256, ny=100)
    _tick_to(vdp, 6, 10)
    _write_reg(vdp, 42, 10)
    _finish(vdp)
    for y in range(100, 116):
        assert _g4_row(vdp, y) == b"\x33" * 128
    assert not any(_g4_row(vdp, 116))
    assert (_reg10(vdp, 2), _reg10(vdp, 6), _reg10(vdp, 10)) == (316, 116, 0)


def test_ymmm_takes_the_write() -> None:
    vdp = _make_vdp()
    _fill_source(vdp, 0x33)
    _command(vdp, _YMMM, sy=300, dx=0, dy=100, ny=100)
    _tick_to(vdp, 20, 5)
    _write_reg(vdp, 42, 10)
    _finish(vdp)
    for y in range(100, 130):
        assert _g4_row(vdp, y) == b"\x33" * 128
    assert not any(_g4_row(vdp, 130))
    assert (_reg10(vdp, 2), _reg10(vdp, 6), _reg10(vdp, 10)) == (330, 130, 0)


# --- NX, DX, DY, SY, SX ---------------------------------------------------

def test_an_nx_write_narrows_the_later_lines() -> None:
    vdp = _make_vdp()
    _command(vdp, _HMMV, dy=100, nx=256, ny=100, clr=0xFF)
    _tick_to(vdp, 36, 20)
    _write_reg(vdp, 40, 32)  # NX 288: clips to 256, no change
    _tick_to(vdp, 60, 90)
    _write_reg(vdp, 41, 0)  # NX 32
    assert vdp._cmd_line_units == 16
    expected = ((128 - 90) * vdp._follow_line_time(128) + 127) // 128
    expected = (expected + 39 * vdp._follow_line_time(16) + 15) // 16
    assert abs(vdp._cmd_remaining - expected) <= 1
    _finish(vdp)
    for y in range(100, 161):
        assert _g4_row(vdp, y) == b"\xFF" * 128
    for y in range(161, 200):
        assert _g4_row(vdp, y) == b"\xFF" * 16 + b"\x00" * 112


def test_an_nx_write_that_clips_to_the_same_width_changes_nothing() -> None:
    vdp = _make_vdp()
    _command(vdp, _HMMV, dy=100, nx=256, ny=100, clr=0xFF)
    _tick_to(vdp, 36, 20)
    before = vdp._cmd_remaining
    _write_reg(vdp, 40, 32)
    assert vdp._cmd_remaining == before
    _finish(vdp)
    for y in range(100, 200):
        assert _g4_row(vdp, y) == b"\xFF" * 128


def test_a_dx_write_moves_the_later_lines() -> None:
    vdp = _make_vdp()
    _command(vdp, _HMMV, dx=0, dy=10, nx=64, ny=200, clr=0xFF)
    _tick_to(vdp, 119, 5)
    _write_reg(vdp, 36, 128)
    _finish(vdp)
    expected = bytearray(len(vdp.vram))
    for y in range(10, 130):
        expected[y * 128:y * 128 + 32] = b"\xFF" * 32
    for y in range(130, 210):
        expected[y * 128 + 64:y * 128 + 96] = b"\xFF" * 32
    assert vdp.vram == expected


def _dy_write_vdp() -> V9938:
    vdp = _make_vdp()
    _command(vdp, _HMMV, dx=0, dy=100, nx=256, ny=50, clr=0xFF)
    _tick_to(vdp, 30, 46)
    _write_reg(vdp, 38, 0)
    return vdp


def _dy_write_vram() -> bytearray:
    expected = bytearray(0x20000)
    expected[100 * 128:130 * 128 + 46] = b"\xFF" * (30 * 128 + 46)
    expected[46:20 * 128] = b"\xFF" * (20 * 128 - 46)
    return expected


def test_a_dy_write_moves_the_rest_of_the_fill() -> None:
    vdp = _dy_write_vdp()
    _finish(vdp)
    assert vdp.vram == _dy_write_vram()
    assert _reg10(vdp, 6) == 20
    assert _reg10(vdp, 10) == 0


def test_an_sy_write_moves_the_source_of_the_rest() -> None:
    vdp = _make_vdp()
    for y in range(300, 310):
        vdp.vram[y * 128:y * 128 + 128] = b"\x11" * 128
    for y in range(500, 510):
        vdp.vram[y * 128:y * 128 + 128] = b"\x22" * 128
    _command(vdp, _HMMM, sx=0, sy=300, dx=0, dy=100, nx=256, ny=10)
    _tick_to(vdp, 3, 64)
    _write_reg(vdp, 34, 0xF4)  # SY 303 -> 500
    _finish(vdp)
    for y in range(100, 103):
        assert _g4_row(vdp, y) == b"\x11" * 128
    assert _g4_row(vdp, 103) == b"\x11" * 64 + b"\x22" * 64
    for y in range(104, 110):
        assert _g4_row(vdp, y) == b"\x22" * 128
    assert _reg10(vdp, 2) == 507
    assert _reg10(vdp, 6) == 110


def test_an_sx_write_starts_the_next_line_at_the_new_x() -> None:
    vdp = _make_vdp()
    for y in range(300, 310):
        vdp.vram[y * 128:y * 128 + 128] = b"\x11" * 64 + b"\x22" * 64
    _command(vdp, _LMMM, sx=0, sy=300, dx=0, dy=100, nx=64, ny=10)
    _tick_to(vdp, 4, 10)
    _write_reg(vdp, 32, 128)
    _finish(vdp)
    for y in range(100, 105):
        assert _g4_row(vdp, y)[:32] == b"\x11" * 32
    for y in range(105, 110):
        assert _g4_row(vdp, y)[:32] == b"\x22" * 32


def test_a_save_state_keeps_a_steered_command() -> None:
    vdp = _dy_write_vdp()
    saved = vdp.snapshot_state()
    other = V9938()
    other.vram[:] = vdp.vram  # the machine saves VRAM apart from the VDP state
    other.restore_state(saved)
    _finish(vdp)
    _finish(other)
    assert vdp.vram == _dy_write_vram()
    assert other.vram == _dy_write_vram()


# --- S#8 and S#9 ------------------------------------------------------------

def test_s8_shows_the_lmmm_source_x() -> None:
    vdp = _make_vdp()
    _command(vdp, _LMMM, sx=100, sy=0, dx=0, dy=512, nx=156, ny=200)
    _tick_to(vdp, 13, 59)
    assert _read_status(vdp, 8) == 0x9F
    assert _read_status(vdp, 9) == 0xFE
    _finish(vdp)
    assert _read_status(vdp, 8) == 0x64


def test_an_lmmm_with_dix_1_moves_x_left() -> None:
    vdp = _make_vdp()
    _command(vdp, _LMMM, sx=255, sy=0, dx=255, dy=512, nx=156, ny=200, arg=_DIX)
    _tick_to(vdp, 13, 142)
    assert _read_status(vdp, 8) == 0x71
    _finish(vdp)
    assert _read_status(vdp, 8) == 0xFF


def test_s8_shows_the_next_lmcm_dot_and_stop_keeps_it() -> None:
    vdp = _make_vdp()
    _command(vdp, _LMCM, sx=100, sy=0, nx=156, ny=2)
    assert _read_status(vdp, 8) == 0x65
    for _ in range(5):
        _read_status(vdp, 7)
    assert _read_status(vdp, 8) == 0x6A
    for _ in range(155):
        _read_status(vdp, 7)
    assert _read_status(vdp, 8) == 0x69
    _write_reg(vdp, 46, 0)  # STOP
    assert _read_status(vdp, 8) == 0x69
    assert _read_status(vdp, 9) == 0xFE


def test_an_hmmm_in_graphic_7_shows_its_source_x() -> None:
    vdp = _make_vdp(_G7)
    _command(vdp, _HMMM, sx=100, sy=0, dx=0, dy=300, nx=156, ny=100)
    _tick_to(vdp, 2, 30)
    assert _read_status(vdp, 8) == 0x82
    assert _read_status(vdp, 9) == 0xFE
