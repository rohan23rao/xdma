"""realigner: every start lane against every length from 1 to 64 bytes, then
random packets back to back."""

import random

import cocotb
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge

from runner import rtl, run
from tbutil import u


async def start(dut):
    dut.rst_n.value = 0
    dut.in_valid_i.value = 0
    dut.in_data_i.value = 0
    dut.in_first_i.value = 0
    dut.in_last_i.value = 0
    dut.in_off_i.value = 0
    dut.in_cnt_i.value = 0
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for _ in range(3):
        await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)


def beats_of(payload: bytes, off: int, rng):
    """Input beats for a payload whose first byte sits in lane `off`: the
    lanes before it, and after the end, carry junk."""
    beats = []
    pos = 0
    first = True
    while pos < len(payload):
        lo = off if first else 0
        cnt = min(8 - lo, len(payload) - pos)
        lanes = bytearray(rng.randbytes(8))
        lanes[lo:lo + cnt] = payload[pos:pos + cnt]
        pos += cnt
        beats.append((int.from_bytes(lanes, "little"), first, pos == len(payload), lo, cnt))
        first = False
    return beats


class Collector:
    def __init__(self, dut):
        self.dut = dut
        self.packets = []
        self.beat_counts = []
        self.cur = bytearray()
        self.beats = 0

    def sample(self):
        d = self.dut
        if not u(d.out_valid_o):
            return
        keep = u(d.out_keep_o)
        n = bin(keep).count("1")
        assert keep == (1 << n) - 1 and n > 0, f"keep {keep:#x}"
        assert u(d.out_first_o) == (self.beats == 0), "out_first on the wrong beat"
        last = u(d.out_last_o)
        assert last or n == 8, "partial beat before the last"
        data = u(d.out_data_o).to_bytes(8, "little")
        assert data[n:] == bytes(8 - n), "bytes beyond tkeep are not zero"
        self.cur += data[:n]
        self.beats += 1
        if last:
            self.packets.append(bytes(self.cur))
            self.beat_counts.append(self.beats)
            self.cur = bytearray()
            self.beats = 0


async def drive(dut, col, payload, off, rng, p_idle=0.0):
    """Send one packet. Returns True if its last beat leaves a flush behind."""
    rc = 0
    flush = False
    for data, first, last, lo, cnt in beats_of(payload, off, rng):
        while p_idle and rng.random() < p_idle:
            dut.in_valid_i.value = 0
            await FallingEdge(dut.clk)
            col.sample()
        dut.in_valid_i.value = 1
        dut.in_data_i.value = data
        dut.in_first_i.value = int(first)
        dut.in_last_i.value = int(last)
        dut.in_off_i.value = lo if first else rng.randrange(8)
        dut.in_cnt_i.value = cnt
        await FallingEdge(dut.clk)
        col.sample()
        tot = (0 if first else rc) + cnt
        flush = last and tot > 8
        rc = tot - 8 if tot >= 8 else tot
    dut.in_valid_i.value = 0
    return flush


@cocotb.test()
async def test_every_offset_and_length(dut):
    """Offsets 0-7 x lengths 1-64: bytes, tkeep, first and last all right."""
    await start(dut)
    rng = random.Random(30)
    col = Collector(dut)
    sent = []
    for off in range(8):
        for n in range(1, 65):
            payload = rng.randbytes(n)
            sent.append(payload)
            await drive(dut, col, payload, off, rng)
            for _ in range(2):
                await FallingEdge(dut.clk)
                col.sample()
    assert len(col.packets) == len(sent)
    for i, (a, b) in enumerate(zip(col.packets, sent)):
        assert a == b, f"packet {i} (offset {i // 64}, length {i % 64 + 1}): {a.hex()} != {b.hex()}"


@cocotb.test()
async def test_output_beat_count(dut):
    """A payload of n bytes leaves in ceil(n / 8) beats, never more."""
    await start(dut)
    rng = random.Random(31)
    col = Collector(dut)
    lengths = []
    for off in range(8):
        for n in (1, 8, 9, 16, 17, 63, 64, 100):
            lengths.append(n)
            await drive(dut, col, rng.randbytes(n), off, rng)
            for _ in range(3):
                await FallingEdge(dut.clk)
                col.sample()
    assert col.beat_counts == [(n + 7) // 8 for n in lengths]


@cocotb.test()
async def test_back_to_back_random(dut):
    """Random packets with the smallest legal spacing and idle cycles inside."""
    await start(dut)
    rng = random.Random(32)
    col = Collector(dut)
    sent = []
    for _ in range(3000):
        payload = rng.randbytes(rng.choice((1, 2, 7, 8, 9, 15, 16, 17, rng.randrange(1, 200))))
        sent.append(payload)
        flush = await drive(dut, col, payload, rng.randrange(8), rng,
                            p_idle=rng.choice((0.0, 0.0, 0.3)))
        if flush:
            # the contract: one free cycle after a last beat that leaves bytes behind
            await FallingEdge(dut.clk)
            col.sample()
    for _ in range(3):
        await FallingEdge(dut.clk)
        col.sample()
    assert col.packets == sent


@pytest.mark.unit
def test_realigner():
    run(toplevel="realigner", test_module="test_unit_realigner", sources=rtl("rx/realigner"))
