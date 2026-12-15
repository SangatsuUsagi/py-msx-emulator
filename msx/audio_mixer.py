"""Per-frame audio mix: PSG plus the optional sources, summed and clamped.

The cartridge sources (SCC, Majutsushi DAC, OPLL) reach the mix through the
cartridge sound pin, so their sum is weighted by the machine's cartridge
sound gain (Q8, 256 = unity) before the PSG and the key click are added.

Machine.run_frame() calls mix_frame() once per frame, with or without a
frontend, so every sound chip advances the same way headless and under SDL2.
A frontend reads the result with take(). The output low-pass filter is the
frontend's (frontend/audio_filter.py): the core hands off the unfiltered mix.
"""
from __future__ import annotations

import sys
from array import array
from typing import TYPE_CHECKING

from msx.machine_spec import CARTRIDGE_GAIN_UNITY

if TYPE_CHECKING:
    from msx.dac import EventDac
    from msx.mapper import MajutsushiMapper
    from msx.opll import Opll
    from msx.psg import PSG
    from msx.scc import SCC

_S16_MAX: int = 32767
_S16_MIN: int = -32768
# Every source and the mixed output are little-endian; array("h") is native.
_SWAP_BYTES: bool = sys.byteorder == "big"


class AudioMixer:
    """Mixes one frame of every present source and holds it until taken.

    Only the latest frame is held: a frame that nobody took is replaced by the
    next one, so memory stays bounded on a headless run.
    """

    def __init__(self, cartridge_gain: int = CARTRIDGE_GAIN_UNITY) -> None:
        self._pending = b""
        self._cartridge_gain = cartridge_gain

    def mix_frame(
        self,
        n: int,
        frame_start: int,
        frame_end: int,
        psg: PSG,
        scc: SCC | None,
        dac: MajutsushiMapper | None,
        click: EventDac | None,
        opll: Opll | None,
    ) -> None:
        """Mix n samples of every present source and hold the result.

        frame_start/frame_end are the frame's cycle window for the
        cycle-stamped sources (PSG, SCC, DAC, key click). A DAC or key click that
        is silent for the frame returns None and adds nothing, so an idle
        machine keeps the PSG-only path.
        """
        psg_buf = psg.generate_samples(n, frame_start, frame_end)
        main_bufs = []
        cart_bufs = []
        if scc is not None:
            cart_bufs.append(scc.generate_samples(n, frame_start, frame_end))
        if dac is not None:
            dac_buf = dac.generate_samples(n, frame_start, frame_end)
            if dac_buf is not None:
                cart_bufs.append(dac_buf)
        if click is not None:
            click_buf = click.generate_samples(n, frame_start, frame_end)
            if click_buf is not None:
                main_bufs.append(click_buf)
        if opll is not None:
            cart_bufs.append(opll.generate_samples(n))
        if not main_bufs and not cart_bufs:
            self._pending = bytes(psg_buf)
            return
        self._pending = _sum_and_clamp(n, psg_buf, main_bufs, cart_bufs, self._cartridge_gain)

    def take(self) -> bytes:
        """Return the held frame and clear it; b"" when nothing is held."""
        pcm = self._pending
        self._pending = b""
        return pcm

    def reset(self) -> None:
        """Drop any untaken frame."""
        self._pending = b""


def _decode(buf: bytes | bytearray) -> array[int]:
    """A little-endian signed 16-bit buffer as a native array("h")."""
    arr = array("h")
    arr.frombytes(buf)
    if _SWAP_BYTES:
        arr.byteswap()
    return arr


def _sum_and_clamp(
    n: int,
    psg_buf: bytes | bytearray,
    main_bufs: list[bytearray],
    cart_bufs: list[bytearray],
    cart_gain: int,
) -> bytes:
    """Sum the buffers sample by sample and clamp to signed 16-bit:
    PSG + main sources + (cartridge sum * cart_gain) >> 8.

    Each buffer is batch-decoded with array("h") (one C call per buffer)
    instead of a per-sample struct.unpack_from. Sums are taken in Python ints
    so the clamp applies to the full mix. array("h") is native byte order,
    so a big-endian host swaps each buffer in and the result out.
    """
    # PORT-NOTE: benchmarked the per-sample clamp loop below (timeit, 735
    #   samples/frame, 1-2 extra channels) against min()/max() clamping and a
    #   zip()+sum() rewrite -- the if/elif clamp here is already at or near
    #   the fastest of the three, and the whole loop costs ~40-55us/frame
    #   against a 16.6ms (60fps) budget either way. Not worth restructuring
    #   pre-port; a native port's per-sample loop is trivially fast regardless
    #   of which of these shapes it's translated from.
    psg_arr = _decode(psg_buf)
    if not main_bufs and len(cart_bufs) == 1:
        return _mix_one_cartridge(n, psg_arr, _decode(cart_bufs[0]), cart_gain)
    main_arrs = []
    for buf in main_bufs:
        main_arrs.append(_decode(buf))
    cart_arrs = []
    for buf in cart_bufs:
        cart_arrs.append(_decode(buf))
    out_arr = array("h", bytes(2 * n))
    for i in range(n):
        total = psg_arr[i]
        for chan_arr in main_arrs:
            total += chan_arr[i]
        if cart_arrs:
            cart = 0
            for chan_arr in cart_arrs:
                cart += chan_arr[i]
            # PORT-NOTE: `>>` of a negative product floors (arithmetic shift).
            total += (cart * cart_gain) >> 8
        if total > _S16_MAX:
            total = _S16_MAX
        elif total < _S16_MIN:
            total = _S16_MIN
        out_arr[i] = total
    if _SWAP_BYTES:
        out_arr.byteswap()
    return out_arr.tobytes()


def _mix_one_cartridge(
    n: int, psg_arr: array[int], cart_arr: array[int], cart_gain: int
) -> bytes:
    """_sum_and_clamp for the usual frame, PSG plus one cartridge source and
    no key click, with the gain test out of the sample loop: at unity gain
    (cart * 256) >> 8 is cart, so the multiply is skipped."""
    out_arr = array("h", bytes(2 * n))
    if cart_gain == CARTRIDGE_GAIN_UNITY:
        for i in range(n):
            total = psg_arr[i] + cart_arr[i]
            if total > _S16_MAX:
                total = _S16_MAX
            elif total < _S16_MIN:
                total = _S16_MIN
            out_arr[i] = total
    else:
        for i in range(n):
            # PORT-NOTE: `>>` of a negative product floors (arithmetic shift).
            total = psg_arr[i] + ((cart_arr[i] * cart_gain) >> 8)
            if total > _S16_MAX:
                total = _S16_MAX
            elif total < _S16_MIN:
                total = _S16_MIN
            out_arr[i] = total
    if _SWAP_BYTES:
        out_arr.byteswap()
    return out_arr.tobytes()
