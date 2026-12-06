from msx.cassette import CassettePort
from msx.clock import CoreClock
from msx.input import InputLines
from msx.machine_spec import PpiControlRead
from msx.mapper import FlatMapper
from msx.memory import Memory
from msx.ppi import PPI


def make_ppi(slot_register: int = 0, input_state: InputLines | None = None,
             control_read: PpiControlRead = PpiControlRead.CONTROL) -> PPI:
    mem = Memory(rom=bytes(32768), ram=bytearray(32768), mapper1=FlatMapper(None),
                 slot_register=slot_register)
    return PPI(memory=mem, _input=input_state, control_read=control_read)


def test_slot_register_write_and_read() -> None:
    ppi = make_ppi()
    ppi.write_port(0xA8, 0x09)
    assert ppi.read_port(0xA8) == 0x09


def test_slot_register_initial_value() -> None:
    ppi = make_ppi(slot_register=0)
    assert ppi.read_port(0xA8) == 0x00


def test_slot_register_propagates_to_memory() -> None:
    mem = Memory(rom=bytes(32768), ram=bytearray(32768), mapper1=FlatMapper(None))
    ppi = PPI(memory=mem)
    ppi.write_port(0xA8, 0xD4)
    assert mem.slot_register == 0xD4


def test_keyboard_read_returns_ff() -> None:
    ppi = make_ppi()
    assert ppi.read_port(0xA9) == 0xFF


def test_port_aa_read_returns_last_written_port_c() -> None:
    ppi = make_ppi()
    assert ppi.read_port(0xAA) == 0x00  # default Port C
    ppi.write_port(0xAA, 0x47)          # CAPS LED (bit6) set, row 7
    assert ppi.read_port(0xAA) == 0x47


def test_port_aa_upper_nibble_reflected() -> None:
    ppi = make_ppi()
    ppi.write_port(0xAA, 0x40)  # CAPS LED (bit 6) set, row 0
    assert ppi.read_port(0xAA) & 0x40


def test_port_aa_write_stores_row() -> None:
    state = InputLines()
    state.matrix[3] = 0xFE
    ppi = make_ppi(input_state=state)
    ppi.write_port(0xAA, 0x03)
    assert ppi.read_port(0xA9) == 0xFE


def test_port_aa_row_out_of_range_returns_ff() -> None:
    state = InputLines()
    ppi = make_ppi(input_state=state)
    ppi.write_port(0xAA, 0x0F)  # row 15, out of range
    assert ppi.read_port(0xA9) == 0xFF


def test_keyboard_read_matrix_row2() -> None:
    state = InputLines()
    state.matrix[2] = 0xFE
    ppi = make_ppi(input_state=state)
    ppi.write_port(0xAA, 0x02)
    assert ppi.read_port(0xA9) == 0xFE


def test_keyboard_read_returns_ff_no_input() -> None:
    ppi = make_ppi()  # no InputLines
    assert ppi.read_port(0xA9) == 0xFF


def test_port_ab_read_returns_reset_default_before_any_write() -> None:
    # 0x9B: Intel 8255 post-reset control word (mode 0, ports A/B/C all
    # input), matching openMSX's I8255::reset before MSX firmware's
    # start-up OUT &HAB,&H82.
    ppi = make_ppi()
    assert ppi.read_port(0xAB) == 0x9B


def test_port_ab_read_returns_last_mode_set_word() -> None:
    ppi = make_ppi()
    ppi.write_port(0xAB, 0x82)   # bit7=1 mode-set word
    assert ppi.read_port(0xAB) == 0x82


def test_port_ab_read_without_control_readback_returns_ff() -> None:
    # S1985 MSX-ENGINE PPI: a real HB-F1XD reads 0xFF at 0xAB
    # (2026-10-05); the mode-set word is still stored.
    ppi = make_ppi(control_read=PpiControlRead.OPEN_BUS)
    assert ppi.read_port(0xAB) == 0xFF
    ppi.write_port(0xAB, 0x82)
    assert ppi.read_port(0xAB) == 0xFF
    assert ppi.control == 0x82



# --- S3527 bus latch (real HB-10, 2026-10-08) ---

def make_latch_ppi() -> PPI:
    return make_ppi(control_read=PpiControlRead.BUS_LATCH)


def test_bus_latch_reads_ff_before_any_access() -> None:
    assert make_latch_ppi().read_port(0xAB) == 0xFF


def test_bus_latch_returns_inverse_of_port_c_write() -> None:
    # Real HB-10: 0xAB reads NOT v after OUT &HAA,v, twice in a row.
    for v, expected in ((0x1A, 0xE5), (0x15, 0xEA), (0x00, 0xFF), (0xFF, 0x00),
                        (0x0F, 0xF0), (0xF0, 0x0F), (0x05, 0xFA), (0xAA, 0x55)):
        ppi = make_latch_ppi()
        ppi.write_port(0xAA, v)
        assert ppi.read_port(0xAB) == expected, hex(v)
        assert ppi.read_port(0xAB) == expected, hex(v)


def test_bus_latch_follows_each_ppi_access() -> None:
    # Real HB-10: OUT &HAA,&H15, one access, then the 0xAB read.
    ppi = make_latch_ppi()
    cases = (
        (lambda: ppi.read_port(0xAA), 0x15),
        (lambda: ppi.read_port(0xA9), 0xFF),
        (lambda: ppi.read_port(0xA8), 0x00),
        (lambda: ppi.write_port(0xA8, 0x00), 0xFF),
        (lambda: ppi.write_port(0xAB, 0x0E), 0xF1),
    )
    for access, expected in cases:
        ppi.write_port(0xAA, 0x15)
        access()
        assert ppi.read_port(0xAB) == expected


def test_bus_latch_takes_inverse_of_keyboard_port_write() -> None:
    # Not measured on the HB-10: a 0xA9 write is treated like the other writes.
    ppi = make_latch_ppi()
    ppi.write_port(0xA9, 0x3C)
    assert ppi.read_port(0xAB) == 0xC3


def test_reset_leaves_bus_latch_alone() -> None:
    ppi = make_latch_ppi()
    ppi.write_port(0xAA, 0x15)
    ppi.reset()
    assert ppi.read_port(0xAB) == 0xEA


def test_bus_latch_keeps_control_word_and_port_c() -> None:
    ppi = make_latch_ppi()
    ppi.write_port(0xAB, 0x82)
    assert ppi.control == 0x82
    assert ppi.read_port(0xAB) == 0x7D
    ppi.write_port(0xAB, 0x0F)   # bit set: Port C bit 7
    assert ppi.read_port(0xAA) == 0x80


def test_port_ab_bit_set_reset_does_not_change_control_readback() -> None:
    ppi = make_ppi()
    ppi.write_port(0xAB, 0x82)   # mode-set word
    ppi.write_port(0xAB, 0x0D)   # bit set/reset command, bit7=0
    assert ppi.read_port(0xAB) == 0x82


def test_port_ab_bit_set_sets_single_port_c_bit() -> None:
    ppi = make_ppi()
    ppi.write_port(0xAB, 0x0D)  # bit7=0, index 6 (bits 3-1), value 1 → set bit 6
    assert ppi.read_port(0xAA) & (1 << 6)


def test_port_ab_bit_reset_clears_single_port_c_bit() -> None:
    ppi = make_ppi()
    ppi.write_port(0xAA, 0x40)  # bit 6 set
    ppi.write_port(0xAB, 0x0C)  # index 6, value 0 → clear bit 6
    assert not (ppi.read_port(0xAA) & (1 << 6))


def test_port_ab_bit_set_reset_keeps_slot_register() -> None:
    ppi = make_ppi()
    ppi.write_port(0xA8, 0xF0)
    ppi.write_port(0xAB, 0x0D)   # bit set/reset command, bit7=0
    assert ppi.read_port(0xA8) == 0xF0


def test_port_ab_mode_word_clears_port_c() -> None:
    # Real HB-10, extras/HB-10/PPIMODE.BAS part A: &HAA 5A -> 00.
    ppi = make_ppi()
    ppi.write_port(0xAA, 0x5A)
    ppi.write_port(0xAB, 0x82)
    assert ppi.read_port(0xAA) == 0x00
    assert ppi.control == 0x82


def test_port_ab_mode_word_clears_slot_register() -> None:
    rom = bytearray(32768)
    rom[0x0000] = 0x12
    rom[0x4000] = 0x34
    mem = Memory(rom=bytes(rom), ram=bytearray(32768), mapper1=FlatMapper(None),
                 slot_register=0xFF)
    ppi = PPI(memory=mem)
    assert mem.read(0x0000) != 0x12   # page 0 on slot 3 before the word
    ppi.write_port(0xAB, 0x82)
    assert ppi.read_port(0xA8) == 0x00
    assert mem.slot_register == 0x00   # every page selects primary slot 0
    assert mem.read(0x0000) == 0x12
    assert mem.read(0x4000) == 0x34


def test_port_ab_mode_word_with_port_c_upper_input_also_clears_port_c() -> None:
    # Real HB-10, extras/HB-10/PPIMODE.BAS part B step 2.
    ppi = make_ppi()
    ppi.write_port(0xAA, 0x4A)
    ppi.write_port(0xAB, 0x8A)
    assert ppi.read_port(0xAA) == 0x00


def test_port_ab_mode_word_selects_keyboard_row_0() -> None:
    state = InputLines()
    state.matrix[0] = 0xFE
    state.matrix[3] = 0xF7
    ppi = make_ppi(input_state=state)
    ppi.write_port(0xAA, 0x03)
    assert ppi.read_port(0xA9) == 0xF7
    ppi.write_port(0xAB, 0x82)
    assert ppi.read_port(0xA9) == 0xFE


# --- allium/ppi.allium: rows 9-10 are real matrix rows (numeric keypad), not
# out-of-range like rows 11-15 ------------------------------------------------

def test_port_aa_row9_reads_matrix_row9() -> None:
    state = InputLines()
    state.matrix[9] = 0xAA
    ppi = make_ppi(input_state=state)
    ppi.write_port(0xAA, 0x09)  # row 9
    assert ppi.read_port(0xA9) == 0xAA


def test_port_aa_row10_reads_matrix_row10() -> None:
    state = InputLines()
    state.matrix[10] = 0x55
    ppi = make_ppi(input_state=state)
    ppi.write_port(0xAA, 0x0A)  # row 10
    assert ppi.read_port(0xA9) == 0x55


def test_port_aa_row11_out_of_range_returns_ff() -> None:
    # Boundary complement to test_port_aa_row_out_of_range_returns_ff (row 15):
    # row 11 is the first row past the real 0-10 matrix.
    state = InputLines()
    ppi = make_ppi(input_state=state)
    ppi.write_port(0xAA, 0x0B)  # row 11
    assert ppi.read_port(0xA9) == 0xFF


# --- allium/ppi.allium: PPI.cassette_motor_on / cassette_out_level /
# key_click_level derived values -- only Port C bit 6 (CAPS LED) had coverage
# before; bits 4, 5 and 7 are the other three control lines Port C carries ----

def test_port_c_bit4_cassette_motor_reflected() -> None:
    ppi = make_ppi()
    ppi.write_port(0xAA, 0x10)  # bit 4 set (0 = motor relay closed/on)
    assert ppi.read_port(0xAA) & 0x10


def test_port_c_bit5_cassette_out_reflected() -> None:
    ppi = make_ppi()
    ppi.write_port(0xAA, 0x20)  # bit 5 set (software-toggled MIC output level)
    assert ppi.read_port(0xAA) & 0x20


def test_port_c_bit7_key_click_reflected() -> None:
    ppi = make_ppi()
    ppi.write_port(0xAA, 0x80)  # bit 7 set (software-toggled 1-bit audio output)
    assert ppi.read_port(0xAA) & 0x80


# --- allium/ppi.allium: invariant PortCIsEightBit -- write_port masks every
# value to 8 bits before storing, regardless of port ---------------------------

def test_write_port_c_masks_value_above_8_bits() -> None:
    ppi = make_ppi()
    ppi.write_port(0xAA, 0x143)  # 0x143 & 0xFF == 0x43
    assert ppi.read_port(0xAA) == 0x43


def test_write_control_port_masks_before_decoding() -> None:
    ppi = make_ppi()
    ppi.write_port(0xAB, 0x10D)  # 0x10D & 0xFF == 0x0D -> bit-set, index 6, value 1
    assert ppi.read_port(0xAA) & (1 << 6)


# --- allium/ppi.allium: rule Reset (io-ppi "PPI reset restores power-on
# state") ----------------------------------------------------------------

def test_reset_restores_control_word_to_post_reset_default() -> None:
    ppi = make_ppi()
    ppi.write_port(0xAB, 0x82)  # a mode-set word other than 0x9B

    ppi.reset()

    assert ppi.control == 0x9B


def test_reset_clears_port_c() -> None:
    input_state = InputLines()
    input_state.matrix[0] = 0xFE  # row 0: distinct from every other row's 0xFF
    ppi = make_ppi(input_state=input_state)
    ppi.write_port(0xAA, 0x43)  # CAPS LED bit + row 3 selected

    ppi.reset()

    assert ppi.read_port(0xAA) == 0x00
    assert ppi.read_port(0xA9) == 0xFE  # row selection back to 0


def test_reset_stops_the_tape_motor() -> None:
    # io-ppi "Reset stops the tape motor": a real HB-F1XD cuts the motor
    # relay when the reset button is pressed (2026-12-06).
    ppi = make_ppi()
    ppi.cassette = CassettePort(CoreClock())
    ppi.write_port(0xAB, 0x82)  # Port C output, latch cleared
    ppi.write_port(0xAA, 0x00)  # bit 4 = 0: the motor on
    assert ppi.cassette.motor

    ppi.reset()

    assert not ppi.cassette.motor
