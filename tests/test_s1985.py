"""S1985 MSX-ENGINE switched I/O device, ID 0xFE (openspec io-s1985).

Real SONY HB-F1XD: S1985IO (2026-12-07, 2026-12-08), S1985IO2 and
S1985IO3 (2026-12-08).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from host.machine_config import LoadedMachineConfig, load_machine_config, sram_paths
from host.media import persist_dirty_media
from msx.boundary import S1985_RAM_SIZE, MediaId
from msx.machine import Machine
from msx.machine_loader import build_machine
from msx.machine_spec import MachineSpec, RomEntry
from msx.s1985 import S1985SwitchedIo
from msx.state import _restore_snapshot, _snapshot_from_machine
from tests.factories import make_machine_msx2

_ROM = bytes([0xF3, 0x18, 0xFE]) + bytes(0x8000 - 3)   # DI; JR $
_EXTROM = bytes(0x4000)
_ID = 0xFE
_WRITTEN = [0xA5, 0xB4, 0x87, 0x96, 0xE1, 0xF0, 0xC3, 0xD2,
            0x2D, 0x3C, 0x0F, 0x1E, 0x69, 0x78, 0x4B, 0x5A]


def _spec(machine_id: str = "s1985_test") -> MachineSpec:
    return MachineSpec(
        name=machine_id,
        machine_id=machine_id,
        generation="msx2",
        rom_base_dir=Path("."),
        main_rom_entry=RomEntry(file="", size_kb=0, pages=[0, 1]),
        logo_rom_entry=None,
        sub_rom_entry=RomEntry(file="", size_kb=0, pages=[]),
        has_ram_mapper=True,
        ram_size_kb=32,
        has_v9938=True,
        has_rtc=True,
        has_s1985_switched_io=True,
    )


def _config(machine_id: str = "s1985_test") -> LoadedMachineConfig:
    return load_machine_config(_spec(machine_id), bios_override=_ROM, extrom_override=_EXTROM)


def _machine() -> Machine:
    return build_machine(_config().config)


def _out(machine: Machine, port: int, value: int) -> None:
    machine.io.write_port(port, value)


def _in(machine: Machine, port: int) -> int:
    return machine.io.read_port(port)


def _fill_ram(machine: Machine, values: list[int]) -> None:
    _out(machine, 0x40, _ID)
    for address, value in enumerate(values):
        _out(machine, 0x41, address)
        _out(machine, 0x42, value)


def _read_ram(machine: Machine) -> list[int]:
    result = []
    for address in range(16):
        _out(machine, 0x41, address)
        result.append(_in(machine, 0x42))
    return result


def _reads(machine: Machine, port: int, count: int) -> list[int]:
    return [_in(machine, port) for _ in range(count)]


# --- S1985 switched I/O select -------------------------------------------------


def test_the_selected_device_answers_on_port_0x40() -> None:
    machine = _machine()
    _out(machine, 0x40, _ID)
    assert _in(machine, 0x40) == 0x01


def test_another_id_deselects_every_port() -> None:
    machine = _machine()
    _out(machine, 0x40, _ID)
    _out(machine, 0x41, 2)
    _out(machine, 0x40, 0x00)
    assert [_in(machine, port) for port in range(0x40, 0x50)] == [0xFF] * 16


def test_a_write_while_deselected_is_ignored() -> None:
    machine = _machine()
    _fill_ram(machine, _WRITTEN)
    _out(machine, 0x41, 2)
    _out(machine, 0x40, 0x00)
    _out(machine, 0x41, 0x09)
    _out(machine, 0x40, _ID)
    assert _in(machine, 0x42) == _WRITTEN[2]


def test_ports_0x48_to_0x4f_are_not_mirrors() -> None:
    machine = _machine()
    _fill_ram(machine, _WRITTEN)
    _out(machine, 0x41, 2)
    assert [_in(machine, port) for port in range(0x48, 0x50)] == [0xFF] * 8
    _out(machine, 0x49, 0x07)
    assert _in(machine, 0x42) == _WRITTEN[2]


def test_a_machine_without_the_device_reads_0xff() -> None:
    machine = make_machine_msx2(_ROM, _EXTROM)
    _out(machine, 0x40, _ID)
    assert [_in(machine, port) for port in range(0x40, 0x48)] == [0xFF] * 8


# --- S1985 backup RAM access ---------------------------------------------------


def test_each_address_keeps_its_own_byte() -> None:
    machine = _machine()
    _fill_ram(machine, [((a * 17) ^ 0xA5) & 0xFF for a in range(16)])
    assert _read_ram(machine) == _WRITTEN


def test_the_address_does_not_count_up() -> None:
    machine = _machine()
    _fill_ram(machine, _WRITTEN)
    _out(machine, 0x41, 0)
    assert _reads(machine, 0x42, 4) == [0xA5] * 4


def test_the_address_has_4_bits() -> None:
    machine = _machine()
    _fill_ram(machine, _WRITTEN)
    _out(machine, 0x41, 0x13)
    assert _in(machine, 0x42) == 0x96


# --- S1985 unused ports read 0x8B ----------------------------------------------


def test_unused_reads_after_writes() -> None:
    machine = _machine()
    _out(machine, 0x40, _ID)
    _out(machine, 0x41, 0x13)
    _out(machine, 0x46, 0x11)
    _out(machine, 0x46, 0x22)
    assert [_in(machine, port) for port in (0x41, 0x43, 0x44, 0x45, 0x46)] == [0x8B] * 5


# --- S1985 colour and pattern registers ----------------------------------------


def test_the_pattern_selects_the_colour_bit_by_bit() -> None:
    machine = _machine()
    _out(machine, 0x40, _ID)
    _out(machine, 0x46, 0x11)
    _out(machine, 0x46, 0x22)
    _out(machine, 0x47, 0xA0)
    assert _reads(machine, 0x47, 8) == [0x11, 0x22, 0x11, 0x22, 0x22, 0x22, 0x22, 0x22]


def test_eight_reads_restore_the_pattern() -> None:
    machine = _machine()
    _out(machine, 0x40, _ID)
    _out(machine, 0x46, 0x11)
    _out(machine, 0x46, 0x22)
    _out(machine, 0x47, 0x5A)
    expected = [0x22, 0x11, 0x22, 0x11, 0x11, 0x22, 0x11, 0x22]
    assert _reads(machine, 0x47, 8) == expected
    assert _reads(machine, 0x47, 8) == expected


# --- S1985 power-on and reset --------------------------------------------------


def test_state_after_power_on() -> None:
    machine = _machine()
    assert _in(machine, 0x40) == 0xFF
    _out(machine, 0x40, _ID)
    assert _in(machine, 0x42) == machine.read_media(MediaId.S1985_RAM)[0]
    assert _reads(machine, 0x47, 8) == [0x00] * 8


def test_colours_after_power_on() -> None:
    machine = _machine()
    _out(machine, 0x40, _ID)
    _out(machine, 0x47, 0xFF)
    assert _in(machine, 0x47) == 0xFF
    _out(machine, 0x47, 0x00)
    assert _in(machine, 0x47) == 0x00


def test_a_reset_keeps_the_pattern_and_the_ram() -> None:
    machine = _machine()
    _fill_ram(machine, [0x30 + a for a in range(16)])
    _out(machine, 0x41, 5)
    _out(machine, 0x46, 0x11)
    _out(machine, 0x46, 0x22)
    _out(machine, 0x47, 0x5A)
    machine.reset()
    assert _in(machine, 0x40) == 0xFF
    _out(machine, 0x40, _ID)
    assert _in(machine, 0x42) == 0x30
    assert _reads(machine, 0x47, 8) == [0x00, 0xFF, 0x00, 0xFF, 0xFF, 0x00, 0xFF, 0x00]


# --- S1985 backup RAM is a battery-backed medium -------------------------------


def test_a_guest_write_marks_the_medium_dirty() -> None:
    machine = _machine()
    assert MediaId.S1985_RAM not in machine.dirty_media()
    _out(machine, 0x40, _ID)
    _out(machine, 0x41, 3)
    _out(machine, 0x42, (_in(machine, 0x42) ^ 0xFF) & 0xFF)
    assert MediaId.S1985_RAM in machine.dirty_media()


def test_the_ram_survives_a_host_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    config = _config()
    machine = build_machine(config.config)
    _fill_ram(machine, _WRITTEN)
    persist_dirty_media(machine, sram_paths(config))
    assert machine.dirty_media() == []

    reloaded = _machine()
    _out(reloaded, 0x40, _ID)
    assert _read_ram(reloaded) == _WRITTEN


def test_the_file_is_per_machine() -> None:
    assert sram_paths(_config("hb_f1xd"))[MediaId.S1985_RAM] == Path(
        "saves/sram/s1985_hb_f1xd.sram")
    assert sram_paths(_config("fs_a1f"))[MediaId.S1985_RAM] == Path(
        "saves/sram/s1985_fs_a1f.sram")


def test_a_save_state_keeps_the_registers() -> None:
    saved = _machine()
    _fill_ram(saved, _WRITTEN)
    _out(saved, 0x41, 5)
    _out(saved, 0x46, 0x11)
    _out(saved, 0x46, 0x22)
    _out(saved, 0x47, 0xA0)
    snap = _snapshot_from_machine(saved)

    loaded = _machine()
    _restore_snapshot(loaded, snap)
    assert _in(loaded, 0x42) == _WRITTEN[5]
    assert _reads(loaded, 0x47, 8) == [0x11, 0x22, 0x11, 0x22, 0x22, 0x22, 0x22, 0x22]


# --- machine-core: media id and boundary size ----------------------------------


def test_the_s1985_backup_ram_has_a_media_id() -> None:
    machine = _machine()
    assert len(machine.read_media(MediaId.S1985_RAM)) == S1985_RAM_SIZE


def test_the_device_takes_its_media_size_from_the_boundary() -> None:
    device = S1985SwitchedIo()
    assert len(device.ram.data()) == S1985_RAM_SIZE == 16


@pytest.mark.parametrize("machine_id", ["hb_f1xd", "hb_f1xd_256k", "fs_a1f"])
def test_the_s1985_machines_declare_the_device(machine_id: str) -> None:
    from host.machine_config import load_device_registry, load_machine_spec
    root = Path(__file__).resolve().parent.parent
    registry = load_device_registry(root / "config")
    spec = load_machine_spec(machine_id, root / "config", registry, root)
    assert spec.has_s1985_switched_io is True


def test_a_machine_without_an_s1985_does_not_declare_it() -> None:
    from host.machine_config import load_device_registry, load_machine_spec
    root = Path(__file__).resolve().parent.parent
    registry = load_device_registry(root / "config")
    spec = load_machine_spec("cbios_msx2", root / "config", registry, root)
    assert spec.has_s1985_switched_io is False
