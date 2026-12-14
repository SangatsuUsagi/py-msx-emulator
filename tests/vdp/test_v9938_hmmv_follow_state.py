"""A followed command's save state is checked as a whole (openspec
vdp-command-engine, "Block fills and copies follow a mode switch": "An
inconsistent follow state is not loaded")."""
from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

from msx.snapshot_schema import SchemaError
from msx.vdp.v9938 import V9938, parse_v9938_state

_G1 = 0x00
_G4 = 0x06
_R1_BASE = 0x60


def _write_reg(vdp: V9938, reg: int, value: int) -> None:
    vdp.write_port(0x99, value & 0xFF)
    vdp.write_port(0x99, 0x80 | (reg & 0x3F))


def _followed_state() -> dict[str, Any]:
    """The state of an HMMV (DY 300, NX 256, NY 40) switched to GRAPHIC 1
    after some bytes: active follow, two segments, character costs."""
    vdp = V9938()
    _write_reg(vdp, 0, _G4)
    _write_reg(vdp, 1, _R1_BASE)
    _write_reg(vdp, 17, 36)
    for value in (0, 0, 300 & 0xFF, 300 >> 8, 0, 1, 40, 0, 0x55, 0x00, 0xC0):
        vdp.write_port(0x9B, value)
    vdp.tick(5000)
    _write_reg(vdp, 0, _G1)
    state = copy.deepcopy(dict(vdp.snapshot_state()))
    follow = state["cmd_engine"]["follow"]
    assert follow["active"] and len(follow["seg_start"]) == 2
    return state


def test_a_state_the_engine_wrote_loads() -> None:
    parse_v9938_state(_followed_state())


def _set(path: str, value: object) -> Callable[[dict[str, Any]], None]:
    def change(state: dict[str, Any]) -> None:
        target = state["cmd_engine"]["follow"]
        target[path] = value
    return change


def _engine(path: str, value: object) -> Callable[[dict[str, Any]], None]:
    def change(state: dict[str, Any]) -> None:
        state["cmd_engine"][path] = value
    return change


def _short_copy(state: dict[str, Any]) -> None:
    follow = state["cmd_engine"]["follow"]
    follow["copy"] = follow["copy"][:-1]


def _falling_pages(state: dict[str, Any]) -> None:
    follow = state["cmd_engine"]["follow"]
    follow["pages"] = list(reversed(follow["pages"]))


def _uneven_segment_lists(state: dict[str, Any]) -> None:
    state["cmd_engine"]["follow"]["seg_low"].append(0)


def _falling_starts(state: dict[str, Any]) -> None:
    follow = state["cmd_engine"]["follow"]
    follow["seg_start"] = [0, 40, 20]
    follow["seg_rule"] = [0, 1, 0]
    follow["seg_low"] = [0, 0x1E, 0]


def _uneven_piece_lists(state: dict[str, Any]) -> None:
    state["cmd_engine"]["follow"]["p_dy"].append(0)


def _second_piece(**changes: int) -> Callable[[dict[str, Any]], None]:
    """A second piece from line 5 (unit 640), with `changes` applied."""
    def change(state: dict[str, Any]) -> None:
        follow = state["cmd_engine"]["follow"]
        piece = {"p_start": 640, "p_skip": 0, "p_line": 5, "p_col": 0, "p_cols": 128,
                 "p_sx": 0, "p_dy": 305, "p_sy": 0, "p_ny": 35}
        piece.update(changes)
        for key, value in piece.items():
            follow[key].append(value)
    change.__name__ = "second_piece_" + "_".join(changes)
    return change


def _inactive_with_values(state: dict[str, Any]) -> None:
    follow = state["cmd_engine"]["follow"]
    follow["active"] = False


def test_a_valid_second_piece_loads() -> None:
    state = _followed_state()
    _second_piece()(state)
    parse_v9938_state(state)


@pytest.mark.parametrize("change", [
    _short_copy,
    _falling_pages,
    _set("seg_start", []),
    _uneven_segment_lists,
    _falling_starts,
    _set("seg_start", [5, 40]),
    _set("seg_start", [0, 99999]),
    _set("seg_low", [7, 0x1E]),
    _set("cmd", 0x7),
    _set("ppb", 3),
    _set("bpl", 200),
    _set("planar", True),
    _set("rows", 0),
    _engine("cost_set", 0),
    _engine("line_units", 128),
    _set("xs", 0),
    _set("p_cols", [0]),
    _set("p_start", [3]),
    _set("p_skip", [130]),
    _set("p_start", []),
    _uneven_piece_lists,
    _second_piece(p_start=641),
    _second_piece(p_line=0),
    _second_piece(p_skip=3),
    _second_piece(p_cols=64, p_skip=3, p_start=643),
    _inactive_with_values,
    _engine("active", False),
    _engine("code", 0x8),
], ids=lambda change: change.__name__)
def test_an_inconsistent_follow_state_is_not_loaded(
    change: Callable[[dict[str, Any]], None],
) -> None:
    state = _followed_state()
    change(state)
    with pytest.raises(SchemaError, match="cmd_engine"):
        parse_v9938_state(state)


def _not_mode_with_a_line_pair_segment(state: dict[str, Any]) -> None:
    state["cmd_engine"]["follow"]["mode"] = False


def test_a_line_pair_segment_needs_a_command_that_follows_mode_switches() -> None:
    state = _followed_state()
    _not_mode_with_a_line_pair_segment(state)
    with pytest.raises(SchemaError, match="cmd_engine"):
        parse_v9938_state(state)


def test_a_line_total_that_is_not_positive_is_not_loaded() -> None:
    # An HMMM timed outside GRAPHIC 4-7 has L = -110: no units, no time.
    vdp = V9938()
    state = copy.deepcopy(dict(vdp.snapshot_state()))
    state["cmd_engine"].update({"active": True, "code": 0xD, "cost_set": 1, "line_units": 0})
    state["cmd_remaining"] = 100
    with pytest.raises(SchemaError, match="line_units"):
        parse_v9938_state(state)
    state["cmd_engine"]["line_units"] = 1
    parse_v9938_state(state)
