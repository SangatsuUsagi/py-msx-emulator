import pytest

from msx.cassette import CassettePort
from msx.clock import CoreClock
from msx.input import InputLines
from msx.mouse import MouseDevice
from msx.psg import AY8910_READ_MASK, PSG, PSG_CLOCK, JoystickPort, MouseSlot
from tests.factories import restore_psg_synth


def _psg(lines: InputLines) -> PSG:
    """A PSG with joystick lines, on a machine with a cassette port and no
    tape: register 14 bits 6 and 7 read 1 (audio-psg)."""
    psg = PSG(_input=lines)
    psg.attach_cassette(CassettePort(CoreClock()))
    return psg


def _press(lines: InputLines, port: int, bit: int) -> None:
    """Hold a joystick line on the core's InputLines (active-low)."""
    if port == 0:
        lines.joy1 &= ~(1 << bit) & 0x3F
    else:
        lines.joy2 &= ~(1 << bit) & 0x3F


def test_registers_init_zero() -> None:
    psg = PSG()
    assert psg.regs == [0] * 16


def test_address_latch() -> None:
    psg = PSG()
    psg.write_port(0xA0, 0x07)
    assert psg.latch == 7


def test_register_write() -> None:
    psg = PSG()
    psg.write_port(0xA0, 0x07)
    psg.write_port(0xA1, 0x38)
    assert psg.regs[7] == 0x38


def test_register_read() -> None:
    psg = PSG()
    psg.write_port(0xA0, 0x07)
    psg.write_port(0xA1, 0x38)
    assert psg.read_port(0xA2) == 0x38


def test_latch_masked_to_4_bits() -> None:
    psg = PSG()
    psg.write_port(0xA0, 0x1F)  # 0x1F & 0x0F = 0x0F = 15
    assert psg.latch == 15


def test_unmapped_read_returns_ff() -> None:
    psg = PSG()
    assert psg.read_port(0xA0) == 0xFF


def test_reg14_all_released_returns_ff() -> None:
    # All bits = 1 (released) when no buttons pressed, JOY_SELECT=0 (default)
    psg = _psg(InputLines())
    psg.write_port(0xA0, 14)
    assert psg.read_port(0xA2) == 0xFF


def test_reg14_joy1_up_pressed_clears_bit0() -> None:
    state = InputLines()
    _press(state, 0, 0)  # Joy1 Up
    psg = _psg(state)
    psg.write_port(0xA0, 14)
    result = psg.read_port(0xA2)
    assert result & 0x01 == 0   # bit 0 cleared
    assert result & 0xFE == 0xFE  # other bits unaffected → 0xFE


def test_reg14_joy1_trigger_a_clears_bit4() -> None:
    state = InputLines()
    _press(state, 0, 4)  # Joy1 Trigger A
    psg = _psg(state)
    psg.write_port(0xA0, 14)
    assert psg.read_port(0xA2) & (1 << 4) == 0


def test_reg14_joy1_trigger_b_clears_bit5() -> None:
    state = InputLines()
    _press(state, 0, 5)  # Joy1 Trigger B
    psg = _psg(state)
    psg.write_port(0xA0, 14)
    assert psg.read_port(0xA2) & (1 << 5) == 0


def test_reg14_joy2_trigger_a_selected_clears_bit4() -> None:
    # Corrected behaviour (Phase 2): PORT A returns the *selected* port's 6
    # signals; Joy2 Trigger A appears on bit 4 when JOY_SELECT=1, and bits 6-7
    # are always 1 (not joystick lines). (Previously Joy2 triggers were on 6-7.)
    state = InputLines()
    _press(state, 1, 4)  # Joy2 Trigger A
    psg = _psg(state)
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x40)  # JOY_SELECT=1
    psg.write_port(0xA0, 14)
    result = psg.read_port(0xA2)
    assert result & (1 << 4) == 0    # Joy2 Trigger A on bit 4
    assert result & 0xC0 == 0xC0     # bits 6-7 pulled high


def test_reg14_joy2_trigger_b_selected_clears_bit5() -> None:
    # Corrected behaviour (Phase 2): Joy2 Trigger B is on bit 5 when JOY_SELECT=1.
    state = InputLines()
    _press(state, 1, 5)  # Joy2 Trigger B
    psg = _psg(state)
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x40)  # JOY_SELECT=1
    psg.write_port(0xA0, 14)
    result = psg.read_port(0xA2)
    assert result & (1 << 5) == 0    # Joy2 Trigger B on bit 5
    assert result & 0xC0 == 0xC0     # bits 6-7 pulled high


def test_reg14_joy_select_0_selects_joy1_triggers() -> None:
    # With JOY_SELECT=0 the selected port is Joy1; a Joy2 trigger must not show.
    state = InputLines()
    _press(state, 1, 4)  # Joy2 Trigger A (should be hidden)
    psg = _psg(state)
    psg.write_port(0xA0, 14)          # JOY_SELECT defaults to 0 → Joy1
    result = psg.read_port(0xA2)
    assert result & (1 << 4) != 0     # Joy2 not visible on the Joy1 view
    assert result & 0xC0 == 0xC0      # bits 6-7 pulled high


def test_reg14_joy_select_0_reads_joy1_directions() -> None:
    # reg15 default=0 → bit6=0 → Joy1 directions on bits 0-3
    state = InputLines()
    _press(state, 0, 0)  # Joy1 Up
    _press(state, 1, 0)  # Joy2 Up (should NOT appear at bit 0)
    psg = _psg(state)
    psg.write_port(0xA0, 14)
    result = psg.read_port(0xA2)
    assert result & 0x01 == 0   # Joy1 Up visible


def test_reg14_joy_select_1_reads_joy2_directions() -> None:
    state = InputLines()
    _press(state, 1, 0)  # Joy2 Up
    psg = _psg(state)
    # Set JOY_SELECT=1 via reg15 bit6
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x40)  # bit 6 = 1
    psg.write_port(0xA0, 14)
    result = psg.read_port(0xA2)
    assert result & 0x01 == 0   # Joy2 Up visible on bit 0


def test_reg14_joy_select_1_hides_joy1_directions() -> None:
    state = InputLines()
    _press(state, 0, 0)  # Joy1 Up pressed
    psg = _psg(state)
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x40)  # JOY_SELECT=1
    psg.write_port(0xA0, 14)
    result = psg.read_port(0xA2)
    assert result & 0x01 != 0   # Joy1 Up NOT visible (Joy2 Up not pressed)


def test_reg14_returns_register_value_when_no_input() -> None:
    psg = PSG()
    psg.write_port(0xA0, 14)
    psg.write_port(0xA1, 0x00)
    assert psg.read_port(0xA2) == 0x00


def test_reg14_not_overridden_for_other_regs() -> None:
    state = InputLines()
    _press(state, 0, 0)
    psg = _psg(state)
    psg.write_port(0xA0, 7)
    psg.write_port(0xA1, 0x38)
    assert psg.read_port(0xA2) == 0x38


def test_sequential_register_writes() -> None:
    psg = PSG()
    for i in range(16):
        psg.write_port(0xA0, i)
        psg.write_port(0xA1, i * 2)
    for i in range(16):
        psg.write_port(0xA0, i)
        assert psg.read_port(0xA2) == i * 2


class _FakeMouse:
    """Test double recording write_pin8 calls; read() returns a fixed value."""

    def __init__(self) -> None:
        self.pin8_calls: list[int] = []
        self.read_value: int = 0

    def write_pin8(self, value: int, cycle: int) -> None:
        self.pin8_calls.append(value)

    def read(self) -> int:
        return self.read_value


def test_reg15_write_forwards_pin8_bit_for_mouse_port() -> None:
    psg = _psg(InputLines())
    mouse = _FakeMouse()
    psg._mouse = MouseSlot(mouse, JoystickPort.JOY2)  # bit 5
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x20)  # bit 5 = 1
    assert mouse.pin8_calls[-1] == 1
    psg.write_port(0xA1, 0x00)  # bit 5 = 0
    assert mouse.pin8_calls[-1] == 0


def test_reg15_other_port_pin8_bit_is_not_forwarded() -> None:
    # input-mouse "Pin 8 write for the other port is not forwarded".
    psg = _psg(InputLines())
    mouse = _FakeMouse()
    psg._mouse = MouseSlot(mouse, JoystickPort.JOY2)  # bit 5
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x00)  # the first write always reaches the mouse
    assert mouse.pin8_calls == [0]
    psg.write_port(0xA1, 0x10)  # bit 4 (Joy1 pin 8) only
    assert mouse.pin8_calls == [0]


def test_reg15_pin6_change_on_the_mouse_port_is_forwarded() -> None:
    # input-mouse "A pin 6 change on the mouse's port is forwarded".
    psg = _psg(InputLines())
    mouse = _FakeMouse()
    psg._mouse = MouseSlot(mouse, JoystickPort.JOY2)
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x20)
    psg.write_port(0xA1, 0x24)  # bit 2: Joy2 pin 6
    assert mouse.pin8_calls == [1, 1]


def test_reg15_repeated_value_is_not_forwarded() -> None:
    # input-mouse "A repeated register 15 value is not forwarded".
    psg = _psg(InputLines())
    mouse = _FakeMouse()
    psg._mouse = MouseSlot(mouse, JoystickPort.JOY1)
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x13)
    psg.write_port(0xA1, 0x13)
    assert mouse.pin8_calls == [1]


def test_a_state_load_takes_the_mouse_pins_from_register_15() -> None:
    psg = _psg(InputLines())
    mouse = _FakeMouse()
    psg._mouse = MouseSlot(mouse, JoystickPort.JOY2)
    psg.regs[15] = 0x20
    psg.sync_mouse_pins()
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x20)  # the loaded pins: no change
    assert mouse.pin8_calls == []


def test_reg14_delegates_to_mouse_when_its_port_is_selected() -> None:
    psg = _psg(InputLines())
    mouse = _FakeMouse()
    mouse.read_value = 0x05
    psg._mouse = MouseSlot(mouse, JoystickPort.JOY2)
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x40)  # JOY_SELECT=1 (Joy2 selected)
    psg.write_port(0xA0, 14)
    assert psg.read_port(0xA2) == (0x05 & 0x3F) | 0xC0


def test_reg14_reads_input_state_when_other_port_selected() -> None:
    state = InputLines()
    _press(state, 0, 0)  # Joy1 Up pressed
    psg = _psg(state)
    mouse = _FakeMouse()
    mouse.read_value = 0xFF  # would show up if wrongly delegated
    psg._mouse = MouseSlot(mouse, JoystickPort.JOY2)  # mouse attached to Joy2
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x00)  # JOY_SELECT=0 (Joy1 selected)
    psg.write_port(0xA0, 14)
    assert psg.read_port(0xA2) & 0x01 == 0  # Joy1 Up bit from InputLines, not mouse


# ---------------------------------------------------------------------------
# End-to-end with a real MouseDevice (allium/js_mouse.allium: MousePin8Written
# and ReadPortAWithMouseSelected are this file's hook into a real device --
# the tests above only exercise the forwarding with a _FakeMouse stub)
# ---------------------------------------------------------------------------

def test_real_mouse_device_reports_motion_through_psg_ports() -> None:
    mouse = MouseDevice()
    mouse.add_motion(5, -1)
    psg = _psg(InputLines())
    psg._mouse = MouseSlot(mouse, JoystickPort.JOY2)

    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x60)  # JOY_SELECT=1 (Joy2), pin8(Joy2, bit5)=1: YLOW2->XHIGH1
    psg.write_port(0xA0, 14)
    high = (5 >> 4) & 0x0F
    assert psg.read_port(0xA2) & 0x0F == high

    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x40)  # pin8=0: XHIGH1->XLOW1
    psg.write_port(0xA0, 14)
    assert psg.read_port(0xA2) & 0x0F == 5 & 0x0F


def test_real_mouse_device_button_state_via_psg_port() -> None:
    mouse = MouseDevice()
    mouse.set_button(4, True)  # left button (Trigger A, 0x10) pressed
    psg = _psg(InputLines())
    psg._mouse = MouseSlot(mouse, JoystickPort.JOY1)

    psg.write_port(0xA0, 14)
    assert psg.read_port(0xA2) & 0x10 == 0  # bit 4 (Trigger A/left) low
    assert psg.read_port(0xA2) & 0x20 != 0  # bit 5 (Trigger B/right) still released


# ---------------------------------------------------------------------------
# Reset (allium/psg.allium rule Reset)
# ---------------------------------------------------------------------------

def test_reset_restores_register_defaults() -> None:
    psg = PSG()
    for i in range(16):
        psg.write_port(0xA0, i)
        psg.write_port(0xA1, 0xAB)
    psg.reset()
    assert psg.regs == [0] * 16
    assert psg.latch == 0


def test_reset_clears_pending_events() -> None:
    psg = PSG()
    psg._clock.cycle = 5
    psg.write_port(0xA0, 8)
    psg.write_port(0xA1, 0x0F)
    assert psg._events
    psg.reset()
    assert psg._events == []


# ---------------------------------------------------------------------------
# Unaddressed ports (allium/psg.allium rule ReadUnaddressedPort)
# ---------------------------------------------------------------------------

def test_unmapped_data_write_port_read_returns_ff() -> None:
    """Port 0xA1 (data write) is write-only; a read returns open bus, same as
    0xA0 (test_unmapped_read_returns_ff already covers the address-latch port)."""
    psg = PSG()
    assert psg.read_port(0xA1) == 0xFF


# ---------------------------------------------------------------------------
# Hardware constants (allium/psg.allium config block)
# ---------------------------------------------------------------------------

def test_psg_clock_constant() -> None:
    assert PSG_CLOCK == 223722


def test_max_events_constant() -> None:
    from msx.psg import _MAX_EVENTS
    assert _MAX_EVENTS == 4096


# ---------------------------------------------------------------------------
# Register-value masking (allium/psg.allium invariant RegistersAreEightBit)
# ---------------------------------------------------------------------------

def test_register_write_masks_out_of_range_value_to_eight_bits() -> None:
    psg = PSG()
    psg.write_port(0xA0, 8)
    psg.write_port(0xA1, 0x1FF)  # out-of-range int; write_port masks with & 0xFF
    assert psg.regs[8] == 0xFF


# ---------------------------------------------------------------------------
# Synth-state save/restore (openspec typed-save-state-schemas Phase 2)
# ---------------------------------------------------------------------------

def _program_tone_noise_envelope(psg: PSG) -> None:
    psg.write_port(0xA0, 0)
    psg.write_port(0xA1, 0x50)  # channel A tone period low
    psg.write_port(0xA0, 1)
    psg.write_port(0xA1, 0x01)  # channel A tone period high
    psg.write_port(0xA0, 6)
    psg.write_port(0xA1, 0x0F)  # noise period
    psg.write_port(0xA0, 7)
    psg.write_port(0xA1, 0x38)  # mixer: tone+noise enabled on channel A
    psg.write_port(0xA0, 8)
    psg.write_port(0xA1, 0x1F)  # channel A: envelope-controlled volume
    psg.write_port(0xA0, 11)
    psg.write_port(0xA1, 0x20)  # envelope period low
    psg.write_port(0xA0, 13)
    psg.write_port(0xA1, 0x0E)  # envelope shape (continuing ramp)


def test_snapshot_synth_and_apply_synth_state_round_trip() -> None:
    psg = PSG()
    _program_tone_noise_envelope(psg)
    psg.generate_samples(500)  # advance tone/noise/envelope counters

    snapshot = psg.snapshot_synth()

    psg.generate_samples(500)  # mutate further so restore is meaningfully exercised
    assert psg.snapshot_synth() != snapshot

    restore_psg_synth(psg, snapshot)
    assert psg.snapshot_synth() == snapshot


def test_a_state_load_discards_the_pending_events() -> None:
    # audio-psg "A state load discards the pending events": writes in a
    # frame, then a state load before generate_samples. The frame continues
    # from the loaded generator state, not the one before the load.
    source = PSG()
    _program_tone_noise_envelope(source)
    source.generate_samples(500)
    loaded_state = source.snapshot_synth()

    psg = PSG()
    _program_tone_noise_envelope(psg)  # recorded as this frame's events
    restore_psg_synth(psg, loaded_state)
    out = psg.generate_samples(500, frame_start=0, frame_end=1000)

    reference = PSG()
    reference.regs[:] = psg.regs
    restore_psg_synth(reference, loaded_state)
    assert out == reference.generate_samples(500)
    assert psg.snapshot_synth() == reference.snapshot_synth()


def test_a_synth_state_with_a_missing_key_does_not_partially_mutate() -> None:
    """The state is parsed whole before any field is assigned,
    so a missing key fails before earlier fields are touched."""
    psg = PSG()
    _program_tone_noise_envelope(psg)
    psg.generate_samples(500)
    snapshot = dict(psg.snapshot_synth())
    pre = dict(psg.snapshot_synth())

    del snapshot["clk_frac"]
    with pytest.raises(ValueError, match="clk_frac"):
        restore_psg_synth(psg, snapshot)

    assert dict(psg.snapshot_synth()) == pre


def test_snapshot_synth_on_silent_psg_round_trips() -> None:
    # Default (all-zero) synth state must round-trip too, not just an
    # actively-generating one.
    psg = PSG()
    snapshot = psg.snapshot_synth()
    restore_psg_synth(psg, snapshot)
    assert psg.snapshot_synth() == snapshot


# -- audio-psg "Register read-back mask" ---------------------------------------


def _write_ff_and_read_back(psg: PSG) -> list[int]:
    """Write 0xFF to registers 0-13 except 7 and read each back."""
    values = []
    for reg in range(14):
        if reg == 7:
            continue
        psg.write_port(0xA0, reg)
        psg.write_port(0xA1, 0xFF)
        values.append(psg.read_port(0xA2))
    return values


def test_the_ym2149_form_reads_back_every_bit() -> None:
    assert _write_ff_and_read_back(PSG()) == [0xFF] * 13


def test_the_ay8910_form_reads_back_the_unused_bits_as_0() -> None:
    psg = PSG(read_mask=AY8910_READ_MASK)
    assert _write_ff_and_read_back(psg) == [
        0xFF, 0x0F, 0xFF, 0x0F, 0xFF, 0x0F, 0x1F, 0x1F, 0x1F, 0x1F, 0xFF, 0xFF, 0x0F,
    ]


def test_the_ay8910_mask_does_not_change_the_stored_register() -> None:
    psg = PSG(read_mask=AY8910_READ_MASK)
    psg.write_port(0xA0, 1)
    psg.write_port(0xA1, 0xFF)
    assert psg.regs[1] == 0xFF
    assert psg.read_port(0xA2) == 0x0F


def test_an_ay8910_machine_reads_back_the_mask_on_the_io_bus() -> None:
    from host.machine_config import load_machine_config
    from msx.machine_loader import build_machine
    from tests.test_machine_config import _overrides, _spec

    spec = _spec("hb_f1xd")
    io = build_machine(load_machine_config(spec, **_overrides(spec)).config).io
    io.write_port(0xA0, 6)
    io.write_port(0xA1, 0xFF)
    assert io.read_port(0xA2) == 0x1F


# -- audio-psg "Register 14 pins 6 and 7 follow the outputs with the gated form"


def _pin67_digits(psg: PSG, base: int) -> str:
    """Write register 15 = base | 0-F and read register 14 after each; return
    bits 5-4 of the reads as one digit each (PIN67.BAS)."""
    digits = ""
    for low in range(16):
        psg.write_port(0xA0, 15)
        psg.write_port(0xA1, base | low)
        psg.write_port(0xA0, 14)
        digits += str((psg.read_port(0xA2) >> 4) & 0x03)
    return digits


def test_port_1_pins_6_and_7_follow_r15_bits_0_and_1_with_the_gated_form() -> None:
    psg = _psg(InputLines())
    psg.pin67_gated = True
    assert _pin67_digits(psg, 0x80) == "0123" * 4


def test_port_2_pins_6_and_7_follow_r15_bits_2_and_3_with_the_gated_form() -> None:
    psg = _psg(InputLines())
    psg.pin67_gated = True
    assert _pin67_digits(psg, 0xC0) == "0000111122223333"


def test_a_pressed_trigger_reads_0_whatever_the_output() -> None:
    state = InputLines()
    _press(state, 0, 4)  # Joy1 Trigger A
    psg = _psg(state)
    psg.pin67_gated = True
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x8F)
    psg.write_port(0xA0, 14)
    assert psg.read_port(0xA2) & 0x10 == 0


def test_the_gate_applies_to_a_selected_mouse() -> None:
    psg = _psg(InputLines())
    psg.pin67_gated = True
    psg._mouse = MouseSlot(MouseDevice(), JoystickPort.JOY2)  # no button pressed
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0xC0)
    psg.write_port(0xA0, 14)
    assert psg.read_port(0xA2) & 0x30 == 0


def test_the_plain_form_ignores_the_outputs() -> None:
    psg = _psg(InputLines())
    assert _pin67_digits(psg, 0x80)[0] == "3"
    assert _pin67_digits(psg, 0xC0)[0] == "3"


def test_an_hb_f1xd_machine_gates_the_pins_on_the_io_bus() -> None:
    from host.machine_config import load_machine_config
    from msx.machine_loader import build_machine
    from tests.test_machine_config import _overrides, _spec

    spec = _spec("hb_f1xd")
    io = build_machine(load_machine_config(spec, **_overrides(spec)).config).io
    io.write_port(0xA0, 15)
    io.write_port(0xA1, 0x8E)
    io.write_port(0xA0, 14)
    value = io.read_port(0xA2)
    assert value & 0x10 == 0
    assert value & 0x20 == 0x20


# -- audio-psg "Register 14 bit 6 is the keyboard layout line"


def test_the_jis_layout_reads_bit_6_as_1() -> None:
    psg = _psg(InputLines())
    psg.write_port(0xA0, 14)
    assert psg.read_port(0xA2) & 0x40 == 0x40


def test_the_50on_layout_reads_bit_6_as_0() -> None:
    state = InputLines()
    _press(state, 0, 0)  # Joy1 Up
    psg = _psg(state)
    psg.layout_bit = 0
    psg.write_port(0xA0, 14)
    value = psg.read_port(0xA2)
    assert value & 0x40 == 0
    assert value & 0x01 == 0


def test_a_selected_mouse_reads_the_layout_bit() -> None:
    psg = _psg(InputLines())
    psg.layout_bit = 0
    psg._mouse = MouseSlot(MouseDevice(), JoystickPort.JOY1)
    psg.write_port(0xA0, 15)
    psg.write_port(0xA1, 0x00)
    psg.write_port(0xA0, 14)
    assert psg.read_port(0xA2) & 0x40 == 0


def test_an_hb_10_machine_reads_the_50on_layout_on_the_io_bus() -> None:
    from host.machine_config import load_machine_config
    from msx.machine_loader import build_machine
    from tests.test_machine_config import _overrides, _spec

    spec = _spec("hb_10")
    io = build_machine(load_machine_config(spec, **_overrides(spec)).config).io
    io.write_port(0xA0, 15)
    io.write_port(0xA1, 0x8F)
    io.write_port(0xA0, 14)
    value = io.read_port(0xA2)
    assert value & 0x3F == 0x3F
    assert value & 0x40 == 0

