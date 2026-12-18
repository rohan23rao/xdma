"""The DMA engine, tested through nic_top because it needs rings and a memory
to talk to: burst splitting at 4 KB, the outstanding limit, completion after
data, a slow slave on every channel, and the beat counts per packet."""

import random
from collections import deque

import cocotb
import pytest

from models.golden import FlowEntry
from models.host import REG_AXI_LIMIT
from models.packets import ip4, udp_frame
from runner import all_rtl, run
from sysutil import bring_up, send_random

SLOW_IP = ip4("10.2.0.1")
FLOWS = [FlowEntry(dst_ip=SLOW_IP, dst_port=6000, queue=1, flow_id=0x22)]
PACED = 300


def frame(rng, n, q=1):
    return udp_frame(src_ip=rng.getrandbits(32), dst_ip=SLOW_IP if q == 1 else "10.9.9.9",
                     sport=rng.getrandbits(16), dport=6000, payload=rng.randbytes(n))


def beats(nbytes: int) -> int:
    return (nbytes + 7) // 8


@cocotb.test()
async def test_4k_split(dut):
    """Buffers at every 8-byte offset before a page boundary, frames of every
    size class: no burst crosses 4 KB (the memory model fails on one), bursts
    stop exactly at the boundary, and the data is right."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED),
                        queues={0: {}, 1: dict(post=0, ring_log2=10)})
    rng = random.Random(30)
    hq = tb.host.queues[1]
    # 512 buffers: buffer k starts 8*k bytes before a page boundary, buffer 0 on one
    hq.free = deque(0x2_4000_0000 + 0x4000 * k + ((4096 - 8 * k) % 4096)
                    for k in range(512))
    tb.host.post(1, 512)
    await tb.reg_idle()

    seen = dict(end_on_page=0, start_on_page=0, short=0, full=0)

    def on_aw(addr, n, bid):
        if bid != 0:
            return
        seen["end_on_page"] += (addr + 8 * n) % 4096 == 0
        seen["start_on_page"] += addr % 4096 == 0
        seen["short"] += n < 16
        seen["full"] += n == 16
    tb.mem.on_aw = on_aw

    total = want_end = want_start = 0
    for k in range(512):
        n = rng.choice((1, 18, 19, 26, 100, 500, 1000, 1472, rng.randrange(1, 1473)))
        f = frame(rng, n)
        total += beats(len(f))
        # descriptors are used in ring order, so frame k lands in buffer k
        to_page = 8 * k
        want_end += 0 < to_page <= 8 * beats(len(f))
        want_start += to_page < 8 * beats(len(f))
        tb.send(f)
    c = await tb.finish(timeout=600000)
    assert hq.received == 512
    assert seen["end_on_page"] == want_end and seen["start_on_page"] == want_start, \
        (seen, want_end, want_start)
    assert want_end > 50 and want_start > 50
    assert seen["full"] > 500 and seen["short"] > 500, seen
    # data beats plus two per completion
    assert c["axi_wr_beats"] == total + 2 * 512
    assert c["axi_rd_beats"] == 2 * 512


@cocotb.test()
async def test_outstanding_limit(dut):
    """The number of write bursts in flight never exceeds AXI_LIMIT and
    reaches it when a frame has that many bursts."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=1200),
                        mem_kw=dict(latency=200, jitter=0))
    rng = random.Random(31)
    for limit in (1, 2, 3, 4, 8, 15):
        await tb.drain()
        await tb.reg_write(REG_AXI_LIMIT, limit)
        tb.mem.stats["max_wr_outstanding"] = 0
        for _ in range(6):
            tb.send(frame(rng, 1472))          # 1514 bytes: 12 bursts
        await tb.drain()
        got = tb.mem.stats["max_wr_outstanding"]
        want = min(limit, 12)
        assert got == want, f"AXI_LIMIT {limit}: {got} bursts outstanding, expected {want}"
    await tb.finish(timeout=600000)


@cocotb.test()
async def test_limit_zero_is_one(dut):
    """A limit of 0 would stop the engine for good; it is treated as 1."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED), cfg=dict(max_outstanding=0))
    rng = random.Random(32)
    for _ in range(10):
        tb.send(frame(rng, 600))
    await tb.finish()
    assert tb.mem.stats["max_wr_outstanding"] == 1


@cocotb.test()
async def test_completion_after_data(dut):
    """With a slave that delays and reorders responses, no completion address
    is issued while any data burst of that packet still waits for its B."""
    tb = await bring_up(dut, rx_kw=dict(gap=900),
                        mem_kw=dict(latency=30, jitter=120, p_awready=0.5, p_wready=0.6,
                                    p_bvalid=0.4, p_rvalid=0.5, p_arready=0.5,
                                    strict_aw=True),
                        cfg=dict(max_outstanding=8))
    state = dict(data_open=0, cpl=0)

    def on_aw(addr, n, bid):
        if bid == 0:
            state["data_open"] += 1
        else:
            assert state["data_open"] == 0, \
                f"completion address {addr:#x} issued with {state['data_open']} data bursts open"
            state["cpl"] += 1
    tb.mem.on_aw = on_aw
    tb.mem.keep_log = True
    done = [0]

    def watch_b():
        # the log grows by one entry per B issued
        while done[0] < len(tb.mem.log):
            e = tb.mem.log[done[0]]
            done[0] += 1
            if e[0] == "b" and e[2] == 0:
                state["data_open"] -= 1
    tb.hooks.append(watch_b)
    await send_random(tb, 400, seed=33, weights=dict(giant=0))
    await tb.finish(timeout=900000)
    assert state["cpl"] == tb.host.queues[0].received + tb.host.queues[1].received
    assert state["cpl"] > 100


@cocotb.test()
async def test_slow_slave(dut):
    """Every AXI channel throttled, W accepted ahead of AW at times: nothing
    is lost or damaged when the traffic leaves room for it."""
    tb = await bring_up(dut, rx_kw=dict(gap=1500),
                        mem_kw=dict(latency=5, jitter=60, p_awready=0.3, p_wready=0.3,
                                    p_bvalid=0.3, p_rvalid=0.3, p_arready=0.3))
    await send_random(tb, 500, seed=34)
    await tb.finish(timeout=1500000)


@cocotb.test()
async def test_fast_slave(dut):
    """Zero-latency memory: responses arrive as early as AXI allows."""
    tb = await bring_up(dut, rx_kw=dict(gap=60), mem_kw=dict(latency=0, jitter=0))
    await send_random(tb, 800, seed=35, max_payload=400)
    await tb.finish()


@cocotb.test()
async def test_beats_per_packet(dut):
    """Bus cost of one packet: ceil(len / 8) data beats, 2 completion beats,
    2 descriptor beats. Nothing else touches the bus."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED))
    rng = random.Random(36)
    for n in (18, 19, 25, 26, 27, 100, 1472):
        before_w, before_r = tb.mem.stats["w"], tb.mem.stats["r"]
        f = frame(rng, n)
        tb.send(f)
        await tb.drain()
        assert tb.mem.stats["w"] - before_w == beats(len(f)) + 2, f"{len(f)} byte frame"
        assert tb.mem.stats["r"] - before_r == 2
    await tb.finish()


@pytest.mark.system
def test_dma():
    run(toplevel="nic_top", test_module="test_dma", sources=all_rtl())
