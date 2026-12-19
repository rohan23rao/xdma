"""Unit tests for rtl/common/sram_1r1w.sv port contract: one-cycle read
latency, rdata_o holds while re_i is low, a read and a write to different
addresses in the same cycle both work."""

import random

import cocotb
import pytest
from cocotb.clock import Clock

from runner import lib, run
from tbutil import step, u

WIDTH = 32
DEPTH = 64


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.we_i.value = 0
    dut.re_i.value = 0
    dut.waddr_i.value = 0
    dut.raddr_i.value = 0
    dut.wdata_i.value = 0
    await step(dut)


async def cycle(dut, wr=None, rd=None):
    """One clock with an optional write (addr, data) and an optional read
    address. Returns rdata_o as it is after the edge."""
    dut.we_i.value = wr is not None
    dut.re_i.value = rd is not None
    if wr is not None:
        dut.waddr_i.value = wr[0]
        dut.wdata_i.value = wr[1]
    if rd is not None:
        dut.raddr_i.value = rd
    await step(dut)
    dut.we_i.value = 0
    dut.re_i.value = 0
    return u(dut.rdata_o)


@cocotb.test()
async def test_write_then_read(dut):
    """Data written is the data read back, one cycle after the read."""
    await start(dut)
    words = [(0, 0xDEADBEEF), (1, 0x00C0FFEE), (DEPTH - 1, 0xFFFFFFFF)]
    for w in words:
        await cycle(dut, wr=w)
    for addr, data in words:
        got = await cycle(dut, rd=addr)
        assert got == data, f"addr {addr}: read {got:#x}, wrote {data:#x}"


@cocotb.test()
async def test_rdata_holds(dut):
    """rdata_o keeps the last word read across idle cycles and writes."""
    await start(dut)
    await cycle(dut, wr=(5, 0x11111111))
    assert await cycle(dut, rd=5) == 0x11111111
    for k in range(4):
        assert await cycle(dut) == 0x11111111
        assert await cycle(dut, wr=(5, 0x22222222 + k)) == 0x11111111
    assert await cycle(dut, rd=5) == 0x22222222 + 3


@cocotb.test()
async def test_read_and_write_same_cycle(dut):
    """Both ports in one cycle, different addresses: the write lands and the
    read returns the old content of its own address."""
    await start(dut)
    await cycle(dut, wr=(10, 0xAAAA0000))
    await cycle(dut, wr=(11, 0xBBBB0000))
    assert await cycle(dut, wr=(10, 0xAAAA0001), rd=11) == 0xBBBB0000
    assert await cycle(dut, wr=(11, 0xBBBB0001), rd=10) == 0xAAAA0001
    assert await cycle(dut, rd=11) == 0xBBBB0001


@cocotb.test()
async def test_random(dut):
    """Random reads and writes on both ports against a dictionary."""
    await start(dut)
    rng = random.Random(7)
    model = {}
    expect = None
    for _ in range(4000):
        wr = rd = None
        if rng.random() < 0.6:
            wr = (rng.randrange(DEPTH), rng.getrandbits(WIDTH))
        if model and rng.random() < 0.6:
            rd = rng.choice([a for a in model if wr is None or a != wr[0]] or [None])
        if rd is not None:
            expect = model[rd]
        got = await cycle(dut, wr=wr, rd=rd)
        if wr is not None:
            model[wr[0]] = wr[1]
        if expect is not None:
            assert got == expect, f"read {got:#x}, expected {expect:#x}"
    dut._log.info("sram_1r1w: %d addresses written and verified", len(model))


@pytest.mark.unit
def test_sram_1r1w():
    run(
        toplevel="sram_1r1w",
        test_module="test_unit_sram_1r1w",
        sources=[lib("sram_1r1w")],
        parameters={"WIDTH": WIDTH, "DEPTH": DEPTH},
    )
