"""--fdc-instant-ready (app-cli "--fdc-instant-ready turns off the FDC
motor timing")."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from msx.boundary import FrameOutput
from msx.machine import Machine
from tests.test_cli_trace_flags import _FRAME_DONE, _run_main

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "run_benchmarks.py"


def _motor_timing(argv: list[str]) -> str:
    """The machine.fdc_motor_timing of the document main() builds."""
    import host.machine_config as machine_config

    real = machine_config.load_machine_config
    documents: list[bytes] = []

    def record(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        loaded = real(*args, **kwargs)  # type: ignore[arg-type]
        documents.append(loaded.config.document)
        return loaded

    def step_frame(self: Machine, *_args: object, **_kwargs: object) -> FrameOutput:
        return _FRAME_DONE

    with patch.object(machine_config, "load_machine_config", record), \
         patch.object(Machine, "step_frame", step_frame):
        code, _out, err = _run_main(["--count-frame", "1", *argv], machine="hb_f1xd")
    assert code == 0, err
    assert len(documents) == 1
    return str(json.loads(documents[0])["machine"]["fdc_motor_timing"])


def test_the_flag_sets_instant_motor_timing() -> None:
    assert _motor_timing(["--fdc-instant-ready"]) == "instant"


def test_without_the_flag_the_timing_is_timed() -> None:
    assert _motor_timing([]) == "timed"


def _run_benchmarks():  # type: ignore[no-untyped-def]
    if not _SCRIPT.exists():
        pytest.skip("scripts/run_benchmarks.py is not in this tree "
                    "(the public mirror strips scripts/)")
    spec = importlib.util.spec_from_file_location("_run_benchmarks", _SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    # The script's @dataclass looks up its module in sys.modules.
    with patch.dict(sys.modules, {"_run_benchmarks": mod}):
        spec.loader.exec_module(mod)
    return mod


def _fdd_case(mod):  # type: ignore[no-untyped-def]
    fdd_cases = [game for game in mod.GAMES if "--fdd1" in game.cli_args]
    assert len(fdd_cases) == 1
    return fdd_cases[0]


def test_the_benchmark_fdd_case_uses_the_flag() -> None:
    mod = _run_benchmarks()
    main_source = (_SCRIPT.parent.parent / "__main__.py").read_text(encoding="utf-8")
    args = mod.emulator_cli_args(_fdd_case(mod), main_source)
    assert "--fdc-instant-ready" in args


def test_an_older_checkout_gets_no_flag_it_does_not_know() -> None:
    mod = _run_benchmarks()
    game = _fdd_case(mod)
    args = mod.emulator_cli_args(game, 'parser.add_argument("--fdd1")\n')
    assert "--fdc-instant-ready" not in args
    assert args == [arg for arg in game.cli_args if arg != "--fdc-instant-ready"]
