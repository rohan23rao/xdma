"""pkt_buffer: kept frames come out whole and in order, dropped frames leave
nothing behind, and a full buffer costs whole frames, never part of one."""

import random
from collections import deque

import cocotb
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, Timer

from runner import lib, rtl, run
from tbutil import u

WORDS = 64
META_DEPTH = 4
META_BITS = 14 + 2 + 16 + 11 + 32


def pack_beat(data, keep=0xFF, last=0, err=0, sof=0) -> int:
    """nic_pkg::beat_t."""
    return (data << 11) | (keep << 3) | (last << 2) | (err << 1) | sof


async def start(dut):
    dut.rst_n.value = 0
    for n in ("beat_valid_i", "beat_i", "commit_i", "meta_i", "meta_ready_i", "rd_ready_i"):
        getattr(dut, n).value = 0
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for _ in range(3):
        await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)


class Bench:
    """Writes frames, reads the output stream, and keeps a model of both."""

    def __init__(self, dut, rng):
        self.dut = dut
        self.rng = rng
        self.kept = deque()        # (meta, words) the buffer accepted
        self.read = []
        self.cur = []
        self.drops = 0
        self.p_rd = 1.0
        self.metas = []

    def sample_read(self):
        """Called after a falling edge: pick ready for the coming edge and
        record what that edge will transfer."""
        d = self.dut
        rd = int(self.rng.random() < self.p_rd)
        mr = int(self.rng.random() < self.p_rd)
        d.rd_ready_i.value = rd
        d.meta_ready_i.value = mr
        if rd and u(d.rd_valid_o):
            self.cur.append(u(d.rd_data_o))
            if u(d.rd_last_o):
                self.read.append(self.cur)
                self.cur = []
        if mr and u(d.meta_valid_o):
            self.metas.append(u(d.meta_o))

    async def step(self):
        await FallingEdge(self.dut.clk)
        self.sample_read()

    async def write(self, words, commit, meta, p_idle=0.0):
        d = self.dut
        dropped = False
        for i, w in enumerate(words):
            while p_idle and self.rng.random() < p_idle:
                d.beat_valid_i.value = 0
                await self.step()
            last = i == len(words) - 1
            d.beat_valid_i.value = 1
            d.beat_i.value = pack_beat(w, last=int(last), sof=int(i == 0))
            d.commit_i.value = int(commit and last)
            d.meta_i.value = meta if last else 0
            if last:
                # drop_full is combinational with the last beat: read it
                # before the edge that takes the beat
                await Timer(1, unit="ns")
                dropped = bool(u(d.drop_full_stb_o))
            await FallingEdge(d.clk)
            self.sample_read()
        d.beat_valid_i.value = 0
        d.commit_i.value = 0
        if commit and not dropped:
            self.kept.append((meta, list(words)))
        if dropped:
            self.drops += 1
        return dropped

    async def drain(self, n=400):
        for _ in range(n):
            await self.step()


@cocotb.test()
async def test_commit_and_rollback(dut):
    """Kept frames are read back in order; frames not kept never appear."""
    await start(dut)
    rng = random.Random(50)
    b = Bench(dut, rng)
    for i in range(300):
        words = [rng.getrandbits(64) for _ in range(rng.randrange(1, 12))]
        dropped = await b.write(words, commit=rng.random() < 0.6,
                                meta=rng.getrandbits(META_BITS), p_idle=0.3)
        assert not dropped, "drop with room in the buffer"
        for _ in range(rng.randrange(0, 20)):
            await b.step()
    await b.drain()
    assert b.read == [w for _, w in b.kept]
    assert b.metas == [m for m, _ in b.kept]
    assert u(dut.level_o) == 0


@cocotb.test()
async def test_full_drops_whole_frames(dut):
    """With the reader stopped the buffer fills; frames that do not fit are
    dropped whole and counted, and what was kept is intact."""
    await start(dut)
    rng = random.Random(51)
    b = Bench(dut, rng)
    b.p_rd = 0.0
    dut.rd_ready_i.value = 0
    dut.meta_ready_i.value = 0
    await FallingEdge(dut.clk)
    results = []
    for i in range(12):
        words = [rng.getrandbits(64) for _ in range(20)]
        results.append(await b.write(words, True, i))
        await b.step()
    # 64 words less the four the output FIFO has taken out: three frames fit
    assert results.count(False) >= 3 and results.count(True) >= 8, results
    assert u(dut.level_o) <= WORDS
    b.p_rd = 1.0
    await b.drain()
    assert b.read == [w for _, w in b.kept]
    # and the buffer works again afterwards
    assert not await b.write([1, 2, 3], True, 99)
    await b.drain(50)
    assert b.read[-1] == [1, 2, 3]


@cocotb.test()
async def test_meta_fifo_full(dut):
    """More kept frames than the metadata FIFO holds: the extra ones are dropped."""
    await start(dut)
    rng = random.Random(52)
    b = Bench(dut, rng)
    b.p_rd = 0.0
    dut.rd_ready_i.value = 0
    dut.meta_ready_i.value = 0
    await FallingEdge(dut.clk)
    results = [await b.write([i], True, i) for i in range(META_DEPTH + 3)]
    assert results == [False] * META_DEPTH + [True] * 3
    b.p_rd = 1.0
    await b.drain(100)
    assert b.read == [[i] for i in range(META_DEPTH)]


@cocotb.test()
async def test_random_with_backpressure(dut):
    """Random frames, a slow reader and a full buffer now and then: every
    kept frame is read exactly once, in order, with its metadata."""
    await start(dut)
    rng = random.Random(53)
    b = Bench(dut, rng)
    for phase in range(6):
        b.p_rd = rng.choice((0.1, 0.5, 1.0))
        for i in range(200):
            words = [rng.getrandbits(64) for _ in range(rng.randrange(1, 30))]
            await b.write(words, commit=rng.random() < 0.8,
                          meta=rng.getrandbits(META_BITS), p_idle=rng.choice((0, 0.2)))
            for _ in range(rng.randrange(0, 6)):
                await b.step()
    b.p_rd = 1.0
    await b.drain(1000)
    assert b.drops > 0, "the buffer never filled; the test did not test much"
    assert b.read == [w for _, w in b.kept]
    assert b.metas == [m for m, _ in b.kept]


@pytest.mark.unit
def test_pkt_buffer():
    run(toplevel="pkt_buffer", test_module="test_unit_pkt_buffer",
        sources=[lib("fifo"), lib("sram_1r1w")] + rtl("rx/pkt_buffer"),
        parameters={"WORDS": WORDS, "META_DEPTH": META_DEPTH})
