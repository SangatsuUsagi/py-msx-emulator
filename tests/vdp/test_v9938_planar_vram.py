"""GRAPHIC 6 and GRAPHIC 7 planar VRAM (vdp-v9938, vdp-command-engine,
vdp-bitmap-renderer, vdp-sprites). With R#0 M5 and M3 set, the byte at
CPU-linear address A is stored at physical (A >> 1) | ((A & 1) << 16): even
bytes in the first 64 KB, odd bytes in the second (real SONY HB-F1XD R0CMD,
2026-12-08; openMSX DisplayMode::isPlanar)."""

from msx.vdp.v9938 import V9938
from msx.vdp.v9938_renderer import render_frame as _render_frame

_G4 = 0x06
_G6 = 0x0A
_G7 = 0x0E
_W = 256


def _write_reg(vdp: V9938, reg: int, value: int) -> None:
    vdp.write_port(0x99, value & 0xFF)
    vdp.write_port(0x99, 0x80 | reg)


def _vdp(r0: int) -> V9938:
    vdp = V9938()
    _write_reg(vdp, 0, r0)
    _write_reg(vdp, 1, 0x40)        # BL on, 8x8 sprites
    _write_reg(vdp, 2, 0x1F)        # page 0, all line bits
    _write_reg(vdp, 8, 0x0A)        # sprites off (SPD) unless a test turns them on
    _write_reg(vdp, 9, 0x80)        # 212 lines: buffer row y = display line y
    return vdp


def _set_write(vdp: V9938, addr: int) -> None:
    _write_reg(vdp, 14, (addr >> 14) & 0x07)
    vdp.write_port(0x99, addr & 0xFF)
    vdp.write_port(0x99, 0x40 | ((addr >> 8) & 0x3F))


def _set_read(vdp: V9938, addr: int) -> None:
    _write_reg(vdp, 14, (addr >> 14) & 0x07)
    vdp.write_port(0x99, addr & 0xFF)
    vdp.write_port(0x99, (addr >> 8) & 0x3F)


def _poke(vdp: V9938, addr: int, data: bytes) -> None:
    _set_write(vdp, addr)
    for b in data:
        vdp.write_port(0x98, b)


def _peek(vdp: V9938, addr: int, n: int) -> list[int]:
    _set_read(vdp, addr)
    out = []
    for _ in range(n):
        out.append(vdp.read_port(0x98))
    return out


def _dispatch(vdp: V9938, cmd: int, sx: int = 0, sy: int = 0, dx: int = 0,
              dy: int = 0, nx: int = 0, ny: int = 0, clr: int = 0) -> None:
    _write_reg(vdp, 17, 32)          # auto-increment from R#32
    for v in (sx & 0xFF, sx >> 8, sy & 0xFF, sy >> 8, dx & 0xFF, dx >> 8,
              dy & 0xFF, dy >> 8, nx & 0xFF, nx >> 8, ny & 0xFF, ny >> 8,
              clr, 0, cmd):
        vdp.write_port(0x9B, v)


def render_frame(vdp: V9938) -> bytearray:
    """Render with the current registers as the frame-start state (the setup
    writes went through the ports and are not mid-frame changes)."""
    vdp._reg_write_log.clear()
    vdp._frame_start_regs = vdp.regs[:]
    return _render_frame(vdp)


def _nonzero(vdp: V9938) -> dict[int, int]:
    out = {}
    for i, b in enumerate(vdp.vram):
        if b:
            out[i] = b
    return out


# --- vdp-v9938: CPU access ------------------------------------------------

def test_graphic7_write_lands_in_the_bank_of_its_parity() -> None:
    vdp = _vdp(_G7)
    _poke(vdp, 0x0210, bytes([0xAB, 0xCD]))
    assert vdp.vram[0x00108] == 0xAB
    assert vdp.vram[0x10108] == 0xCD


def test_graphic7_write_reads_back_in_graphic7() -> None:
    vdp = _vdp(_G7)
    _poke(vdp, 0x7FFF, bytes([0x11, 0x22, 0x33]))
    assert _peek(vdp, 0x7FFF, 3) == [0x11, 0x22, 0x33]


def test_graphic7_write_seen_in_graphic4() -> None:
    vdp = _vdp(_G7)
    _poke(vdp, 0x0211, bytes([0x5A]))
    _write_reg(vdp, 0, _G4)
    assert _peek(vdp, 0x10108, 1) == [0x5A]


def test_address_carries_into_r14_in_linear_space() -> None:
    vdp = _vdp(_G7)
    _poke(vdp, 0x3FFF, bytes([0x01, 0x02]))
    assert vdp.vram[0x11FFF] == 0x01
    assert vdp.vram[0x02000] == 0x02
    assert vdp.regs[14] == 1


def test_r0_0c_is_not_planar() -> None:
    vdp = _vdp(0x0C)
    _poke(vdp, 0x0211, bytes([0x5A]))
    assert vdp.vram[0x00211] == 0x5A


# --- vdp-command-engine: VRAM dot addressing -------------------------------

def test_graphic7_hmmv_fills_both_banks() -> None:
    vdp = _vdp(_G7)
    _dispatch(vdp, 0xC0, dx=16, dy=2, nx=4, ny=2, clr=0xAB)
    expected = (0x00108, 0x00109, 0x00188, 0x00189,
                0x10108, 0x10109, 0x10188, 0x10189)
    assert _nonzero(vdp) == dict.fromkeys(expected, 0xAB)


def test_graphic7_pset_lands_in_the_odd_bank() -> None:
    vdp = _vdp(_G7)
    _dispatch(vdp, 0x50, dx=33, dy=7, clr=0x7E)
    assert _nonzero(vdp) == {0x10390: 0x7E}


def test_graphic6_command_reads_back_what_the_cpu_wrote() -> None:
    vdp = _vdp(_G6)
    _poke(vdp, 0x0523, bytes([0x9C]))
    _dispatch(vdp, 0x40, sx=71, sy=5)          # POINT
    _write_reg(vdp, 15, 7)
    assert vdp.read_port(0x99) == 0x0C


def test_graphic4_commands_stay_linear() -> None:
    vdp = _vdp(_G4)
    _dispatch(vdp, 0x50, dx=33, dy=7, clr=0x0E)
    assert _nonzero(vdp) == {0x00390: 0x0E}


# --- vdp-bitmap-renderer: display read -------------------------------------

def test_odd_dots_come_from_the_second_bank_in_graphic7() -> None:
    vdp = _vdp(_G7)
    vdp.vram[0x00000] = 0x1C
    vdp.vram[0x10000] = 0xE0
    buf = render_frame(vdp)
    assert buf[0] == 0x1C
    assert buf[1] == 0xE0
    assert set(buf[2:_W]) == {0}


def test_picture_written_through_the_ports_is_unchanged() -> None:
    vdp = _vdp(_G7)
    picture = bytes((i * 7 + (i >> 8) * 13) & 0xFF for i in range(_W * 212))
    _poke(vdp, 0, picture)
    buf = render_frame(vdp)
    assert bytes(buf[:_W * 212]) == picture


def test_graphic6_pairs_the_two_banks_per_byte() -> None:
    vdp = _vdp(_G6)
    vdp.vram[0x00000] = 0x12
    vdp.vram[0x10000] = 0x34
    buf = render_frame(vdp)
    assert list(buf[0:4]) == [1, 2, 3, 4]
    assert set(buf[4:512]) == {0}


def test_graphic4_reads_the_physical_address() -> None:
    vdp = _vdp(_G4)
    vdp.vram[0x00000] = 0x12
    buf = render_frame(vdp)
    assert list(buf[0:2]) == [1, 2]


# --- vdp-sprites: sprite tables ---------------------------------------------

_SAT = 0xFA00          # R#5 0xF7, R#11 1
_COL = _SAT - 0x200    # sprite mode 2 colour table
_PAT = 0xF000          # R#6 0x1E


def _sprite_tables(vdp: V9938) -> None:
    _write_reg(vdp, 8, 0x08)        # sprites on (SPD clear)
    _write_reg(vdp, 5, 0xF7)
    _write_reg(vdp, 11, 0x01)
    _write_reg(vdp, 6, 0x1E)


def _poke_sprite(vdp: V9938) -> None:
    """Sprite 0 at Y 9 (line 10), X 40, pattern 0 = one dot, colour 15."""
    _poke(vdp, _PAT, bytes([0x80]))
    _poke(vdp, _COL, bytes([0x0F]))
    _poke(vdp, _SAT, bytes([9, 40, 0, 0, 0xD8]))


def _drawn(buf: bytearray) -> set[int]:
    out = set()
    for i, b in enumerate(buf):
        if b:
            out.add(i)
    return out


def test_sprite_tables_written_through_the_ports_draw_the_same_sprite() -> None:
    g7 = _vdp(_G7)
    _sprite_tables(g7)
    _poke_sprite(g7)
    g4 = _vdp(_G4)
    _sprite_tables(g4)
    _poke_sprite(g4)
    g7_dots = _drawn(render_frame(g7))
    assert g7_dots == {10 * _W + 40}
    assert g7_dots == _drawn(render_frame(g4))


def test_sprite_y_byte_is_read_from_its_bank() -> None:
    vdp = _vdp(_G7)
    _sprite_tables(vdp)
    vdp.vram[0x07D00] = 9          # linear 0xFA00: Y
    vdp.vram[0x17D00] = 40         # linear 0xFA01: X
    vdp.vram[0x07D02] = 0xD8       # linear 0xFA04: sprite 1 Y, end of list
    vdp.vram[0x07800] = 0x80       # linear 0xF000: pattern 0, row 0
    vdp.vram[0x07C00] = 0x0F       # linear 0xF800: colour of line 0
    assert _drawn(render_frame(vdp)) == {10 * _W + 40}
