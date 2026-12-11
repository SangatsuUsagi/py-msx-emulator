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


def _copy_past_128_kb(state: dict[str, Any]) -> None:
    # Without the check, the next mode switch grows VRAM past 128 KB.
    follow = state["cmd_engine"]["follow"]
    follow["base"] = 0x1FF00
    follow["copy"] = bytearray(0x20000)


def _short_copy(state: dict[str, Any]) -> None:
    follow = state["cmd_engine"]["follow"]
    follow["copy"] = follow["copy"][:-1]


def _uneven_segment_lists(state: dict[str, Any]) -> None:
    state["cmd_engine"]["follow"]["seg_low"].append(0)


def _falling_starts(state: dict[str, Any]) -> None:
    follow = state["cmd_engine"]["follow"]
    follow["seg_start"] = [0, 40, 20]
    follow["seg_rule"] = [0, 1, 0]
    follow["seg_low"] = [0, 0x1E, 0]


def _inactive_with_values(state: dict[str, Any]) -> None:
    follow = state["cmd_engine"]["follow"]
    follow["active"] = False


@pytest.mark.parametrize("change", [
    _copy_past_128_kb,
    _short_copy,
    _set("base", 0),
    _set("seg_start", []),
    _uneven_segment_lists,
    _falling_starts,
    _set("seg_start", [5, 40]),
    _set("seg_start", [0, 99999]),
    _set("seg_low", [7, 0x1E]),
    _set("cmd", 0x8),
    _set("ppb", 3),
    _engine("cost_set", 0),
    _engine("line_units", 128),
    _set("xs", 0),
    _set("cols", 0),
    _set("dy", 1000),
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
