"""NX and NY writes while a LINE runs (openspec vdp-command-engine "NX and NY
writes steer a running LINE"; real SONY HB-F1XD CMDREG3L, 2026-12-14)."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from msx.snapshot_schema import SchemaError
from msx.vdp.v9938 import _LINE_COST16, V9938, parse_v9938_state

_G4 = 0x06
_R1_BASE = 0x60
_CE = 0x01
_LINE = 0x70


def _write_reg(vdp: V9938, reg: int, value: int) -> None:
    vdp.write_port(0x99, value & 0xFF)
    vdp.write_port(0x99, 0x80 | (reg & 0x3F))


def _make_vdp() -> V9938:
    vdp = V9938()
    _write_reg(vdp, 0, _G4)
    _write_reg(vdp, 1, _R1_BASE)
    return vdp


def _line(vdp: V9938) -> None:
    """LINE colour 15 from (0, 100), NX 255, NY 100, MAJ 0, DIX 0, DIY 0."""
    _write_reg(vdp, 17, 36)  # R#17 at R#36, auto-increment on
    for value in (0, 0, 100, 0, 255, 0, 100, 0, 15, 0x00, _LINE):
        vdp.write_port(0x9B, value)


def _tick_to(vdp: V9938, dots: int) -> None:
    """Tick until the LINE has done `dots` dots (_line_dots_done)."""
    unit16, minor16, base16 = _LINE_COST16[vdp._line_kind]
    minors = vdp._line_walk(vdp._line_follow)[2]
    elapsed = base16
    for i in range(dots):
        elapsed += unit16 + minors[i] * minor16
    target = (vdp._dot_cmd_total(vdp._line_kind) - elapsed) // 16
    vdp.tick(vdp._cmd_remaining - target)
    assert vdp._line_dots_done(minors) == dots


def _finish(vdp: V9938) -> None:
    while vdp._status2 & _CE:
        vdp.tick(64)


def _y_at(vdp: V9938, x: int) -> int:
    """The Y of the colour 15 dot in column x, or -1 when there is none."""
    shift = 4 if x % 2 == 0 else 0
    for y in range(256):
        if (vdp.vram[y * 128 + x // 2] >> shift) & 0x0F == 15:
            return y
    return -1


def _dy(vdp: V9938) -> int:
    return vdp.cmd_regs[6] | ((vdp.cmd_regs[7] & 0x03) << 8)


def _steered(reg: int, value: int, dots: int) -> V9938:
    vdp = _make_vdp()
    _line(vdp)
    _tick_to(vdp, dots)
    _write_reg(vdp, reg, value)
    return vdp


def _ys(vdp: V9938) -> list[int]:
    return [_y_at(vdp, x) for x in (64, 128, 192, 255)]


def test_an_ny_write_at_the_start_flattens_the_line() -> None:
    vdp = _steered(42, 10, 3)
    _finish(vdp)
    assert _ys(vdp) == [104, 106, 109, 111]
    assert _dy(vdp) == 111


def test_a_later_ny_write_bends_the_line() -> None:
    vdp = _steered(42, 10, 56)
    _finish(vdp)
    assert _ys(vdp) == [122, 125, 127, 130]
    assert _dy(vdp) == 130


def test_an_ny_write_past_the_middle_bends_only_the_end() -> None:
    vdp = _steered(42, 10, 136)
    _finish(vdp)
    assert _ys(vdp) == [125, 150, 156, 158]
    assert _dy(vdp) == 158


def test_an_nx_write_ends_the_line_early() -> None:
    vdp = _make_vdp()
    _line(vdp)
    full = vdp._cmd_remaining
    _tick_to(vdp, 2)
    spent = full - vdp._cmd_remaining
    _write_reg(vdp, 40, 100)
    assert _ys(vdp) == [162, -1, -1, -1]
    assert _y_at(vdp, 100) >= 0 and _y_at(vdp, 101) == -1
    assert _dy(vdp) == 198
    unit16, minor16, base16 = _LINE_COST16[vdp._line_kind]
    expected = (101 * unit16 + 98 * minor16 + base16) // 16
    assert abs(spent + vdp._cmd_remaining - expected) <= 1
    _finish(vdp)


def test_a_line_without_a_write_is_unchanged() -> None:
    vdp = _make_vdp()
    _line(vdp)
    unit16, minor16, base16 = _LINE_COST16[vdp._line_kind]
    assert vdp._cmd_remaining == (256 * unit16 + 100 * minor16 + base16) // 16
    _finish(vdp)
    assert _ys(vdp) == [125, 150, 175, 200]


def test_a_save_state_keeps_a_steered_line() -> None:
    expected = _steered(42, 10, 56)
    _finish(expected)
    vdp = _steered(42, 10, 56)
    saved = vdp.snapshot_state()
    other = V9938()
    other.vram[:] = vdp.vram  # the machine saves VRAM apart from the VDP state
    other.restore_state(saved)
    _finish(vdp)
    _finish(other)
    assert vdp.vram == expected.vram
    assert other.vram == expected.vram


def _inactive_with_values(state: dict[str, Any]) -> None:
    state["cmd_engine"]["line"]["active"] = False


def _no_line_running(state: dict[str, Any]) -> None:
    state["cmd_engine"]["code"] = 0x8


def _uneven_writes(state: dict[str, Any]) -> None:
    state["cmd_engine"]["line"]["w_reg"].append(42)


def _falling_writes(state: dict[str, Any]) -> None:
    line = state["cmd_engine"]["line"]
    line["w_dot"] = [5, 3]
    line["w_reg"] = [42, 42]
    line["w_value"] = [10, 10]


def _short_copy(state: dict[str, Any]) -> None:
    line = state["cmd_engine"]["line"]
    line["copy"] = line["copy"][:-1]


def _bad_width(state: dict[str, Any]) -> None:
    state["cmd_engine"]["line"]["sw"] = 300


@pytest.mark.parametrize("change", [
    _inactive_with_values, _no_line_running, _uneven_writes, _falling_writes,
    _short_copy, _bad_width,
], ids=lambda change: change.__name__)
def test_an_inconsistent_line_state_is_not_loaded(
    change: Callable[[dict[str, Any]], None],
) -> None:
    state: dict[str, Any] = dict(_steered(42, 10, 56).snapshot_state())
    parse_v9938_state(state)
    change(state)
    with pytest.raises(SchemaError, match="cmd_engine"):
        parse_v9938_state(state)
