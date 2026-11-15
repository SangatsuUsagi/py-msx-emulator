"""Tests for msx/state.py save/load state functionality."""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from host.machine_config import build_machine_from_spec
from host.state_files import load_state, save_state
from msx.boundary import STATUS_OK, STATUS_STATE_REJECTED, RgbFrame
from msx.machine_spec import MachineSpec, RomEntry, Slot0RamEntry
from msx.snapshot_schema import SnapshotMismatchError
from msx.state import CURRENT_FORMAT_VERSION, StateLoadError
from tests.factories import load_state_file, make_machine, make_machine_msx2

_CART_64K = b"\x00" * 0x10000

_ROM = b"\x00" * 0x8000


@pytest.fixture()
def machine():
    return make_machine(rom=_ROM)


def _make_msx1_machine_with_slot0_ram():
    """Sony HB-10 shape: 16 KB flat RAM in slot 0 page 3, coexisting with the
    main ROM (see openspec/specs/memory-slot-bus's "Slot 0 MAY host flat RAM
    at a configured page" Requirement)."""
    spec = MachineSpec(
        name="test_msx1_slot0ram",
        generation="msx1",
        rom_base_dir=Path("."),
        main_rom_entry=RomEntry(file="", size_kb=0, pages=[0, 1]),
        logo_rom_entry=None,
        slot0_ram_entry=Slot0RamEntry(size_kb=16, page=3),
        sub_rom_entry=None,
        has_ram_mapper=False,
        ram_size_kb=32,
        has_v9938=False,
        has_rtc=False,
    )
    return build_machine_from_spec(spec, bios_override=_ROM)


@pytest.fixture()
def saves_dir(tmp_path, monkeypatch):
    """Redirect saves/ to a temporary directory."""
    monkeypatch.chdir(tmp_path)
    return tmp_path / "saves"


# --- save_state ---------------------------------------------------------------

def test_save_state_creates_state_file(machine, saves_dir):
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    path = save_state(machine, rgb, "test")
    assert path.exists()
    assert path.suffix == ".state"
    assert "test_" in path.name


def test_save_state_reads_the_pixels_before_other_core_calls(machine, saves_dir):
    # Core-owned pixels are valid only until the next core call
    # (include/msx_core.h), so the thumbnail is written first.
    calls: list[str] = []

    class _Frame:
        width, height = 256, 192

        @property
        def pixels(self):
            calls.append("pixels")
            return bytes(256 * 192 * 3)

    class _Core:
        def __getattr__(self, name):
            calls.append(name)
            return getattr(machine, name)

    save_state(_Core(), _Frame(), "order")
    assert calls[0] == "pixels"
    assert "save_state" in calls


def test_save_state_creates_png(machine, saves_dir):
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    state_path = save_state(machine, rgb, "test")
    png_path = state_path.with_suffix(".png")
    assert png_path.exists()
    img = Image.open(png_path)
    assert img.size == (256, 192)
    assert img.mode == "RGB"


def test_save_state_creates_latest_symlinks(machine, saves_dir):
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    state_path = save_state(machine, rgb, "test")
    png_path = state_path.with_suffix(".png")

    latest_state = saves_dir / "states" / "latest.state"
    latest_png = saves_dir / "states" / "latest.png"
    assert latest_state.is_symlink()
    assert latest_png.is_symlink()
    assert latest_state.resolve() == state_path.resolve()
    assert latest_png.resolve() == png_path.resolve()


def test_save_state_creates_saves_dir(machine, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    saves = tmp_path / "saves"
    assert not saves.exists()
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(machine, rgb, "test")
    assert saves.is_dir()


def test_save_state_title_sanitised(machine, saves_dir):
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    # Spaces become underscores; non-ASCII (e.g. Japanese) is now preserved;
    # filesystem-unsafe characters are stripped.
    path = save_state(machine, rgb, "テスト タイトル")
    assert " " not in path.name
    assert "テスト_タイトル" in path.name

def test_save_state_title_strips_unsafe_chars(machine, saves_dir):
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    path = save_state(machine, rgb, 'bad/name:file*?"')
    assert "/" not in path.name
    assert ":" not in path.name
    assert "*" not in path.name


# --- load_state ---------------------------------------------------------------

def test_load_state_restores_cpu_registers(machine, saves_dir):
    machine.cpu.registers.A = 0x42
    machine.cpu.registers.PC = 0x1234
    machine.memory.ram[0] = 0xAB
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(machine, rgb, "test")

    machine.cpu.registers.A = 0x00
    machine.cpu.registers.PC = 0x0000
    machine.memory.ram[0] = 0x00

    load_state_file(machine)

    assert machine.cpu.registers.A == 0x42
    assert machine.cpu.registers.PC == 0x1234
    assert machine.memory.ram[0] == 0xAB


def test_load_state_missing_file_raises(machine, saves_dir):
    with pytest.raises(FileNotFoundError):
        load_state(machine)


def test_a_rejected_state_returns_a_status_and_a_message() -> None:
    # machine-core "A rejected state returns a status and a message".
    msx2 = make_machine_msx2(_ROM, bytes(0x4000))
    msx1 = make_machine(rom=_ROM)
    before = msx1.save_state()
    assert msx1.load_state(msx2.save_state()) == STATUS_STATE_REJECTED
    assert msx1.save_state() == before
    assert b"machine type mismatch" in msx1.last_error_text()


def test_an_accepted_state_returns_ok_and_clears_the_message() -> None:
    m = make_machine(rom=_ROM)
    assert m.load_state(b"not a state") == STATUS_STATE_REJECTED
    assert m.last_error_text() != b""
    assert m.load_state(m.save_state()) == STATUS_OK
    assert m.last_error_text() == b""


def test_the_host_load_names_the_file_in_the_error(machine, saves_dir):
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    msx2 = make_machine_msx2(_ROM, bytes(0x4000))
    state_path = save_state(msx2, rgb, "msx2")
    with pytest.raises(ValueError) as exc_info:
        load_state(machine, state_path)
    message = str(exc_info.value)
    assert message.startswith(f"{state_path}: machine type mismatch")


# --- slot 0 flat RAM (Sony HB-10 shape) ----------------------------------------

def test_slot0_ram_round_trips_through_save_load(saves_dir):
    machine = _make_msx1_machine_with_slot0_ram()
    machine.memory.write(0xC000, 0x77)
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(machine, rgb, "test")

    machine.memory.write(0xC000, 0x00)
    load_state_file(machine)

    assert machine.memory.read(0xC000) == 0x77


def test_load_state_rejects_slot0_ram_wiring_mismatch(machine, saves_dir):
    """A save from a machine with slot0_ram configured cannot load onto one
    without it (or vice versa) -- mirrors the FDC/SCC wiring mismatch checks."""
    slot0_machine = _make_msx1_machine_with_slot0_ram()
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(slot0_machine, rgb, "test")

    with pytest.raises(SnapshotMismatchError, match="slot 0 RAM"):
        load_state_file(machine)


def test_load_state_wrong_version_raises(machine, saves_dir):
    import json
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    state_path = save_state(machine, rgb, "test")

    with open(state_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    data["format_version"] = CURRENT_FORMAT_VERSION + 99
    bad_path = saves_dir / "states" / "bad.state"
    with open(bad_path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    latest = saves_dir / "states" / "latest.state"
    if latest.exists() or latest.is_symlink():
        latest.unlink()
    import os
    os.symlink(bad_path.name, latest)

    with pytest.raises(ValueError, match="version"):
        load_state_file(machine)


def test_load_state_rejects_previous_version_mapper_class_save(machine, saves_dir):
    """A version-5 save (mapper_class: str, no mapper_kind) must be rejected
    by the format_version check, not fail with a confusing missing-key error
    from MachineSnapshot construction."""
    import json

    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    state_path = save_state(machine, rgb, "test")

    with open(state_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    data["format_version"] = CURRENT_FORMAT_VERSION - 1
    del data["slots"]
    data["mapper_class"] = "FlatMapper"
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(data, f)

    with pytest.raises(ValueError, match="version"):
        load_state_file(machine, state_path)


def test_legacy_pickle_state_rejected(machine, saves_dir):
    import pickle as _pickle
    saves_dir.mkdir(parents=True, exist_ok=True)
    bad = saves_dir / "legacy.state"
    with open(bad, "wb") as f:
        _pickle.dump({"format_version": 4}, f)
    with pytest.raises(ValueError, match="legacy pickle"):
        load_state_file(machine, bad)


# --- StateLoadError -------------------------------------------------------------

def test_malformed_mapper_state_raises_state_load_error(saves_dir):
    import json

    # ASCII8's state requires "banks" (a schema error if absent), unlike the
    # flat-cartridge default mapper whose state is an empty object.
    machine = make_machine(rom=_ROM, cartridge=b"\x00" * 0x10000, mapper="ASCII8")
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    state_path = save_state(machine, rgb, "test")

    with open(state_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    del data["slots"]["slot1"]["mapper"]["state"]["banks"]
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(data, f)

    with pytest.raises(StateLoadError) as exc_info:
        load_state_file(machine, state_path)
    assert "mapper" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, ValueError)


def test_malformed_psg_synth_raises_state_load_error(machine, saves_dir):
    import json

    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    state_path = save_state(machine, rgb, "test")

    with open(state_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    del data["psg"]["synth"]["tone_cnt"]
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(data, f)

    with pytest.raises(StateLoadError) as exc_info:
        load_state_file(machine, state_path)
    assert "psg" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, ValueError)


def test_well_formed_state_does_not_raise_state_load_error(machine, saves_dir):
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(machine, rgb, "test")
    load_state_file(machine)  # must not raise StateLoadError (or anything else)


# --- mapper_kind ------------------------------------------------------------

def test_snapshot_persists_mapper_kind_value_not_class_name(saves_dir):
    import json

    machine = make_machine(rom=_ROM, cartridge=_CART_64K, mapper="KonamiSCC")
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    state_path = save_state(machine, rgb, "test")

    with open(state_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["slots"]["slot1"]["mapper"]["kind"] == "konami_scc"
    assert data["slots"]["slot1"]["mapper"]["kind"] != "KonamiSCCMapper"


def test_mapper_kind_mismatch_raises_value_error(saves_dir):
    saved_machine = make_machine(rom=_ROM, cartridge=_CART_64K, mapper="Konami")
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(saved_machine, rgb, "test")

    running_machine = make_machine(rom=_ROM, cartridge=_CART_64K, mapper="ASCII8")
    with pytest.raises(ValueError, match="mapper mismatch") as exc_info:
        load_state_file(running_machine)
    assert "ascii8" in str(exc_info.value)
    assert "konami" in str(exc_info.value)


# --- mapper2_kind (slot 2, machine-state "Slot 2 mapper state save and restore") --

def test_snapshot_persists_mapper2_kind(saves_dir):
    import json

    machine = make_machine(rom=_ROM, cartridge2=_CART_64K, mapper2="ASCII16")
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    state_path = save_state(machine, rgb, "test")

    with open(state_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["slots"]["slot2"]["mapper"]["kind"] == "ascii16"


def test_mapper2_kind_mismatch_raises_value_error(saves_dir):
    saved_machine = make_machine(rom=_ROM, cartridge2=_CART_64K, mapper2="Konami")
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(saved_machine, rgb, "test")

    running_machine = make_machine(rom=_ROM, cartridge2=_CART_64K, mapper2="ASCII8")
    with pytest.raises(ValueError, match="slot 2 mapper mismatch") as exc_info:
        load_state_file(running_machine)
    assert "ascii8" in str(exc_info.value)
    assert "konami" in str(exc_info.value)


def test_empty_flat_slot2_roundtrips_without_error(saves_dir):
    """A machine with nothing in slot 2 (an empty FlatMapper) still has a
    real slots.slot2.mapper, and round-trips cleanly."""
    machine = make_machine(rom=_ROM)
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(machine, rgb, "test")
    load_state_file(machine)  # must not raise


def test_load_state_restores_vdp_port_state(machine, saves_dir):
    """A half-written control pair, the VRAM pointer and the read-ahead byte
    survive a save/load round trip."""
    machine.vdp.restore_latch(0x56)
    machine.vdp.addr = 0x1256
    machine.vdp.read_buf = 0xAB
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(machine, rgb, "test")

    machine.vdp.restore_latch(None)
    machine.vdp.addr = 0
    machine.vdp.read_buf = 0
    load_state_file(machine)

    assert machine.vdp.latch == 0x56
    assert machine.vdp.addr == 0x1256
    assert machine.vdp.read_buf == 0xAB


@pytest.mark.parametrize("value", [0x100, -1, "x"])
def test_load_state_rejects_out_of_range_vdp_latch(machine, saves_dir, value):
    import json

    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    state_path = save_state(machine, rgb, "test")
    with open(state_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    data["vdp"]["latch"] = value
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(data, f)

    with pytest.raises(StateLoadError) as exc_info:
        load_state_file(machine, state_path)
    assert exc_info.value.producer == "vdp"
    assert "vdp.latch" in str(exc_info.value)


def test_load_state_restores_empty_vdp_latch(machine, saves_dir):
    machine.vdp.restore_latch(None)
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(machine, rgb, "test")

    machine.vdp.restore_latch(0x55)
    load_state_file(machine)

    assert machine.vdp.latch is None


def test_memptr_survives_a_save_state(machine, saves_dir):
    # Spec "MEMPTR survives a save state": loaded into a new machine.
    machine.cpu.registers.WZ = 0x2805
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(machine, rgb, "test")

    other = make_machine(rom=_ROM)
    assert other.cpu.registers.WZ == 0xFFFF
    load_state_file(other)

    assert other.cpu.registers.WZ == 0x2805


def test_q_survives_a_save_state(machine, saves_dir):
    # Spec "Q flag latch": Q is internal state that survives a save state.
    machine.cpu.q = 0xBB
    machine.cpu.q_next = 0x44
    machine.cpu.ld_a_ir_pending = True
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(machine, rgb, "test")

    other = make_machine(rom=_ROM)
    load_state_file(other)

    assert other.cpu.q == 0xBB
    assert other.cpu.q_next == 0x44
    assert other.cpu.ld_a_ir_pending is True


@pytest.mark.parametrize("halted", [True, False])
def test_idle_hint_follows_halted_on_load(machine, saves_dir, halted):
    # The idle hint is not saved: a load sets it from halted (see the
    # Z80.idle_hint field comment).
    machine.cpu.halted = halted
    machine.cpu.idle_hint = not halted
    rgb = RgbFrame(256, 192, bytes(256 * 192 * 3))
    save_state(machine, rgb, "test")

    other = make_machine(rom=_ROM)
    other.cpu.idle_hint = not halted
    load_state_file(other)

    assert other.cpu.idle_hint is halted
