# py-msx-emulator

A functionally accurate MSX1/MSX2 emulator, written in pure Python 3.10+ and driven by machine-readable component specifications. MSX is an 8-bit home computer standard from 1983, and MSX2 (1985) is its successor.

![Python](https://img.shields.io/badge/python-3.10%2B-blue) ![License](https://img.shields.io/badge/license-MIT-green) ![Tests](https://img.shields.io/badge/tests-6000%20passing-brightgreen)

[日本語版 README はこちら](README_ja.md)

---

The emulator needs the MSX BIOS ROMs, the built-in ROMs that start the machine and handle its I/O. The repository does not include them. The generic machines (`cbios_*`) model no specific real machine, and they work with the free replacement BIOS [C-BIOS](https://cbios.sourceforge.net/). [QUICK_START.md](QUICK_START.md) explains the setup.

This README is for users who run the emulator and for contributors. It assumes basic Linux and Python knowledge, but no knowledge of MSX hardware. To try the emulator, start with [Installation](#installation) and [Usage](#usage). [Emulated hardware](#emulated-hardware) is a reference: it gives the scope and the known limitations of each component. To contribute, read [Spec-driven architecture](#spec-driven-architecture), [Running tests](#running-tests) and [Contributing](#contributing).

Every hardware component is pure Python. A machine-readable specification defines each component before its implementation, and these specs drive the test suite. The specs are not published yet, but a later section describes their layout. The component wiring is explicit: `build_machine()` connects the components by hand, with no reflection or dependency injection. The only platform-specific dependency is pysdl2, for the display and audio frontend. [`docs/technical-implementation.md`](docs/technical-implementation.md) describes the internals.

The core (`msx/`) reads no file and no host clock. Code outside it uses the machine only through the core API (`msx/core_api.py`). `include/msx_core.h` is the C form of that API, at ABI (application binary interface) version 1.12, so that a core in another language can replace the Python core. See [Porting the core](docs/technical-implementation.md#porting-the-core).

### Verified hardware and software

The author verified this emulator only against hardware and software that the author owns. The list below shows some of the hardware and software titles that the author owns and used to verify the emulator. For commercial titles, the author tested it only with ROM, disk, and tape dumps from these physical items. There is no guarantee that other MSX1 or MSX2 titles work. Bug reports for other titles are welcome on [GitHub Issues](https://github.com/SangatsuUsagi/py-msx-emulator/issues), but support is best-effort.

**Hardware:**

- [Sony HB-10](https://www.msx.org/wiki/Sony_HB-10)
- [Sony HB-F1XD](https://www.msx.org/wiki/Sony_HB-F1XD)
- [MSX Standard Japanese Cartridge HBI-J1](https://www.msx.org/wiki/Sony_HBI-J1)
- [FM-PAC (FM Pana Amusement Cartridge)](https://generation-msx.nl/software/matsushita-electric-industrial/fm-pana-amusement-cartridge/1072)

**Software:**

- **MSX1:**
  - [Salamander (沙羅曼蛇) by KONAMI](https://generation-msx.nl/software/konami/salamander/941)
  - [Nemesis 2 (グラディウス2) by KONAMI](https://generation-msx.nl/software/konami/nemesis-2/932)
  - [Penguin Adventure (夢大陸アドベンチャー) by KONAMI](https://generation-msx.nl/software/konami/penguin-adventure/873)
  - [Game Master 2 (コナミの新10倍カートリッジ) by KONAMI](https://generation-msx.nl/software/konami/game-master-2/937)
  - [Mahjong Friend (雀フレンド) by TAITO](https://generation-msx.nl/software/taito/mahjong-friend/504)
- **MSX1 (cassette tape):**
  - [The Earth Fighter Rayieza (地球戦士ライーザ) by ENIX](https://generation-msx.nl/software/enix/the-earth-fighter-rayieza/788)
- **MSX2:**
  - [Dragon Slayer IV - Drasle Family (ドラゴンスレイヤーIVドラスレファミリー) by Falcom](https://generation-msx.nl/software/falcom/dragon-slayer-iv-drasle-family/979)
  - [Romancia - Dragon Slayer Jr. (ロマンシア) by Falcom](https://generation-msx.nl/software/falcom/romancia-dragon-slayer-jr/881)
  - [Space Manbow (スペースマンボウ) by KONAMI](https://generation-msx.nl/software/konami/space-manbow/1238)
- **MSX2 (floppy disk):**
  - [Dragon Slayer VI - The Legend of Heroes (ドラゴンスレイヤー英雄伝説) by Falcom](https://generation-msx.nl/software/falcom/dragon-slayer-vi-the-legend-of-heroes/1387)
  - [Letter Writer: Print Like Handwriting (はがき書右衛門) by Sony](https://generation-msx.nl/software/sony-corporation/letter-writer-print-like-handwriting/1181)
  - [The Print Shop II (プリントショップII) by Broderbund Japan](https://generation-msx.nl/software/broderbund-japan/the-print-shop-ii/1347)
  - [Balance of Power (バランス・オブ・パワー) by Mindscape](https://generation-msx.nl/software/mindscape/balance-of-power/1187)
  - [Urusei Yatsura: Koi no Survival Birthday (うる星やつら 恋のサバイバル・バースディ) by Micro Cabin](https://generation-msx.nl/software/arrow-soft/urusei-yatsura-koi-no-survival-birthday/897)
  - [Snatcher (スナッチャー) by KONAMI](https://generation-msx.nl/software/konami/snatcher/1144), with its SCC-I sound cartridge

---

## Contents

- [Emulated hardware](#emulated-hardware)
- [Spec-driven architecture](#spec-driven-architecture)
- [Performance](#performance)
- [Installation](#installation)
- [Usage](#usage)
- [Tools](#tools)
- [Remote control (Socket RPC & MCP)](#remote-control-socket-rpc--mcp)
- [Machine configuration](#machine-configuration)
- [Running tests](#running-tests)
- [Continuous integration](#continuous-integration)
- [Project layout](#project-layout)
- [Contributing](#contributing)
- [Acknowledgements](#acknowledgements)
- [License](#license)
- [History](#history)

---

## Emulated hardware

"Implementation" gives the source file(s). "Known limitations" lists the behavior that the emulator does not reproduce (yet).

### CPU: Zilog Z80

The CPU has the full register file (AF, BC, DE, HL, IX, IY, SP, PC, I, R, and the shadow registers). It implements all 252 documented opcodes, the CB/DD/ED/FD prefix tables, and the undocumented IXH/IXL/IYH/IYL register-access opcodes. It supports maskable interrupts (INT mode 1 and mode 2) and the non-maskable interrupt (NMI). Stepping is accurate to the T-state (one CPU clock cycle), with a configurable MSX **M1 wait state**. This wait state adds 1 T-state per opcode fetch, as on a real MSX (Sony MSX Technical Handbook: one wait state in the M1 cycle). The default of 0 keeps the core a pure Zilog Z80. The core passes the zexdoc and zexall instruction exercisers in full (see [Instruction exercisers](docs/technical-implementation.md#instruction-exercisers)).

- Implementation: `msx/cpu/z80.py`, `msx/cpu/opcodes_main.py`, `msx/cpu/registers.py`
- Known limitations:
  - The undocumented flag bits Y (bit 5) and X (bit 3) follow the Zilog NMOS rules. These rules also cover three less common sources of Y and X:
    - `BIT n,(HL)`: the internal MEMPTR register.
    - A repeating block instruction (`LDIR`/`LDDR`/`CPIR`/`CPDR`/`INIR`/`INDR`/`OTIR`/`OTDR`): its own address.
    - `SCF`/`CCF`: whether the previous instruction changed the flags.
  - The emulator does not model the NEC NMOS result of `SCF` and `CCF` on a real Sony HB-10 (NEC D780C-1, date code 8449) and HB-F1XD (Sharp LH0080A, date code 8725), where Y and X come from A only. The behavior of the LH0080A seems to depend on its production lot, and this lot at least gives the NEC result. The emulator targets a Zilog-compatible Z80.

### VDP (Video Display Processor): TMS9918A (MSX1)

The VDP has 16 KB of VRAM and 8 control registers. It implements Screen modes 0-3 (TEXT 1 (40 columns), GRAPHIC 1, GRAPHIC 2, MULTICOLOR). It also implements sprite rendering with size and magnification, the 5th-sprite and coincidence flags, and the VBlank (vertical blanking) interrupt, which occurs once per frame when the display area ends. The undocumented mixes of the mode bits work as on a real HB-10: M2+M3 is MULTICOLOR with a pattern set for each third of the screen, M1+M3 is TEXT 1 (40 columns) with a pattern set for each third, and M1+M2 (with or without M3) draws fixed stripes in the text and background colors. The two mixes with M1 set (M1+M3 and M1+M2) draw no sprites.

- Implementation: `msx/vdp/vdp.py`, `msx/vdp/renderer.py`
- Known limitations:
  - The emulator does not emulate mid-frame register-change timing. If a game changes the screen mode, colors, or sprite settings mid-frame, the new state applies to the whole frame. On real hardware, it applies only from the changed scanline onward.
  - In GRAPHIC 2 with R#4 bits 1-0 not both set, sprites 8-31 show copies in the lower thirds of the screen, as on a real HB-10: each sprite tests its Y against a line whose bits 7-6 R#4 masks. The emulator does not reproduce other sprite clones. The S#0 5th-sprite flag and sprite number follow measurements on a real HB-10.

### VDP: Yamaha V9938 (MSX2)

The VDP has 128 KB of VRAM, 24 control registers (R#0-R#23), and a programmable 16-color palette (9-bit, 3 bits each of R, G and B). It implements Screen modes 0-8 (SCREEN 0 through SCREEN 8) and the horizontal line interrupt (R#19/R#23, IE1). The line interrupt flag (FH) sets at the start of the horizontal retrace: T-state 160 of the line in the text modes, 176 in the others. It also implements the hardware command engine: HMMV, HMMM, HMMC, LMMV, LMMM, LMCM, LMMC, YMMM, LINE, PSET, POINT, SRCH. A banded renderer handles mid-frame register and palette changes. In GRAPHIC 6 and 7, VRAM has the planar layout of the real chip: even addresses are in the first 64 KB and odd addresses in the second 64 KB. The CPU data port, the command engine, the display and the sprite tables use this layout in these modes. The debugger, the socket RPC and save states show VRAM in this physical layout.

- Implementation: `msx/vdp/v9938.py`, `msx/vdp/v9938_renderer.py`
- Known limitations:
  - Command timing is approximate, not cycle-accurate. The emulator does not faithfully reproduce beam-raced blits or double-buffered VRAM updates within a single frame. For each line, a block command takes a cost per byte or dot for each byte or dot of the line, plus a cost per line. In GRAPHIC 4-7, both costs depend on the kind of raster line: blanking (border, vertical blanking, or display off), display with sprites off, and display with sprites on. Outside GRAPHIC 4-7, the command runs every NX dot of a line, with one cost table for the character modes (GRAPHIC 1-3, MULTICOLOR) and one for the text modes (TEXT 1, TEXT 2), and the kind of line has no effect. The costs come from measurements on a real HB-F1XD. The number of sprites does not change the cost. In GRAPHIC 4-7, LINE and SRCH also keep CE set for a measured time: a cost per dot, a cost per minor-axis step (LINE only), and a cost per command, each for the kind of line.
  - The R#13 blink timer controls the TEXT 2 character blink with R#12 colors and the GRAPHIC 4-7 automatic page alternation. It advances once per frame, where vertical blanking starts. An R#13 write in the VBlank interrupt therefore gets its full ON time, as on a real HB-F1XD. A mid-frame R#13 write takes effect for the whole frame. The emulator does not implement the undocumented R#1 bit 2 per-line blink timing.
  - The half-scanline CRT field-fusion shift that gives true interlaced output (double vertical resolution) is a deliberate non-goal, to keep the renderer simple and fast. The EO bit of R#9 drives the GRAPHIC 4-7 automatic even/odd page alternation, as on a real V9938.
  - Outside GRAPHIC 4-7, every command uses one VRAM byte per line, as HMMV, PSET, LMMV, LMMM, LINE, HMMM and YMMM do on a real HB-F1XD. Lines Y and Y + 1 share the byte, and X and NX do not change which byte it is. POINT, SRCH, LMCM, LMMC and HMMC also use this byte, as on a real HB-F1XD in SCREEN 1: POINT, SRCH, LMCM and the LMMM source read its bits 7-6, and LMMC writes each dot as PSET does. HMMC writes NX - 1 bytes per line to that byte (at least one), the first from CLR.
  - An HMMV, LMMV or HMMM started in GRAPHIC 4 or 5 follows a later change of the screen mode, as on a real HB-F1XD. After a change to a mode outside GRAPHIC 4-7, the rest of the command writes one byte (one dot for LMMV) per pair of lines, and the low byte of the write address stays that of the last write. The rest of the command then takes the time of the same command started in the new mode. Back in GRAPHIC 4-7, it writes full lines again. Other commands, and commands started in another mode, keep the rule of the mode where they started.
  - The undocumented mode mixes show palette color 15 over the display area, as on a real HB-F1XD: R#0 with M5 and M4 set and M3 clear, and, with M4 and M5 clear, the four mixes of M1, M2 and M3. The four M1/M2/M3 mixes draw no sprites. M4 or M5 with M1 or M2 set (other than TEXT 2) also shows palette color 15 with no sprites, as on a real HB-F1XD. In the M5+M4 mix, the border is the palette color of R#7 bits 3:0, and PSET, LMMV and HMMV write one byte per line, as on a real HB-F1XD. The other commands in that mix are not checked.
  - An S#5 read takes the scan position into S#3-S#6, as on a real HB-F1XD, except that a read at the start of the vertical blanking gives a Y value 2 more than real hardware. The X value is not measured.
  - A write to R#32-R#43 while an HMMV, LMMV, HMMM, LMMM, YMMM or LINE started in GRAPHIC 4-7 runs changes the rest of the command, as on a real HB-F1XD: for example a new NY sets the lines left, and a new NX or NY gives the rest of a LINE a new slope. SX and SY writes follow openMSX and are not measured.
  - S#8/S#9 read the source X that a running HMMM or LMMM has reached, and during an LMCM the X of the next dot to fetch, as on a real HB-F1XD.
  - A source in the expansion RAM (ARG MXS), which the emulated MSX2 machines do not have, reads every byte as 0xD9, and YMMM follows MXS. A real HB-F1XD reads mostly 0xD9, with some other values at no fixed place.

### PSG (Programmable Sound Generator): AY-3-8910

The PSG has 16 registers, 3 tone channels, a noise channel, and an envelope generator with 8 waveform shapes. Its amplitude table comes from measurements, not from an idealized geometric curve. The HB-10 and HB-F1XD machines use the levels measured on the real machines (`volume_db` in the machine YAML). The FS-A1F uses the HB-F1XD levels, because it has the same S1985 MSX-ENGINE. This is not verified on a real FS-A1F. The C-BIOS machines use the oscilloscope-measured AY-3-8910 DAC curve from [ayumi](https://github.com/true-grue/ayumi), an AY-3-8910/YM2149 emulator. The three channels add linearly. A real HB-F1XD makes three channels at full volume about 3.5 dB quieter each than one channel alone, with some distortion. The emulator does not model this, so PSG chords stay clean. The output is 44100 Hz PCM: 735 samples per frame on NTSC machines (60 fps) and 882 on PAL machines (50 fps).

**Sub-frame software-PCM** is sound that the CPU plays by fast writes to a volume register. Its reproduction records the cycle timestamp of each volume-register write. It then replays each write at its sample position in the frame. The tone generator integrates over each output sample. Thus an ultrasonic period-0 PCM carrier gives its band-limited duty average and does not alias to a full/zero chop.

- Implementation: `msx/psg.py`

### Key click: PPI Port C bit 7

PPI Port C bit 7 (I/O port 0xAA) drives a 1-bit DAC. Each change of the bit sets the output to 0 or to a fixed level. The emulator records the cycle of each change and places the change at its sample position in the frame. The Majutsushi cartridge DAC works in the same way. Thus the BIOS key click is audible, and software that toggles the bit plays 1-bit PCM. The level relative to the PSG is a fixed ratio. It is not yet checked against real hardware.

- Implementation: `msx/ppi.py`, `msx/dac.py` (the write-driven DAC channel that the key click and the Majutsushi DAC share)
- Known limitations:
  - The mix has no DC-blocking stage. On a real MSX, the click decays to silence after each edge. Here, a bit held at 1 stays as a constant offset until the next change.

### SCC: Konami SCC (Sound Creative Chip)

A 5-channel wavetable synthesizer. The emulator mixes its output into the audio output with the PSG. The SCC has two modes:

- **Compatible mode** (default): 4 waveform banks of 32 samples each (channel 5 uses the channel 4 waveform), with 12-bit frequency and 4-bit volume per channel. The KonamiSCC mapper activates this mode when a program writes 0x3F to 0x9000. The registers then appear at 0x9800.
- **Plus mode**: 5 _independent_ waveform banks. The frequency, volume, and enable registers move to a different register offset. The SCC-I cartridge (see below) uses this mode and selects it through `SCC.set_mode()`.

- Implementation: `msx/scc.py`
- Known limitations:
  - The deform/test register implements the frequency-multiply bits (FMLT0, FMLT1), the counter reset (CNTRES) and the waveform rotation. While a waveform rotates, a read of it is offset by the byte its channel plays, and a write to it has no effect. On the SCC-I only bit 6 rotates, and each waveform follows its own channel: in Compatible mode 0x9860-0x987F follows channel 4 and 0x98A0-0x98BF channel 5. A read of the register writes 0xFF to it. Bits 2-4 are stored only. The SCC in an SCC MegaROM uses bits 6 and 7 as the documentation gives them, which is not measured.
  - Each SCC write takes effect at the T-state of its instruction, so period rewrites change the pitch as on a real chip. For this, a machine with an SCC cartridge counts the clock for each instruction, as while a tape is mounted. This costs about 2 % of the speed on CPython.
  - A reset clears the channel enable and keeps the waveforms, periods and volumes. At power-on every waveform byte is 0xFF.

### SCC-I cartridge ("SCC+")

A bare sound cartridge with no game ROM. Enable it with `--extension1`/`--extension2 scc_plus`. See [`docs/README_extension.md`](docs/README_extension.md#scc-i-cartridge-scc) for activation and slot mechanics. The cartridge targets FDD (floppy-disk) MSX2 titles that use it only for its audio.

The cartridge has 64 KB of physical bank-switched RAM, addressed as if it were 128 KB. The RAM is blank: the emulator never loads a ROM or data file into it. The bank register ignores bit 3, so block N mirrors block N+8. This reproduces a documented real-hardware modification (["connect the two 64 KB banks"](http://bifi.msxnet.org/msxnet/tech/soundcartridge.html)). With it, one physical SCC-I cartridge works with both factory RAM-population variants. Each of the two target titles of this project expects one of these variants. `--extension1`/`--extension2 scc_plus_lower` selects the layout of the author's real cartridge instead: RAM in blocks 0-7 only, and blocks 8-15 read 0xFF and drop writes. Software that expects RAM in blocks 8-15 does not work with it.

A mode register selects the Compatible or Plus mode of the SCC chip on the cartridge. The cartridge also has per-window RAM-write control.

> **Note**: the author owns a real SCC-I cartridge (the one that comes with Snatcher). The SCC level against the PSG comes from a measurement of this cartridge on a real HB-F1XD. The rest of the implementation uses publicly available technical documentation. The `scc_plus_lower` RAM layout and the reset and power-on state of the SCC also come from runs on this cartridge. The deform register's frequency multipliers, counter reset, waveform rotation (with the channel that each waveform follows) and read side effect, and the timing of SCC writes, also come from runs on this cartridge.

| Item                | Detail                                                                                                                                      |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| Implementation      | `msx/mapper.py:SCCICart`                                                                                                                    |
| Activation          | `--extension1`/`--extension2 scc_plus` or `scc_plus_lower` (see [`docs/README_extension.md`](docs/README_extension.md#scc-i-cartridge-scc)) |
| Memory map          | 4 × 8 KB bank-switched RAM windows at `0x4000-0xBFFF`, mode register at `0xBFFE`/`0xBFFF`                                                   |
| SCC register window | `0x9800-0x9FFF` (Compatible mode) or `0xB800-0xBFFF` (Plus mode), as the mode register selects                                              |

### FM-PAC: MSX-MUSIC cartridge (YM2413/OPLL)

An optional overlay cartridge for MSX-MUSIC, the MSX standard for FM sound. Enable it with `--extension1`/`--extension2 fmpac`. See [`docs/README_extension.md`](docs/README_extension.md#fm-pac) for activation and ROM requirements. The cartridge has a 64 KB banked ROM, 8 KB of battery-backed SRAM that unlocks when 0x4D and 0x69 are written to 0x5FFE and 0x5FFF, and a YM2413 (OPLL) FM sound chip. The chip gives 9-channel 2-operator melody synthesis (15 built-in instruments plus a user-defined tone), ADSR envelopes, and rhythm mode (bass drum, snare, tom, top cymbal, hi-hat). The emulator mixes the chip output into the audio output with PSG/SCC.

| Item             | Detail                                                                                                                                                                                                                                                                               |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Implementation   | `msx/fmpac.py` (cartridge device), `msx/opll.py` (YM2413/OPLL chip)                                                                                                                                                                                                                  |
| Activation       | `--extension1`/`--extension2 fmpac` (see [`docs/README_extension.md`](docs/README_extension.md#fm-pac)), ROM at `roms/fmpac/fmpac.rom`                                                                                                                                               |
| Memory map       | 64 KB ROM in four 16 KB banks (`0x7FF7` bank register) at `0x4000-0x7FFF`. 8 KB SRAM (`0x1FFE` usable bytes at `0x4000-0x5FFD`, unlocked by 0x4D/0x69 at `0x5FFE`/`0x5FFF`). Memory-mapped OPLL registers (`0x7FF4`/`0x7FF5`) and enable register (`0x7FF6`)                         |
| I/O ports        | `0x7C`/`0x7D`, gated by bit 0 of the enable register                                                                                                                                                                                                                                 |
| SRAM persistence | `saves/sram/fmpac.sram`. The emulator loads it on start and saves it on exit if it changed                                                                                                                                                                                           |
| OPLL synthesis   | Python port of emu2413 v1.5.9: log-domain synthesis (log-sin + exp tables), hardware envelope-rate tables with key-scaling, AM/PM LFO, the YM2413 instrument ROM, and rhythm mode (register `0x0E`: bass drum, snare, tom, top cymbal, hi-hat) with the real short-noise / LFSR taps |

- Known limitations:
  - Output rate conversion uses an accumulate-and-average decimator (chip clk/72 → 44100 Hz), not the windowed-sinc resampler of emu2413. The averaging itself reduces the imaging; the output low-pass filter (above 19 kHz) removes only a small part of what remains.
  - The emulator includes only the YM2413 instrument set (no VRC7 or YMF281 banks).
  - No channel masking or stereo pan.

### Sony HBI-J1: Kanji-ROM + MSX-JE word processor

An optional overlay cartridge. Enable it with `--extension1`/`--extension2 hbi_j1`. See [`docs/README_extension.md`](docs/README_extension.md#sony-hbi-j1) for activation, ROM requirements, and licensing. The cartridge has two parts:

- A JIS Kanji font ROM I/O device at ports `0xD8-0xDB`, with no slot location of its own.
- An _expanded_ primary slot with two sub-slot devices: a Halnote-mapped MSX-JE word-processor ROM with 16 KB battery-backed SRAM, and a flat Kanji driver + BASIC extension ROM. `--extension1`/`--extension2` selects this slot.

The cartridge connects to a stock MSX2 host. Its expanded slot thus coexists with the slot 3 expansion of the host machine.

The author physically owns this cartridge and dumped its ROMs. Their SHA1 values match openMSX's `Sony_HBI-J1.xml`. This implementation thus targets real hardware, not only documentation.

| Item             | Detail                                                                                                                                                                                                                                |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Implementation   | `msx/kanji.py` (Kanji-ROM device), `msx/mapper.py:HalnoteMapper` (MSX-JE cartridge), `msx/machine_loader.py` (expanded overlay wiring)                                                                                                |
| Activation       | `--extension1`/`--extension2 hbi_j1` (see [`docs/README_extension.md`](docs/README_extension.md#sony-hbi-j1)), ROMs at `roms/hbi_j1/`                                                                                                 |
| Kanji-ROM I/O    | Ports `0xD8-0xDB`: bit 1 selects JIS level (1/2), bit 0 selects column/row write vs. data read. A 5-bit read counter auto-increments per read and wraps to byte 0 of the same glyph every 32 reads, as checked on the author's HBI-J1 |
| Sub-slot 0       | `HalnoteMapper`: 1 MB ROM (128 × 8 KB banks), 16 KB SRAM at `0x0000-0x3FFF` (bank-0 register bit 7), JIS2 dictionary sub-mapper over `0x7000-0x7FFF` (bank-1 register bit 7)                                                          |
| Sub-slot 1       | Flat 32 KB Kanji driver + BASIC ROM at `0x4000-0xBFFF`. `0x0000-0x3FFF`/`0xC000-0xFFFF` are open bus (0xFF on read)                                                                                                                   |
| SRAM persistence | `saves/sram/hbi-j1_msx-je.sram`. The emulator loads it on start and saves it on exit if it changed                                                                                                                                    |

### Audio output filter

A first-order low-pass filter models the RC filter on the real MSX audio output. Each machine YAML sets its cutoff (`audio.lowpass_hz`): 19300 Hz on the HB-F1XD and the C-BIOS MSX2 machines, 20000 Hz on the HB-10 and the C-BIOS MSX1 machines. These values make a PSG square wave fall at high frequencies about as it does on a real SONY HB-F1XD and HB-10 (2026-12-11 measurement: -2.47 dB and -0.65 dB at 16 kHz against 1 kHz). On the HB-10 the emulator falls 1.6 dB more at 16 kHz, because the PSG synthesis itself already falls there.

The machine YAML also sets the level of the cartridge sound (SCC, Majutsushi DAC, FM-PAC) against the PSG (`audio.cartridge_gain_db`). On the measured machines, FM at volume 0 is +3.49 dB (HB-F1XD) and +2.73 dB (HB-10) against PSG channel A at volume 15, and the emulator gives the same values within 0.1 dB. The FS-A1F value comes from public documentation (the mixing resistors) and is not verified on real hardware. An SCC channel at volume 15 is 6.40 dB under PSG channel A at volume 15 on a real HB-F1XD with the SCC-I, and the emulator gives -6.39 dB. The SCC of an SCC MegaROM uses the same level, which is not measured.

- Implementation: `frontend/audio_filter.py` (filter) and `msx/audio_mixer.py` (mix). The frontend applies the filter. The core's audio output is the unfiltered mix

### PPI (Programmable Peripheral Interface): Intel i8255

The PPI has the slot-select register (port 0xA8), the 11-row × 8-bit MSX keyboard matrix (port 0xA9), and row selection (port 0xAA). A read of the write-only control port 0xAB depends on the PPI chip of the machine. The `control_read` setting of each machine selects one of these values:

- `control` (default): the last mode word, as on a CMOS 82C55A.
- `open_bus`: 0xFF, as on the S1985 machines. Checked on a real HB-F1XD.
- `bus_latch`: a byte latched from the last PPI access, as on the S3527 in `hb_10` and `hb_10_64k`. Checked on a real HB-10.

- Implementation: `msx/ppi.py`
- Known limitations: the emulator does not implement the cassette output (port 0xAA bit 5) or the CAPS LED (bit 6). Bit 4 drives the cassette motor (see [Cassette tape](#cassette-tape)). Bit 7 drives the key click (see [Key click: PPI Port C bit 7](#key-click-ppi-port-c-bit-7)).

### Memory bus / slot system

A slot is the MSX mechanism that maps ROM, RAM or a cartridge into the CPU's 64 KB address space, in 16 KB pages. Each cartridge connector is a slot. MSX1 uses a 4-page × 4-slot dispatch. Slot 0 holds the BIOS ROM, slot 1 a cartridge, slot 2 an optional second cartridge, and slot 3 32 KB of RAM. On MSX2, primary slot 3 expands into 4 secondary slots. Sub-slot 3-0 holds the sub-ROM, and sub-slot 3-2 holds the RAM mapper.

`--extension1`/`--extension2` can also expand primary slot 1 and slot 2, each independently. These expansions coexist with the slot 3 expansion on the same machine, and each has its own secondary slot register. See [the "Slot model" section of `docs/README_extension.md`](docs/README_extension.md#slot-model) for what each slot can hold and which extensions expand a slot. At startup, the emulator rejects the same ROM or extension id on both cartridge slots.

| Item              | Detail                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Implementation    | `msx/memory.py`                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| Address space     | Flat 64 KB (0x0000-0xFFFF), four 16 KB pages                                                                                                                                                                                                                                                                                                                                                                                                                  |
| Slot 0 pages 0-1  | BIOS ROM (read-only, 0x0000-0x7FFF)                                                                                                                                                                                                                                                                                                                                                                                                                           |
| Slot 0 page 2     | Logo ROM (`cbios_logo_msx1.rom`) at 0x8000-0xBFFF. The machine YAML declares it as a `pages: [2]` entry next to the BIOS. Reads return 0xFF if the file is absent                                                                                                                                                                                                                                                                                             |
| Slot 0 page 3     | 16 KB SRAM at 0xC000-0xFFFF on some machines (e.g. `hb_10`). This is volatile work RAM. Unlike cartridge SRAM, it has no battery backup and the emulator does not save it. The machine YAML declares it as a `ram: {size_kb: 16, pages: [3]}` entry next to the BIOS                                                                                                                                                                                          |
| Slot 1            | Cartridge ROM via mapper. Open bus (0xFF on read, writes ignored) when no slot 1 ROM is present. `--extension1` expands it into sub-slots, see [`docs/README_extension.md`](docs/README_extension.md#slot-model)                                                                                                                                                                                                                                              |
| Slot 2            | Second cartridge ROM, with the mapper that `--mapper2` selects. Open bus (0xFF on read, writes ignored) when no slot 2 ROM is present. `--extension2` expands it into sub-slots, see [`docs/README_extension.md`](docs/README_extension.md#slot-model)                                                                                                                                                                                                        |
| Slot 3 (MSX1)     | 32 KB RAM at 0x8000-0xFFFF by default. Each machine sets the size (64 KB across all pages on `hb_10_64k`, unpopulated open bus on `hb_10`)                                                                                                                                                                                                                                                                                                                    |
| Slot 3 (MSX2)     | Expanded into 4 secondary slots: sub-ROM in 3-0, RAM mapper in 3-2                                                                                                                                                                                                                                                                                                                                                                                            |
| Known limitations | All RAM starts with every byte 0x00 at power-on: main RAM, the RAM mapper, and cartridge SRAM with no save file. A real RAM chip powers on with each cell biased toward 0 or 1, in a pattern that stays mostly the same for each chip. The emulator does not reproduce these per-machine patterns as openMSX does. A program that reads work RAM before it writes it can therefore fail. For example, Mahjong Friend (雀フレンド) does not start on `hb_f1xd` |

### RAM mapper

Main RAM in 16 KB segments, with segment registers at ports 0xFC-0xFF. The standard MSX2 machines have 128 KB (8 segments). `hb_f1xd_256k` has 256 KB, and the 512 KB extensions in [`docs/README_extension.md`](docs/README_extension.md) add more.

- Implementation: `msx/ram_mapper.py`

### RTC: RP5C01

A real-time clock at ports 0xB4-0xB5. On a real machine the battery keeps every register of the chip, so the emulator saves all four register blocks (52 nibbles of 4 bits each). Block 0 holds the clock digits. Block 1 holds the alarm and the settings, including the 12/24-hour select (register 10, bit 0). Blocks 2 and 3 hold 26 nibbles of CMOS RAM.

- Implementation: `msx/rtc.py`
- Register persistence: `saves/sram/rtc_<machine_id>.sram` (52 bytes), one file per machine. Real hardware has one physical RTC and battery per machine, unlike cartridge SRAM. The emulator loads the file on start and saves it on exit if it changed.
- Clock: starts at the host's local time when the emulator creates the machine, then advances with emulated time only. The clock runs at the emulated speed: fast under fast-forward, stopped while paused. The emulation is thus the same on every run with the same input. The saved clock digits are not used, because the emulator does not run the clock while the machine is off. The MSX can set the clock.
- Timer stop: while the timer is stopped (Timer EN clear), the divider below one second keeps running, and the chip holds one seconds carry, which it adds when the timer starts again. This comes from a run on a real HB-F1XD.
- Known limitations: there is no alarm or timer output.

### S1985 switched I/O

The S1985 MSX-ENGINE of the HB-F1XD answers on ports 0x40-0x47 when port 0x40 selects ID 0xFE. It has a 16-byte backup RAM (address on 0x41, data on 0x42) and a colour/pattern register pair (0x46, 0x47). The emulator models it on hb_f1xd, hb_f1xd_256k and fs_a1f. The register values, the 0x8B reads of the unused ports and what a reset keeps match a real HB-F1XD. The FS-A1F device follows public technical documentation and is not verified on real hardware.

- Implementation: `msx/s1985.py`
- RAM persistence: `saves/sram/s1985_<machine_id>.sram` (16 bytes), one file per machine. The emulator loads the file on start and saves it on exit if it changed.

### Cartridge mappers

A mapper is the bank-switching circuit in a cartridge. It shows a ROM larger than the 32 KB cartridge area one part at a time. It is not the [RAM mapper](#ram-mapper), which switches main RAM. The table also lists the types for cartridges with no bank switching (`FlatMapper`, `FixedPageMapper`). The emulator supports the mappers in the table below. A SHA1-based ROM database selects the mapper automatically. To override it, use `--mapper`/`--mapper1` (slot 1) or `--mapper2` (slot 2). Both options accept the same type list.

| Mapper                         | Description                                                                                                                                                                           |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `FlatMapper`                   | No bank switching. Mirrors the ROM across the 32 KB cartridge region. The CLI types `Mirrored` and `Normal` both select it                                                            |
| `Ascii8Mapper`                 | Four 8 KB windows. Control registers at 0x6000-0x7FFF                                                                                                                                 |
| `Ascii16Mapper`                | Two 16 KB windows. Control registers at 0x6000-0x7FFF                                                                                                                                 |
| `KonamiMapper`                 | Three 8 KB windows. A write to the window base address sets the bank register                                                                                                         |
| `KonamiSCCMapper`              | Same as Konami. Activates the SCC when a program writes 0x3F to 0x9000                                                                                                                |
| `MajutsushiMapper`             | ASCII8 variant with DAC output on writes to 0x9000                                                                                                                                    |
| `ASCII8SRAM2`, `ASCII8SRAM8`   | ASCII8 with 2 KB or 8 KB battery-backed SRAM                                                                                                                                          |
| `ASCII16SRAM2`, `ASCII16SRAM8` | ASCII16 with 2 KB or 8 KB battery-backed SRAM                                                                                                                                         |
| `RTypeMapper`                  | 8 KB windows. Bank 0 is fixed at the ROM start                                                                                                                                        |
| `FixedPageMapper`              | No bank switching. The ROM is visible only at a fixed base address (database types `Page2`, `0x4000`, `0x8000`). The rest of the cartridge region reads as open bus                   |
| `KoeiSRAM32Mapper`             | ASCII8 with 32 KB battery-backed SRAM. Adds 0x4000 to the set of windows that can select SRAM                                                                                         |
| `GameMaster2Mapper`            | Konami-style 128 KB ROM with 8 KB battery-backed SRAM. Each bank register selects a ROM page or a 4 KB SRAM half (mirrored across the 8 KB window). SRAM is writable at 0xB000-0xBFFF |

Slot 1 and slot 2 each select their mapper independently (`--mapper`/`--mapper1` and `--mapper2`, both auto-detected by default). Both slots support the same mapper set, including the SRAM-backed types. The SRAM of each slot persists to its own `saves/sram/<cartridge SHA1>.sram` path, written on exit if it changed.

`KonamiSCC` in either slot builds a real Konami-SCC chip, because a real Konami-SCC cartridge can occupy either slot (for example, behind a Konami slot-converter cartridge). But slot 1 and slot 2 share the single `SCC` chip of the machine. The emulator raises `MachineLoadError` in these cases:

- Both slots resolve to `KonamiSCC`.
- One slot resolves to `KonamiSCC` and the other slot selects `--extensionN scc_plus` or `scc_plus_lower`.

### Floppy disk drive (WD2793)

A generic FDC (Floppy Disk Controller) layer with four parts: disk image, drive, controller, and connection-style interface. On this layer, the emulator implements a WD2793 controller with the Sony/Philips connection style, as used by the Sony HB-F1XD. The registers are memory-mapped in slot 3 sub-slot 0. `--fdd1` mounts a `*.dsk` image. The emulator supports the boot of Disk BASIC (MSX BASIC with disk commands, from the DISK ROM of the machine), `CALL FORMAT`, and file read/write. The emulator writes changed sectors back to the `.dsk` file on exit, before a save state, and when the disk leaves its drive. You can swap disks at runtime with F6/Shift+F6 (see [In-emulator key bindings](#in-emulator-key-bindings)) or from the debugger REPL, the interactive command prompt (`fdd1`/`fdd2`).

Loading a save state does not swap disks. Each drive must already hold the disk that it held at the save: the same `.dsk` file, with the same contents. Otherwise the emulator refuses the load and changes nothing. For a multi-disk game, swap to that disk with F6 first, or, with `--resume`, list it first after `--fdd1`.

Some copy-protected disks have a sector whose data field fails its CRC on purpose, and the program checks that a read of it fails. A `.dsk` image cannot hold this. The emulator therefore reads an optional text file beside the image, `<image>.bad` (for example `disk.dsk.bad`), each time it mounts the image. The file lists logical sector numbers (from 0) and `N-M` ranges, separated by commas. Text after `#` is a comment. Without the file, the image reads like a disk with no protection. With their `.bad` files, The Print Shop II and Balance of Power are confirmed to get past their protection check.

A read of a listed sector returns its bytes and then ends with a CRC error, on the WD2793 and on the TC8566AF. A write of the sector clears the error until the next mount. An invalid `.bad` file stops the mount with an error. `tools/dskdd.py read` writes the file for the sectors that stay unreadable on a USB floppy drive. The emulator emulates only a data-field CRC error, not ID-field CRC errors or other protection methods.

A USB floppy drive cannot read the bytes of such a sector, so the image holds zeros there. A listed sector therefore reads as 512 bytes of 0xE5. This is the format filler that a real drive returns on a disk that checks only the error.

Some programs also check the content of the sector. For them, put the sector's bytes in a file and name it after one sector number on its own line, for example `14 SECTOR14.bin`. The name is relative to the directory of the `.dsk`, has no spaces, `,` or `#`, and is not a number. The file holds 512 bytes, or it is the `SECDMP.BIN` that `tools/SECDUMP.BAS` writes on a real MSX (see [tools/README_tools.md](tools/README_tools.md)). Each sector needs its own line, and several images can name the same file. Add these lines after the last `dskdd.py read`, which replaces the file. For example:

```
# dskdd.py read of /dev/sdb at 2026-12-02 16:05:49: unreadable sectors
14 SECTOR14.bin
```

Urusei Yatsura: Koi no Survival Birthday and Yajiuma Pennant Race are confirmed to get past their protection check when their `.bad` files name the files that `SECDUMP.BAS` read.

The emulator changes only the mounted copy. When it writes the image back, a listed sector that the program did not write keeps the bytes of the `.dsk` file.

- Implementation: `msx/fdc/wd2793.py`, `msx/fdc/interface.py`
- Known limitations:
  - The disk turns in 200 ms, with the ID fields at fixed angles that come from a real HB-F1XD: the ID field of sector 1 passes the head 4.54 ms after the index pulse, and sectors 2-9 follow 20.08 ms apart. READ ADDRESS waits for the next ID field and returns it with its real CRC. READ SECTOR and WRITE SECTOR wait for the data field of the sector, and a sector that is not on the track ends with RECORD NOT FOUND at the 6th index pulse. A Type I verify waits for the next ID field after the head settle. The emulator does not model a different speed or angle for each disk or side. READ TRACK and WRITE TRACK have no timing model.
  - READ TRACK is a bare stub.
  - WRITE TRACK discards the stream content and formats by byte count only. It does not interpret real gap bytes or address marks.
  - The emulator does not model the spread of the time at which bit 2 of the Sony/Philips drive register (0x7FFD) turns 0 after the motor stops. On real hardware, it spreads from about 1.85 s to 2.10 s. Bit 2 does not show a disk swap, as on a real HB-F1XD. The DISK ROM finds a swap when it reads the FAT again. After a write turns the motor off, bit 2 reads 0 after 1.96 s. Bit 7 stays 1 for 4.04 s.
  - The motor bit of 0x7FFD drives the drive's READY signal, as on a real HB-F1XD. After a motor-on write to a stopped drive, the WD2793 status shows NOT READY for 479 ms. After a motor-off write, the drive stays ready while bit 7 still reads 1 (4.04 s). While the drive turns, the INDEX status bit shows an index pulse every 200 ms, 1 ms wide. The head unloads at the 15th index pulse after the controller goes idle, and a Type I verify that finds no matching ID field ends with SEEK ERROR at the 6th. Both counts are measured on a real HB-F1XD. The WD279X data sheet gives 15 pulses and 5 revolutions. `--fdc-instant-ready` turns this READY and index timing off, for benchmarks.

### Floppy disk drive (TC8566AF)

A second controller and connection-style pair on the same generic FDC layer, as used by the Panasonic FS-A1F (`--machine fs_a1f`). The registers are memory-mapped in slot 3 sub-slot 2, as in the real FS-A1F layout (RAM in sub-slot 0, SUB ROM in sub-slot 1). They are the Main Status Register, the Data Register, and two control registers. Unlike the WD2793, this chip has no directly addressable TRACK or SECTOR register. `--fdd1` mounts `*.dsk` images in the same way.

The controller implements SPECIFY, SENSE INTERRUPT STATUS, SENSE DEVICE STATUS, RECALIBRATE, SEEK, READ DATA, WRITE DATA, and FORMAT. These commands are sufficient for the boot and sector-I/O path of the MSX DISK ROM and for `CALL FORMAT`.

- Implementation: `msx/fdc/tc8566af.py`, `msx/fdc/interface.py`
- Known limitations:
  - No timing model: every command completes at once.
  - Non-DMA mode only. The emulator does not model the DRQ2/-DACK2/DMATC pins of the chip.
  - The emulator does not implement READ DELETED DATA, WRITE DELETED DATA, READ DIAGNOSTIC, READ ID, or SCAN. The Disk BASIC boot and sector-I/O path does not need them.
  - Like WRITE TRACK on the WD2793, FORMAT discards the streamed descriptor bytes. It only blanks every sector of the current track and side. It does not write real gap, sync, ID, or CRC bytes.
  - Every shipped machine configures exactly one drive, so multi-drive support is not tested. A runtime disk-swap abort tracks only drive 0 correctly. Drive routing reads the target drive from the parameter byte of each command, not from a persistent Control Register 0 selection. Both behaviors match single-drive operation, as seen in real DISK ROM traffic.

### ROM database

SHA1 title lookup for automatic game-title detection and mapper selection.

| Item           | Detail                                                                                                                                       |
| -------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| Implementation | `host/romdb.py`                                                                                                                              |
| Data           | `roms/msx_romdb.json`                                                                                                                        |
| Source         | [openMSX software database](https://github.com/openMSX/openMSX/blob/master/share/softwaredb.xml) (see [Acknowledgements](#acknowledgements)) |
| Fallback       | If the database has no entry for the ROM, the emulator continues without a title and uses the `--mapper auto` heuristics                     |

### I/O bus

Range-based port registration. The bus sends each read and write to the registered handler.

- Implementation: `msx/io.py`

### Printer port

The MSX parallel printer port. The guest writes a byte to the data port, and the falling edge of STROBE on the status port sends it. With `--printer-log FILE`, the bytes go to FILE unchanged. There is no printer emulation: the file holds what the guest sends to a printer.

| Machine                             | Ports                   | Status read (ready / busy) |
| ----------------------------------- | ----------------------- | -------------------------- |
| `hb_10`, `hb_10_64k`                | 0x90-0x91               | 0xFD / 0xFF                |
| `hb_f1xd`, `hb_f1xd_256k`, `fs_a1f` | 0x90-0x97, with mirrors | 0x00 / 0x02                |
| `cbios_*`                           | No port                 | 0xFF                       |

With no printer attached, the port reads busy. A real HB-F1XD with no printer reads the busy value in the table.

- Implementation: `msx/printer.py`, `host/printer_output.py`
- Known limitations: a real HB-10 with no printer reads 0x02 on all eight ports 0x90-0x97, but the emulator reads 0xFF. The reads with a printer attached and ready are not yet checked on real hardware.

### Cassette tape

The cassette port plays a CAS tape image. `--tape FILE.cas` (or the `tape` key of `py_emulator.yaml`) mounts it at startup. The debugger, the socket RPC and the MCP server can insert, eject, rewind and seek the tape at run time. The host converts the CAS file into the tape signal at 1200 baud, the MSX BIOS default, with 2 s of silence and 8000 sync bits before the first block of a file, and 1 s and 2000 sync bits before each other block. The guest BIOS reads the signal with its own routines (`CLOAD`, `BLOAD"CAS:",R`, `RUN"CAS:"`). PPI Port C bit 4 starts and stops the motor, and the tape input is PSG register 14 bit 7. A PPI reset stops the motor, and the tape keeps its position. Every shipped machine has the port.

While a tape is mounted and the motor runs, the frontend runs as fast-forward and the window title shows `[TAPE]`. `--no-tape-fast` loads at normal speed. The speed does not change the result of a load. A save state records the identity of the tape signal (its size and SHA1), the position and the motor. It loads only with the same tape mounted.

- Implementation: `msx/cassette.py` (the core plays the signal), `host/cas_image.py` (CAS conversion), `host/tape.py` (the mounted file and its blocks)
- Known limitations:
  - CAS files only. Convert a WAV recording to CAS with `tools/wav2cas.py`. TSX files are not supported.
  - There is no recording: the cassette output (Port C bit 5) is not implemented.
  - There is no fast loader. A load takes the emulated time of the real tape. With tape-fast (on by default), it takes less wall-clock time.
  - Tape loads are not yet checked on real hardware.
  - While a tape is mounted, the CPU loop counts the clock at each instruction, so CPython runs slightly slower: 2.7% on an MSX2 cartridge game in the benchmark, with the motor off. PyPy shows no measurable difference. Eject the tape to get the full speed back.

### Keyboard / joystick input

The keyboard layout line (PSG register 14 bit 6) reads 0, the 50-on layout, on `hb_10` and `hb_10_64k`, as on a real HB-10. It reads 1, the JIS layout, on the other machines.

| Item               | Detail                                                                                                                                                                                                            |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Keyboard           | `msx/input.py` (the matrix: 11 rows × 8 bits, active-low, as in the MSX Technical Handbook) and `frontend/sdl2_keyboard.py` (host key to matrix cell mapping)                                                     |
| Physical joystick  | `frontend/sdl2_joystick.py`. SDL2 GameController (preferred) with a raw joystick fallback. Hot-plug and unplug                                                                                                    |
| Keyboard emulation | `frontend/sdl2_keyboard.py`. WASD = Joy1 directions. Z/X or ,/. = Trigger A/B. The arrow keys also give the directions. To override the key for a function, set `keyboard_joystick.buttons` in `py_emulator.yaml` |

- Known limitations:
  - No host key maps to the MSX numeric keypad (matrix rows 9-10).
  - The emulator does not model key ghosting (inherent to the diode-less matrix).
  - The emulator does not model Joystick Type A vs Type B detection (pin 7 second trigger). Every port behaves as Type B.
  - On macOS with a JIS keyboard, SDL2 can detect the host layout incorrectly as US right after launch. If symbol keys act incorrectly on a JIS machine (e.g. `cbios_msx2_jp`), switch the input source away and back once (⌘+Space). This usually fixes the problem. This is an SDL2/macOS quirk outside the control of this project.

### Mouse

An optional MSX mouse that follows the host mouse. It connects to a joystick port in place of the physical or keyboard joystick on that port. It reproduces the real protocol. The MSX toggles pin 8 of the port, an output that PSG register 15 drives. Each toggle clocks out one 4-bit nibble of signed relative motion, in the order X high, X low, Y high, Y low. A zero-delta alternate cycle follows, so the MSX BIOS mouse detection identifies the device as a mouse, not a trackball. The left and right buttons drive the trigger A/B lines of the port.

| Item           | Detail                                                                                                                              |
| -------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| Implementation | `msx/mouse.py` (protocol state machine), `msx/psg.py` (register 14/15 wiring)                                                       |
| Enable         | `--mouse[=1\|2]` (CLI) or `mouse.enabled`/`mouse.port` in `py_emulator.yaml`. The CLI flag always overrides the config file         |
| Host input     | SDL relative-mouse mode (cursor hidden and locked to the window). The motion scales with the integer `--scale` factor of the window |

- Known limitations:
  - The emulator does not implement the NYYRIKKI/Prodatron extended protocol (higher resolution, wheel, extra buttons).
  - The emulator does not implement absolute positioning.
  - The emulator does not implement the joystick mode that a real mouse enters when its left button is held down at power-on.

### SDL2 frontend

The window is the 256×212 base resolution times the integer `--scale` factor (768×636 at the default scale 3), for every machine and mode. The rendered frame is always 212 lines. The renderer centers 192-line SCREEN modes with border rows, so the 4:3 CRT aspect stays the same for all values of R#9 LN. SCREEN 6/7 (512 pixels wide) scale down to the same window width to keep the pixel aspect.

The frontend shows the colors through the hardware palette and plays mono audio at 44100 Hz through the analog-style low-pass filter. It also has these functions:

- Fullscreen toggle
- Screenshots
- State save and load
- Pause
- Fast-forward
- Mute
- Reset

The window title shows the fps, `[PAUSED]`/`[FF]`/`[TAPE]`/`[MUTE]` and the drive A disk. Fast-forward does not play audio. For automatic frame skip, see [Performance](#performance).

- Implementation: `frontend/sdl2_frontend.py`. The core mixes the audio every frame (`msx/audio_mixer.py`), also in headless runs (runs with no window). The frontend only queues it.

### State save/load

A complete hardware snapshot in a stdlib JSON container. It includes the CPU, RAM, VDP, PSG, the PPI latches, SCC, FM-PAC/OPLL, mapper banks, FDC register and phase state, the RTC, the S1985 switched I/O, the mouse, the printer port lines, and the cassette position and motor. The file is canonical JSON (RFC 8785): the same machine state always gives the same bytes, also from another implementation. It holds integers only, and byte blobs such as RAM and VRAM as base64 strings. [`msx/snapshot.schema.json`](msx/snapshot.schema.json) (JSON Schema) defines its layout.

The format version is 30. Save states from earlier versions do not load. A save state also records the machine configuration that it comes from (see [Machine configuration](#machine-configuration)). It loads only into the same machine, extensions and cartridge ROM. A save records the mounted `.dsk` by path, size, and SHA1. If the current disk does not match at load time, the load fails with an error and does not continue silently. The same applies to the mounted tape.

Each save also writes a PNG screenshot and updates the `saves/states/latest.*` symlinks for quick resume.

- Implementation: `msx/state.py` (snapshot encoding), `msx/snapshot.schema.json` (layout), `host/state_files.py` (files)

### Interactive debugger

A REPL that opens on Ctrl+C or on a breakpoint hit. It has breakpoints and watchpoints, step execution, register and VRAM dumps, disassembly, VDP trace, mapper trace, a slot inspector, floppy disk swap (`fdd1`/`fdd2 [FILE|-]`), and the cassette tape (`tape`). For the full command reference, see [`docs/debugger.md`](docs/debugger.md).

- Implementation: `host/debugger/`

### Debug tooling

Opt-in structured logging, CPU instruction trace, I/O port trace, and a hang detector.

- Implementation: `msx/trace.py` (the core records the events), `host/debug_log.py` (the log text)

---

## Spec-driven architecture

The author implemented this project with [Claude Code](https://claude.ai/code) and [OpenSpec](https://openspec.dev/).

Since v2.5.0, the project also uses [Allium](https://juxt.github.io/allium/) as a second, behavior-focused specification layer (`allium/*.allium`). This layer verifies that the implementation of each component stays aligned with its specification.

The `openspec/` and `allium/` specs are not published yet, but this is their layout. The OpenSpec specs are in `openspec/specs/<spec-id>/spec.md`, with one directory per component. Each ID has a domain prefix (`cpu-z80`, `vdp-tms9918a`, `audio-psg`, `fdc-wd2793`, and so on). Each file interleaves natural-language requirements with concrete WHEN/THEN scenarios. This is the start of `vdp-tms9918a`:

```markdown
### Requirement: VRAM

The VDP SHALL maintain 16 KB of video RAM as a `bytearray` of length 0x4000. All VRAM addresses SHALL be masked to 14 bits (`& 0x3FFF`).

#### Scenario: VRAM initialises to zero

- **WHEN** a `VDP` instance is created
- **THEN** all 16384 bytes of VRAM are 0x00

#### Scenario: VRAM write and read back

- **WHEN** a byte is written to VRAM address 0x1234 via the data port
- **THEN** reading VRAM at 0x1234 directly returns the same byte
```

Each scenario maps directly to a unit test. For a new feature or a change to an existing component, the spec changes first and the implementation follows.

---

## Performance

The `--benchmark` CLI flag gives these measurements. Real interactive sessions run somewhat slower than the numbers below, because `--benchmark` never opens an SDL window, queues audio, or uploads and blits textures. It does a headless, unthrottled run (no `FrameTimer` pacing) from a cold boot through the full frame count, so the measurement includes the BIOS boot time. As in interactive play, every frame runs full CPU emulation and mixes the frame's audio. It also renders the VDP output to an offscreen buffer and converts it to RGB.

Since v2.8.0, the core synthesizes the sound chips every frame, also in headless runs, and `--benchmark` converts every frame to RGB. Up to v2.7.8, `--benchmark` did neither. Do not compare the numbers below with numbers from v2.7.8 or earlier. The RGB conversion reuses each row that it already converted for an earlier frame. On most frames it thus costs little, under PyPy as well as under CPython.

For each (runtime, game) pair, the author measured 10 runs of 10000 frames each. The score is the average of the remaining 8 runs, after the removal of the fastest and the slowest run. No cassette tape is mounted (the deck is empty) during the runs. The `MSX1 on MSX2` rows run the same Salamander cartridge on the Sony HB-F1XD (`hb_f1xd`), so the V9938 draws the MSX1 screen.

| Platform                   | Runtime                      | Game                                                                | Avg FPS (`--benchmark`) | vs. 60 fps target |
| -------------------------- | ---------------------------- | ------------------------------------------------------------------- | ----------------------- | ----------------- |
| Apple MacBook Pro (M5 Pro) | CPython 3.12.13              | MSX1: Salamander (CPU+TMS9918+SCC)                                  | 387.10                  | ~6.5×             |
| Apple MacBook Pro (M5 Pro) | CPython 3.12.13              | MSX2: Dragon Slayer IV (CPU+V9938+PSG)                              | 537.50                  | ~9.0×             |
| Apple MacBook Pro (M5 Pro) | CPython 3.12.13              | MSX2: Dragon Slayer VI - The Legend of Heroes (CPU+V9938+FDC+FMPAC) | 118.06                  | ~2.0×             |
| Apple MacBook Pro (M5 Pro) | CPython 3.12.13              | MSX1 on MSX2: Salamander on HB-F1XD (CPU+V9938+SCC)                 | 336.40                  | ~5.6×             |
| Apple MacBook Pro (M5 Pro) | PyPy 7.3.19 (Python 3.10.16) | MSX1: Salamander (CPU+TMS9918+SCC)                                  | 1074.92                 | ~17.9×            |
| Apple MacBook Pro (M5 Pro) | PyPy 7.3.19 (Python 3.10.16) | MSX2: Dragon Slayer IV (CPU+V9938+PSG)                              | 1321.52                 | ~22.0×            |
| Apple MacBook Pro (M5 Pro) | PyPy 7.3.19 (Python 3.10.16) | MSX2: Dragon Slayer VI - The Legend of Heroes (CPU+V9938+FDC+FMPAC) | 745.42                  | ~12.4×            |
| Apple MacBook Pro (M5 Pro) | PyPy 7.3.19 (Python 3.10.16) | MSX1 on MSX2: Salamander on HB-F1XD (CPU+V9938+SCC)                 | 1008.15                 | ~16.8×            |
| Raspberry Pi 5             | CPython 3.12.13              | MSX1: Salamander (CPU+TMS9918+SCC)                                  | 101.03                  | ~1.7×             |
| Raspberry Pi 5             | CPython 3.12.13              | MSX2: Dragon Slayer IV (CPU+V9938+PSG)                              | 143.24                  | ~2.4×             |
| Raspberry Pi 5             | CPython 3.12.13              | MSX2: Dragon Slayer VI - The Legend of Heroes (CPU+V9938+FDC+FMPAC) | 31.82                   | ~0.53×            |
| Raspberry Pi 5             | CPython 3.12.13              | MSX1 on MSX2: Salamander on HB-F1XD (CPU+V9938+SCC)                 | 87.74                   | ~1.5×             |
| Raspberry Pi 5             | PyPy 7.3.19 (Python 3.10.16) | MSX1: Salamander (CPU+TMS9918+SCC)                                  | 218.66                  | ~3.6×             |
| Raspberry Pi 5             | PyPy 7.3.19 (Python 3.10.16) | MSX2: Dragon Slayer IV (CPU+V9938+PSG)                              | 273.00                  | ~4.5×             |
| Raspberry Pi 5             | PyPy 7.3.19 (Python 3.10.16) | MSX2: Dragon Slayer VI - The Legend of Heroes (CPU+V9938+FDC+FMPAC) | 158.44                  | ~2.6×             |
| Raspberry Pi 5             | PyPy 7.3.19 (Python 3.10.16) | MSX1 on MSX2: Salamander on HB-F1XD (CPU+V9938+SCC)                 | 211.53                  | ~3.5×             |

Not every tested combination reaches the raw 60 fps target. The smallest margin is ~0.53×, below the target, on Raspberry Pi 5 with CPython and Dragon Slayer VI. The FM-PAC (YM2413) synthesis is the heaviest per-frame load of the target titles. PyPy increases the same case to ~2.6×. The other Raspberry Pi 5 and CPython combinations reach the target: Salamander at ~1.7×, Dragon Slayer IV at ~2.4×, and Salamander on the HB-F1XD at ~1.5×.

Below 60 fps (the combination above, hardware slower than a Raspberry Pi 5, or a heavier title), the game runs in slow motion, at a rate proportional to the achieved frame rate. Audio also degrades (clicks or silence). The cause is that the emulator generates samples per frame, but the audio device always consumes them at 44100 Hz.

PyPy3 is the recommended way to keep headroom on constrained hosts such as a Raspberry Pi. It is a drop-in alternative to CPython. On the Raspberry Pi 5 it gives about 1.9 to 5.0 times the CPython throughput (see the table above).

The PyPy numbers vary more from run to run than the CPython numbers, probably because of OS scheduling and thermal throttling. Treat them as approximate.

Automatic frame skip (`--frame-skip auto`, the default) suppresses VDP pixel rendering on frames that miss the deadline. The VBlank interrupt still fires every frame, and the emulator still computes the sprite collision and 5th/9th-sprite flags. A skipped frame thus never changes what the game sees. This makes the display smoother on hosts that are near but below the 60 fps target. Frame skip saves only the drawing: on a title where sound synthesis dominates, such as an FM-PAC title, it gains little. Frame skip has no effect on audio quality: underruns stay on any platform below 60 fps. To disable frame skip, use `--frame-skip none`.

`--speed` scales the target frame rate. For example, `--speed 2.0` runs the game at 2× real time on a sufficiently fast host. It does not compensate for slow host throughput, and it does not improve audio quality on slow hardware.

### Benchmark history

Avg FPS (`--benchmark`) from v0.1.0 through v2.15.0, one chart per platform. Solid lines are CPython and dashed lines are PyPy. The points up to v2.7.5 use an older method, which the author used up to v2.7.8: the same cold boot as above, without sound synthesis. The points from v2.8.1 use the method above. You cannot compare the numbers of the two methods, so the lines break where the method changes. The HB-F1XD lines have points only for v2.8.1 and for v2.11.5 and later, the versions that the author measured on that machine.

![Benchmark history on Apple MacBook Pro (M5 Pro)](assets/bench-history-m5pro.png)

![Benchmark history on Raspberry Pi 5](assets/bench-history-rpi5.png)

---

## Installation

See [QUICK_START.md](QUICK_START.md) for requirements, installation steps, and BIOS setup.

---

## Usage

### Running the emulator

```bash
# With a cartridge (the ROM database selects the machine)
python . path/to/game.rom

# Explicitly select MSX1 (Japan)
python . path/to/game.rom --machine cbios_msx1_jp

# Explicitly select MSX2 (Japan)
python . path/to/game.rom --machine cbios_msx2_jp

# Double emulation speed
python . path/to/game.rom --speed 2.0

# Window scale (default 3): 2x for a small display, 4x for a large one
python . path/to/game.rom --scale 4

# Dual cartridge (slot 1 and slot 2)
python . path/to/game1.rom --slot2 path/to/game2.rom

# Same, with slot 1 given explicitly instead of positionally
python . --slot1 path/to/game1.rom --slot2 path/to/game2.rom

# Sony HB-F1XD with a floppy disk mounted in drive A (boots Disk BASIC)
python . --machine hb_f1xd --fdd1 path/to/disk.dsk

# Create a blank 720 KB disk to format with CALL FORMAT
python tools/dskblank.py blank.dsk

# Force a specific mapper type (--mapper2 accepts the identical type list)
python . path/to/game.rom --mapper KonamiSCC

# Add an FM-PAC (MSX-MUSIC) cartridge in slot 2 alongside a game in slot 1
python . path/to/game.rom --extension2 fmpac

# Connect an SCC-I (SCC+) cartridge in slot 2 (no cartridge ROM argument).
# Boot from floppy instead
python . --machine hb_f1xd --extension2 scc_plus --fdd1 path/to/disk.dsk

# Attach the Sony HBI-J1 Kanji-ROM/MSX-JE cartridge (expands slot 2)
python . --extension2 hbi_j1

# --extension1/--extension2 are fully symmetric: either slot can host any
# extension id, including two different ones at once (a game in the other
# slot, or a second extension)
python . --extension1 fmpac --extension2 hbi_j1

# More --extension1/--extension2 ids (MSX-DOS2 + RAM expansion, Kanji font,
# View font) are documented in docs/README_extension.md

# Attach an MSX mouse to Joy2 (default port), driven by the host mouse
python . path/to/game.rom --mouse

# Attach an MSX mouse to Joy1 instead
python . path/to/game.rom --mouse=1

# Mount a CAS tape, then load it in BASIC with CLOAD, BLOAD"CAS:",R, or
# RUN"CAS:" (an ASCII file)
python . --machine hb_10 --tape path/to/game.cas

# Write what a program prints to a file (a machine with a printer port)
python . --machine hb_f1xd --printer-log out.prn

# Resume from the most recent save state
python . path/to/game.rom --resume

# Resume from a specific save file
python . path/to/game.rom --resume saves/states/game_20260605_120000.state

# Enable debug logging
python . path/to/game.rom --debug --log trace.log

# Set breakpoints at startup
python . path/to/game.rom --break-point C000,D000

# Run 300 frames headlessly and capture VDP trace (no SDL window)
python . path/to/game.rom --count-frame 300 --vdp-trace --vdp-trace-out trace.log

# Benchmark: run 10000 frames headlessly (default) and report average FPS
python . path/to/game.rom --benchmark

# Benchmark 30000 frames starting from a saved scene
python . path/to/game.rom --benchmark 30000 --resume saves/states/game_20260605_120000.state
```

### Command-line options

| Option                                                 | Default                | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ------------------------------------------------------ | ---------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `cartridge`                                            | _(none)_               | Path to the slot 1 cartridge ROM. Shorthand for `--slot1 cartridge --mapper1 auto`. Conflicts with `--slot1`/`--extension1`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `--slot1 ROM1`, `--slot ROM1`                          | _(none)_               | Path to the slot 1 cartridge ROM, as an alternative to the positional `cartridge` argument. Conflicts with that argument and with `--extension1`. `--slot` is an alias for `--slot1`, in the same way as `--mapper` is an alias for `--mapper1`                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `--machine MACHINE_ID`                                 | _(auto)_               | Machine configuration ID (e.g. `cbios_msx2_jp`). When omitted, the ROM database selects it automatically                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `--speed FLOAT`                                        | `1.0`                  | Emulation speed multiplier                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `--scale N`                                            | `3`                    | Integer window scale over the 256×212 base resolution (e.g. `2` for a small display, `4` for a large one)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `--mapper TYPE`, `--mapper1 TYPE`                      | `auto`                 | Slot 1 mapper (`--mapper` is an alias for `--mapper1`): `auto`, `Mirrored`, `Normal`, `ASCII8`, `ASCII16`, `Konami`, `KonamiSCC`, `Majutsushi`, `ASCII8SRAM2`, `ASCII8SRAM8`, `ASCII16SRAM2`, `ASCII16SRAM8`, `R-Type`, `Page2`, `0x4000`, `0x8000`, `KoeiSRAM32`, `GameMaster2`                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `--slot2 ROM2`                                         | _(none)_               | Path to the slot 2 cartridge ROM. Conflicts with `--extension2`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `--mapper2 TYPE`                                       | `auto`                 | Slot 2 mapper. Same type list as `--mapper1`, including KonamiSCC and every SRAM-backed type. Slot 2 SRAM persists in the same way as slot 1 SRAM. KonamiSCC shares the single SCC chip of the machine with slot 1 (see [Cartridge mappers](#cartridge-mappers))                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `--extension1 ID`, `--extension2 ID`, `--extension ID` | _(none)_               | Overlay a slot 1/slot 2 extension device. See [`docs/README_extension.md`](docs/README_extension.md) for the full list of ids and what each one is. `--extension1` conflicts with the positional `cartridge`, `--slot1`, and `--mapper1`. `--extension2` conflicts with `--slot2`/`--mapper2`. At startup, the emulator rejects the same extension id (or the same ROM, for `--slot1`/`--slot2`) on both slots. `none` forces no extension overlay on that slot, even when `py_emulator.yaml` sets one. This makes `--slotN`/`--mapperN` of that slot available on the CLI. `--extension` is an alias for `--extension2`, with the same meaning it had before `--extension1`/`--extension2` existed |
| `--fdd1 DSK [DSK ...]`                                 | _(none)_               | Floppy `*.dsk` image(s) for drive A (machines with an FDC, e.g. `hb_f1xd`). The emulator mounts the first image at startup. F6 steps through the list. Writes go back to the file on exit, before a save state, and when the disk leaves its drive. Put the positional `cartridge` before `--fdd1` (or use `--slot1`). Otherwise the emulator reads the cartridge path as one more disk image                                                                                                                                                                                                                                                                                                       |
| `--fdd2 DSK`                                           | _(none)_               | Floppy `*.dsk` image mounted in drive B, on a machine with two drives. Every shipped machine has one drive, so the emulator ignores `--fdd2` with a warning                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `--resume [FILE]`                                      | _(none)_               | Resume from `saves/states/latest.state`, or a specific `.state` file. Mount the disks the state was saved with: the first `--fdd1` image must be the one that was in drive A                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `--mouse [1\|2]`                                       | _(none)_               | Attach an MSX mouse to a joystick port (bare = Joy2). Overrides the `mouse` settings in `py_emulator.yaml`. Headless runs (`--count-frame`, `--benchmark`) attach it too, so a state saved with a mouse resumes there                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `--tape CAS`                                           | _(none)_               | Mount a CAS tape image at startup. Only CAS is supported: convert a WAV recording to CAS with `tools/wav2cas.py`. A missing or invalid file stops with an error. With `--resume`, give the tape that the state was saved with                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `--tape-fast`, `--no-tape-fast`                        | on                     | Run as fast-forward while a tape is mounted and its motor runs. `--no-tape-fast` loads at normal speed                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `--printer-log FILE`                                   | _(none)_               | Attach a printer to the printer port and write the raw bytes it receives to FILE (created or truncated). A machine with no port stops with an error. Cannot be used with `--benchmark`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `--frame-skip MODE`                                    | `auto`                 | Frame skip: `auto` skips VDP rendering on late frames. `none` disables frame skip                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `--debug`                                              | off                    | Enable structured diagnostic logging to stderr                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `--log FILE`                                           | _(none)_               | Write diagnostic log to a file (requires `--debug`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `--vdp-trace`                                          | off                    | Enable VDP register-write tracing to stdout                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `--vdp-trace-out FILE`                                 | stdout                 | Write VDP trace to FILE instead of stdout                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `--mapper-trace`                                       | off                    | Enable cartridge mapper bank-switch tracing (MAP_BANK records)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `--mapper-trace-out FILE`                              | stdout                 | Write mapper trace to FILE instead of stdout                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `--count-frame N`                                      | _(none)_               | Run exactly N frames headlessly and exit (no SDL window)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `--benchmark [FRAMES]`                                 | _(none)_               | Run headlessly, unthrottled, for FRAMES frames (default: 10000) and report average FPS. Combine with `--resume` to benchmark from a saved scene. Mutually exclusive with `--count-frame`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `--fdc-instant-ready`                                  | off                    | Make a WD2793 disk drive (HB-F1XD) ready whenever it has a disk, with no motor spin-up or spin-down time and no index pulses, as in v2.14.0 and earlier. For benchmarks that compare versions on a disk-booted title. With no index pulses, sector commands also start at once, and the verify and the head unload take fixed times. The step rate and the head settle still take time |
| `--break-point ADDRS`                                  | _(none)_               | Comma-separated hex breakpoint addresses, max 4                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `--watch-point ADDRS`                                  | _(none)_               | Watchpoint addresses, max 4. Append `,r`, `,w`, or `,rw` after each address to restrict to read, write, or both (default: `rw`). Example: `C000,rw,D000,r`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `--rpc`                                                | off                    | Enable the embedded Unix-socket JSON-RPC control server (interactive run mode). See [Remote control](#remote-control-socket-rpc--mcp)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `--rpc-socket PATH`                                    | `/tmp/py_msx_emu.sock` | Unix socket path for `--rpc` (no effect without `--rpc`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |

### Configuration file (`py_emulator.yaml`)

You can set frequently used defaults in an optional `py_emulator.yaml` at the repository root. You then do not need to type the flags on every run. Copy the bundled `py_emulator.example.yaml` to `py_emulator.yaml` and edit it:

```bash
cp py_emulator.example.yaml py_emulator.yaml
```

Values resolve in this order of precedence: **built-in default < `py_emulator.yaml` < command-line argument**. A flag that you pass always wins. The file supplies only the options that you do not pass. If the file is absent, the behavior does not change. Git ignores the file, so local settings stay out of version control.

```yaml
machine: cbios_msx2_jp # default machine ID (auto-detected when unset)
speed: 1.0 # emulation speed multiplier
scale: 3 # integer window scale over the 256x212 base
# slot1: roms/slot1.rom  # slot 1 cartridge ROM path (unset = use the positional cartridge argument)
# slot2: roms/slot2.rom  # slot 2 cartridge ROM path (unset = no slot 2 cartridge)
# mapper1/mapper2 are CLI-only (--mapper / --mapper1 / --mapper2); not configurable here
# extension1: fmpac        # overlay a slot 1 extension -- see docs/README_extension.md
# extension2: hbi_j1       # overlay a slot 2 extension ('extension' also still works, as a legacy alias for extension2)
# fdd1: [disks/a.dsk, disks/b.dsk]  # drive A disk list (one path or a list); F6 steps through it
# tape: tapes/game.cas     # CAS tape mounted at startup (--tape overrides it)
frame_skip: true # true = auto (default), false = none (disable)

rpc:
  enabled: false
  socket: /tmp/py_msx_emu.sock

joystick:
  turbo_hz: 20 # auto-fire rate (round(60 / turbo_hz) frames)
  buttons: # SDL GameController button per MSX function
    up: dpup
    down: dpdown
    left: dpleft
    right: dpright
    trigger_a: a
    trigger_b: b
    turbo_a: y # auto-fire Trigger A
    turbo_b: x # auto-fire Trigger B

keyboard_joystick:
  buttons: {} # Joy1 key overrides, e.g. { trigger_a: j }
    # up: i               # (each entry replaces that function's default
    # down: k             #  key(s) entirely, with no partial merge.
    # left: j             #  See py_emulator.example.yaml for the full
    # right: l            #  key-name vocabulary)
    # trigger_a: n
    # trigger_b: m

mouse:
  enabled: false # attach an MSX mouse driven by the host mouse
  port: 2 # 1 (Joy1) or 2 (Joy2); default 2 when enabled

hotkeys: {} # frontend hotkey overrides, e.g. { pause: f6, disk_next: f11 }
  # disk_next: f6         # built-in defaults; each entry replaces one action's key
  # disk_eject: shift+f6  # keys: f1..f12, optionally "shift+"; not f1-f5,
  # fast_forward_hold: f7 # shift+f1-f5 (MSX keys) or f8-f10 (fixed hotkeys)
  # fast_forward_lock: shift+f7
  # pause: f11
  # fullscreen: shift+f11
  # mute: f12
  # reset: shift+f12
```

These settings are configurable: `machine`, `speed`, `scale`, `slot1`, `slot2`, `extension1`, `extension2`, `fdd1`, `tape`, `frame_skip`, `mouse`, `hotkeys`, and the RPC, gamepad, and keyboard-joystick settings. `extension` also still works, as a legacy alias for `extension2`. `mapper1`/`mapper2` are CLI-only (see `--mapper`/`--mapper1`/`--mapper2` above). Also note these points:

- The gamepad button map applies to the SDL GameController path. Both ports share one map.
- `keyboard_joystick.buttons` applies only to the Joy1 keyboard emulation.
- `--mouse` on the command line always overrides `mouse.enabled`/`mouse.port`.
- `fdd1` takes one path or a list of paths. `--fdd1` on the command line replaces the whole list.
- `hotkeys` moves a frontend hotkey to another function key. The emulator stops at startup with an error in these cases: two actions use one key, a key is an MSX key (F1-F5, Shift+F1..F5), or a key is a fixed hotkey (F8-F10).

See `py_emulator.example.yaml` for the full annotated list and the valid button and key-name labels.

### In-emulator key bindings

| Key              | Action                                                                                                                       |
| ---------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| Ctrl + Q         | Quit                                                                                                                         |
| Ctrl + C         | Open the debugger REPL (see [`docs/debugger.md`](docs/debugger.md)). The REPL runs in the terminal that started the emulator |
| F6               | Mount the next disk image of the `--fdd1` list in drive A (wraps to the first). No effect on machines without an FDC         |
| Shift + F6       | Eject the drive A disk, or insert the current list image again                                                               |
| F7 (hold)        | Fast-forward: run without the speed limit while you hold the key                                                             |
| Shift + F7       | Turn fast-forward on or off (latched)                                                                                        |
| F8               | Save state to `saves/states/<title>_YYYYMMDD_HHMMSS.state`\*                                                                 |
| F9               | Load most recent save state. The drives must hold the disks they held at the save (it does not swap disks)                   |
| F10              | Save screenshot to `saves/screenshots/screenshot_YYYYMMDD_HHMMSS.png`                                                        |
| F11              | Pause or resume (separate from the RPC pause: neither one resumes the other)                                                 |
| Shift + F11      | Toggle fullscreen                                                                                                            |
| F12              | Mute or unmute the audio (the sound chips keep running)                                                                      |
| Shift + F12      | Reset the machine                                                                                                            |
| Esc, F1-F5       | Passed through to the MSX keyboard matrix. Shift+F1..F5 give MSX F6-F10                                                      |
| Ctrl + F1        | MSX HOME                                                                                                                     |
| Ctrl + F2        | MSX INS                                                                                                                      |
| Ctrl + F3        | MSX DEL                                                                                                                      |
| Ctrl + F4        | MSX STOP                                                                                                                     |
| Ctrl + F5        | MSX SELECT                                                                                                                   |
| Left Alt/Option  | MSX GRAPH                                                                                                                    |
| Right Alt/Option | MSX CODE/KANA                                                                                                                |
| Shift + 0        | MSX "\_", the character that SHIFT+"\" gives. "\" is a JIS-only key that International keyboards do not have                 |

\* `<title>` is the game title from the ROM database. If the database has no entry for the cartridge, `<title>` is `"py-msx-emulator"`.

F6, F7, F11, F12 and their Shift combinations are the built-in defaults. To assign other keys, set `hotkeys` in `py_emulator.yaml` (see [Configuration file](#configuration-file-py_emulatoryaml)). These hotkeys never reach the MSX keyboard. While you hold Shift for one of them, the MSX does not see SHIFT either.

**Note (macOS):** macOS can reserve some of these keys as system-wide shortcuts: `^F1`-`^F5` (Ctrl+F1..F5, e.g. "Move focus to the menu bar" = `^F2`), F11 ("Show Desktop") and F12. See System Settings → Keyboard → Keyboard Shortcuts, and the "Use F1, F2, etc. keys as standard function keys" setting. If a key does not reach the emulator, disable the shortcut there. You can also move F6, F7, F11 and F12 with `hotkeys` in `py_emulator.yaml`.

**Note (JIS BIOS machines):** with an International host keyboard on the HB-F1XD and other Japanese MSX machines, the keytop and the typed character do not always match. These machines run a Japanese BIOS ROM, and the character-decode table of that ROM is always the JIS table, whatever the `keyboard_type` setting in the machine config is. `keyboard_type` controls only which host key maps to which cell of the MSX keyboard matrix. The BIOS decides the character for each cell. `"_"` is the only character with no key on an International keyboard, so Shift+0 types it (see the table above). All other keys still type a character, but not always the character on the keytop.

**Keyboard joystick emulation (Joy 1):** the table below shows the built-in defaults. To override the key for a function, set `keyboard_joystick.buttons` in `py_emulator.yaml` (see [Configuration file](#configuration-file-py_emulatoryaml)).

| Key    | Action    |
| ------ | --------- |
| W / ↑  | Up        |
| S / ↓  | Down      |
| A / ←  | Left      |
| D / →  | Right     |
| Z or , | Trigger A |
| X or . | Trigger B |

---

## Tools

Standalone command-line utilities in `tools/`:

- Disk image tools: an interactive ftp-style shell, a blank-image creator, and a raw-sector copier for a physical USB floppy drive.
- The RPC/MCP client tools for [Remote control](#remote-control-socket-rpc--mcp) below.
- Two tape tools that convert between a WAV and the MSX tape format: `bas2wav.py` makes a tape WAV from an ASCII BASIC program, and `wav2cas.py` converts a tape WAV to a CAS file for `--tape`.
- `golden_state.py` runs fixed cases on the whole core and checks the audio and video hashes of the result against `tests/vectors/golden_state.json`.
- Two runners check the Z80 core alone against external instruction tests: `run_z80_exercisers.py` (zexdoc, zexall, z80test) and `run_singlestep_tests.py` (SingleStepTests/z80). See [Instruction exercisers](docs/technical-implementation.md#instruction-exercisers) in the technical docs.

For full usage, options, and examples for every script, see [`tools/README_tools.md`](tools/README_tools.md) / [`tools/README_tools_ja.md`](tools/README_tools_ja.md).

---

## Remote control (Socket RPC & MCP)

With `--rpc`, the emulator opens a local Unix-socket JSON-RPC server, and `tools/mcp_server.py` wraps it as an MCP (Model Context Protocol) server. External tools, a test harness, or an AI coding agent such as Claude Code can then pause, inspect, and control a running instance. For setup, the method reference, and security notes, see [`tools/README_tools.md`](tools/README_tools.md#remote-control-socket-rpc--mcp) / [`tools/README_tools_ja.md`](tools/README_tools_ja.md#リモート制御socket-rpc--mcp).

---

## Machine configuration

YAML files in `config/machines/` declare the hardware topology: VDP type, RAM size, slot wiring, and ROM files. The `--machine` flag selects a configuration by ID. When you omit it, the ROM database selects the generation automatically (MSX1 ROM → `cbios_msx1_jp`, MSX2 ROM or no cartridge → `cbios_msx2_jp`).

### Available machine IDs

| ID              | Generation | Region          | VDP      |
| --------------- | ---------- | --------------- | -------- |
| `cbios_msx1`    | MSX1       | International   | TMS9918A |
| `cbios_msx1_jp` | MSX1       | Japan           | TMS9918A |
| `cbios_msx1_eu` | MSX1       | Europe          | TMS9918A |
| `cbios_msx1_br` | MSX1       | Brazil          | TMS9918A |
| `cbios_msx2`    | MSX2       | International   | V9938    |
| `cbios_msx2_jp` | MSX2       | Japan (default) | V9938    |
| `cbios_msx2_eu` | MSX2       | Europe          | V9938    |
| `cbios_msx2_br` | MSX2       | Brazil          | V9938    |
| `hb_10`         | MSX1       | Japan           | TMS9918A |
| `hb_10_64k`     | MSX1       | Japan           | TMS9918A |
| `hb_f1xd`       | MSX2       | Japan           | V9938    |
| `hb_f1xd_256k`  | MSX2       | Japan           | V9938    |
| `fs_a1f`        | MSX2       | Japan           | V9938    |

`hb_10` (Sony HB-10) uses the real machine ROM, with 16 KB of RAM in slot 0 next to the BIOS. Slot 3 is empty, as on real hardware. Put its `hb-10_basic-bios1.rom` in `roms/hb_10/`.

The VDP of the HB-10 is a TMS9118NL. The emulator implements it as the functionally equivalent TMS9918A.

`hb_10_64k` models an HB-10 with the 64 KB RAM modification that the [Sony HB-10 category page](https://www.msx.org/wiki/Category:Sony_HB-10) describes. This configuration removes the 16 KB RAM from slot 0, and slot 3 holds 64 KB of flat RAM across all four pages. It uses the `hb_10` ROM from `roms/hb_10/`. The author has not verified this configuration against a modified unit.

`hb_f1xd` (Sony HB-F1XD) uses the real machine ROMs and adds a WD2793 floppy disk drive. Put its `hb-f1xd_basic-bios2.rom`, `hb-f1xd_msx2sub.rom`, and `hb-f1xd_disk.rom` in `roms/hb_f1xd/`, and mount a disk with `--fdd1`.

`hb_f1xd_256k` uses the same ROMs and floppy drive as `hb_f1xd` above. But it replaces the flat 64 KB RAM in slot 3 with a 256 KB RAM mapper. MSX-DOS2 needs this mapper for its extended BIOS mapper support routines. These routines require a RAM mapper of at least 128 KB, and they cannot use flat RAM of any size.

> **Note**: no real HB-F1XD variant with a 256 KB RAM mapper ever existed. Real HB-F1XD hardware always has a fixed 64 KB of flat RAM, not a RAM mapper. `hb_f1xd_256k` is an invented configuration. It makes no claim about real hardware. Its only purpose is to give MSX-DOS2 the memory layout that it needs. It keeps all other real-hardware HB-F1XD declarations unchanged.

`fs_a1f` (Panasonic FS-A1F) uses the real machine ROMs and adds a TC8566AF floppy disk drive. Put its `fs-a1f_basic-bios2.rom`, `fs-a1f_msx2sub.rom`, and `fs-a1f_disk.rom` in `roms/fs_a1f/`, and mount a disk with `--fdd1`. Real hardware has these as one combined 128 KB mask ROM. The comment in `config/machines/fs_a1f.yaml` gives the expected split.

> **Note**: real FS-A1F hardware also includes a bundled "Cockpit" application and a Kanji ROM/font device. The emulator does not emulate either of them. The author does not own a real FS-A1F. This implementation thus uses publicly available technical documentation, and the author has not verified it against real hardware.

### Machine YAML structure

A machine file declares the CPU, the slot wiring, and the built-in devices. The device definitions are separate, in `config/devices/`. A machine file refers to them with `ref:`.

```yaml
schema_version: 1
id: cbios_msx2
name: "Generic MSX2 (C-BIOS, International)"
generation: msx2
video_standard: ntsc
cpu:
  type: z80a
  clock_mhz: 3.579545
  m1_wait_states: 1 # MSX inserts 1 wait per M1 (opcode fetch); omit for pure Z80

slots:
  primary:
    0:
      content:
        - rom:
            file: cbios_main_msx2.rom
            size_kb: 32
            pages: [0, 1]
            sha1: null
        - rom:
            file: cbios_logo_msx2.rom
            size_kb: 16
            pages: [2]
            sha1: null
    1: { type: cartridge }
    2: { type: cartridge }
    3:
      expanded: true
      secondary:
        0:
          content:
            - rom:
                file: cbios_sub.rom
                size_kb: 32
                pages: [0, 1]
                sha1: null
        2:
          type: ram
          size_kb: 128
          mapper: standard

builtin_devices:
  - ref: ppi8255
  - ref: vdp_v9938
    overrides: { vram_kb: 128 }
  - ref: psg_ay8910
  - ref: rtc_rp5c01
  - ref: memory_mapper_standard
```

Key fields:

| Field                      | Description                                                                                                                                                                                                                                                                                         |
| -------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `generation`               | `msx1` or `msx2`. Sets the VDP class and the memory model                                                                                                                                                                                                                                           |
| `cpu.clock_mhz`            | Z80A clock frequency (3.579545 MHz for NTSC MSX). Documentation only: the loader does not read it                                                                                                                                                                                                   |
| `cpu.m1_wait_states`       | Extra T-states per M1/opcode fetch (optional, default 0 = pure Z80). MSX machines use `1`                                                                                                                                                                                                           |
| `slots.primary.N`          | Primary slot N: `{type: cartridge}`, `{type: ram, ...}`, or inline ROM `content`                                                                                                                                                                                                                    |
| `slots.primary.N.expanded` | Set `true` to expand into 4 secondary slots                                                                                                                                                                                                                                                         |
| `builtin_devices`          | Devices wired directly (not slot-based): VDP, PSG, PPI, RTC, RAM mapper                                                                                                                                                                                                                             |
| `overrides`                | Per-machine device settings. The loader reads only `keyboard_type` and `control_read` for `ppi8255`, `form` for `printer_port` and `mapper_io`, `read_back` for `psg_ay8910` and `rtc_rp5c01`, and `pin67_read`, `keyboard_layout` and `volume_db` for `psg_ay8910`. It accepts and ignores other keys (e.g. `vram_kb: 128` for V9938) |
| `audio`                    | Optional audio levels: `cartridge_gain_db`, the cartridge sound level against the PSG (-12 to +12 dB, default 0), and `lowpass_hz`, the cutoff of the output low-pass filter (1000 to 20000 Hz, default 20000). See [Audio output filter](#audio-output-filter) |
| `sha1`                     | Documentation only: the expected SHA1 of the dump. The loader does not compare it with the file, whether it is `null` or a hash. The core checks the SHA1 that the emulator calculates from the bytes it read                                                                                       |

To use a custom machine definition, add a new YAML file to `config/machines/` and pass its `id` to `--machine`. At load time, the emulator skips device entries with `implemented: false` in their device YAML and shows a warning.

You edit the YAML files. They keep the comments that record why each machine has its wiring. At startup, the emulator resolves the chosen machine, its devices, the cartridges with their mappers and the extensions into one MachineConfig document. The document is canonical JSON (RFC 8785), with the layout that [`msx/machine_config.schema.json`](msx/machine_config.schema.json) defines. The emulator core builds the machine from that document and the ROM images that it names by SHA1, never from the YAML. Another implementation of the core can take the same document. A save state records the document's SHA-256.

---

## Running tests

The test suite has 6000 tests and covers all major components. It includes unit tests for individual opcodes and hardware registers, and integration tests that connect multiple components. It also includes scenario-level tests, with conditions that come directly from the component specs.

The tests need the C-BIOS ROMs in `roms/cbios/` (see [BIOS setup](QUICK_START.md#bios-setup)). Without them, some tests fail. A test that needs a real machine ROM or a file in `tests/media/` skips when the file is absent. [`tools/README_tools.md`](tools/README_tools.md#golden_statepy) gives the source of each `tests/media/` file.

```bash
# Install the development dependencies (pytest, ruff, mypy)
pip install -r requirements-dev.txt

# Run all tests
python -m pytest

# Verbose output
python -m pytest -v

# Run tests matching a keyword
python -m pytest -k "psg"
```

---

## Continuous integration

Two CI workflows run ruff and mypy on Python 3.10, then pytest. After pytest, both run the golden test cases again on PyPy 3.10. A new push to a branch cancels the run that is still in progress for that branch. The downloaded C-BIOS and golden test media are cached, keyed by their SHA-256 values.

- **Gitea, on a private server**: this is the only CI that runs every test.
  - It runs pytest on Python 3.10. It uses the ROMs that the author dumped from their own HB-10 and HB-F1XD machines and HBI-J1 and FM-PAC cartridges.
  - A report job lists the functions of complexity C or worse (radon) and possibly unused code (vulture). It never fails the run.
  - On a branch other than main, the test job also runs pytest with coverage on Python 3.12 and reports the coverage of the lines that the branch changes from main (diff-cover). This report never fails the run either.
  - A nightly workflow runs the Z80 instruction exercisers (zexdoc, zexall, z80test) and all the SingleStepTests/z80 cases on the bare CPU core with PyPy (see [tools/README_tools.md](tools/README_tools.md)).
  - A nightly benchmark workflow runs the benchmark on a Raspberry Pi 5 runner and mails the results.
- **GitHub** (`.github/workflows/tests.yaml`): it runs pytest on Python 3.10, 3.12 and 3.13. It uses only C-BIOS 0.29a and the open-licensed golden test media that [tools/README_tools.md](tools/README_tools.md) lists. The licenses do not allow an upload of the HB-10, HB-F1XD, HBI-J1 and FM-PAC ROMs, so the tests that need them skip on GitHub. These include the tape and disk golden test cases.

---

## Project layout

```
py-msx-emulator/
├── .github/workflows/     # GitHub CI (see Continuous integration)
├── __main__.py            # CLI entry point (python .)
├── frontend/
│   ├── audio_filter.py    # Analog-style output low-pass (OnePoleLowPass)
│   ├── frame_timer.py     # Frame pacing (60 fps NTSC / 50 fps PAL) + FPS measurement
│   ├── sdl2_frontend.py   # SDL2 window, audio queueing, event loop
│   ├── sdl2_joystick.py   # Physical joystick manager (SDL2)
│   └── sdl2_keyboard.py   # Host keyboard to MSX matrix / keyboard joystick (SDL2)
├── host/                  # Host services: files, configuration, debugging surfaces
│   ├── machine_config.py  # YAML machine configuration + ROM/SRAM/disk file loading
│   ├── romdb.py           # SHA1-based ROM title/mapper database
│   ├── app_config.py      # py_emulator.yaml startup defaults
│   ├── media.py           # SRAM and disk image files (save changed media, disk swap)
│   ├── cas_image.py       # CAS tape file -> 1200-baud tape signal (edge list) and block list
│   ├── tape.py            # The mounted tape file and its blocks (CLI, debugger, RPC)
│   ├── input_state.py     # Input builder: keyboard/gamepad/mouse/RPC input -> per-frame InputFrame
│   ├── printer_output.py  # --printer-log: writes the printed bytes to a file
│   ├── state_files.py     # Save-state files (names, PNG, latest.* links)
│   ├── screenshot.py      # RGB24→PNG writer (screenshots + save-state images)
│   ├── rpc_server.py      # Unix-socket JSON-RPC control server (--rpc)
│   ├── trace.py           # VDP and mapper trace text from the core's trace events
│   ├── debug_log.py       # --debug log text (CPU/I/O trace, hangs) from the trace events
│   ├── key_names.py       # MSX key names (RPC key input, frontend hotkeys)
│   ├── watch.py           # Watchpoint access-kind text (r, w, rw)
│   └── debugger/          # Interactive REPL (prompt, disassembler)
├── include/
│   └── msx_core.h         # C header of the core API, for a native core (declarations only)
├── msx/                   # Core emulator package (no file I/O, no host clock)
│   ├── cpu/               # Z80 CPU (registers, flags, opcodes)
│   ├── vdp/               # VDP (TMS9918A + V9938 core, renderers)
│   ├── fdc/               # Floppy (disk image, drive, WD2793/TC8566AF, interface)
│   ├── boundary.py        # Values passed across the core boundary (config, frame output)
│   ├── core_api.py        # CoreApi: the operations host code may use on a machine
│   ├── machine.py         # Component wiring, frame loop (step_frame)
│   ├── machine_spec.py    # Machine description layer: the resolved machine model
│   ├── machine_config.py  # Description layer: MachineConfig document (canonical JSON), encode and parse
│   ├── machine_config.schema.json # JSON Schema of the MachineConfig document
│   ├── machine_loader.py  # Builds a machine from a MachineConfig
│   ├── canonical_json.py  # Canonical JSON writer and strict reader (documents, snapshots)
│   ├── memory.py          # Slot-based memory bus
│   ├── mapper.py          # Cartridge mappers (Flat, ASCII8/16, Konami, SCC, Halnote, ...)
│   ├── kanji.py           # JIS Kanji font ROM I/O device
│   ├── ram_mapper.py      # MSX2 RAM mapper (16 KB segments)
│   ├── rtc.py             # RP5C01 real-time clock
│   ├── s1985.py           # S1985 switched I/O (backup RAM, ports 0x40-0x47)
│   ├── clock.py           # Shared emulated-time record (cycle, frame, instruction address)
│   ├── sram.py            # Battery-backed SRAM value and its persisted shape
│   ├── psg.py             # AY-3-8910 PSG + audio synthesis (sub-frame software PCM)
│   ├── audio_mixer.py     # Per-frame audio mix (run by Machine.run_frame)
│   ├── dac.py             # Write-driven DAC channel (Majutsushi DAC, key click)
│   ├── scc.py             # Konami SCC wavetable synthesiser
│   ├── fmpac.py           # FM-PAC cartridge (banked ROM, SRAM, OPLL routing)
│   ├── opll.py            # YM2413 (OPLL) FM sound chip
│   ├── ppi.py             # i8255 PPI (slot register, keyboard, key click)
│   ├── printer.py         # Parallel printer port
│   ├── cassette.py        # Cassette port: plays the tape signal, motor, position
│   ├── io.py              # I/O bus (port dispatch)
│   ├── input.py           # Per-frame input value (InputFrame) + the lines the PPI/PSG read
│   ├── mouse.py           # MSX mouse protocol state machine (pin-8-clocked nibbles)
│   ├── screenshot.py      # Current-frame RGB24 capture
│   ├── trace.py           # Trace buffer (VDP and mapper trace, debug log events, hang history)
│   ├── snapshot.schema.json # JSON Schema of the save-state layout
│   ├── snapshot_schema.py # Checks shared by the save-state parsers
│   └── state.py           # Machine state snapshot (canonical JSON)
├── config/
│   ├── devices/           # Device YAML definitions (VDP, PSG, PPI, RTC, ...)
│   └── machines/          # Machine YAML definitions (cbios_msx1_jp, cbios_msx2_jp, ...)
├── tools/                 # Disk image tools (dskftp, dskblank, dskdd), tape WAV tools (bas2wav, wav2cas), RPC client, MCP server, Z80 test runners (see tools/README_tools.md)
├── docs/                  # Internals and porting guide, extensions, debugger, socket RPC / MCP
├── assets/                # Benchmark history charts used by this README
├── roms/
│   └── cbios/             # C-BIOS ROM files (not in version control)
├── saves/                 # Save states and screenshots (created at runtime)
├── allium/                # Allium behaviour specs, verifying spec/implementation alignment (not published yet)
├── openspec/
│   └── specs/             # Component specifications (not published yet)
├── tests/                 # Test suite (6000 tests)
├── py_emulator.example.yaml # Annotated example of the optional config file
├── QUICK_START.md         # Requirements, installation, BIOS setup
├── CHANGELOG.md           # Version history
├── requirements.txt       # Runtime dependencies
├── requirements-dev.txt   # Development dependencies
└── pyproject.toml         # Project metadata and tool configuration
```

---

## Contributing

Issues and pull requests are welcome. Contributors do not need to write specs, because the specs (`openspec/`, `allium/`) are not published yet and development is currently AI-assisted. The author reviews each issue or pull request and then updates the OpenSpec specification and the Allium contracts to match.

### Coding conventions

- **Pure Python only**: no C extensions, no Cython, and no ctypes beyond the ctypes use in the SDL2 frontend
- **Python 3.10+**: dataclasses and modern type annotation syntax. Keep the core easy to port to Rust/C/JS: explicit `for` loops, no walrus operator, no complex comprehensions or generators
- **Type hints everywhere**: mypy checks `msx/`, `host/`, `frontend/` and `tools/` in strict mode. `tests/` is exempt
- **Linting**: ruff with `line-length = 99`. Run `python -m ruff check .` before you commit
- **Comments only for the non-obvious**: do not add comments that restate the code

### Issues and pull requests

There is no CONTRIBUTING.md at present. Before you submit a PR with significant changes, open a [GitHub issue](https://github.com/SangatsuUsagi/py-msx-emulator/issues) to discuss them. Bug reports for ROMs other than the listed target titles are welcome. Compatibility fixes for them are best-effort.

---

## Acknowledgements

- **[openMSX](https://openmsx.org/)**: the ROM identification data refers to openMSX softwaredb.xml (https://github.com/openMSX/openMSX), but this project compiled all entries independently as factual data. The license of openMSX is the GNU GPL v2.
- **[emu2413](https://github.com/digital-sound-antiques/emu2413)** by Mitsutaka Okazaki: the YM2413 (OPLL) chip in `msx/opll.py` is a Python port of emu2413 v1.5.9. The license of emu2413 is MIT.
- **[C-BIOS](https://cbios.sourceforge.net/)**: a free MSX BIOS replacement. The project uses it for testing and recommends it.

---

## License

MIT. See [LICENSE](LICENSE).

---

## History

Full version history: [CHANGELOG.md](CHANGELOG.md).
