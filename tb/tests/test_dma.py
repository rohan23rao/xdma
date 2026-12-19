"""The DMA engine, tested through nic_top because it needs rings and a memory
to talk to: burst splitting at 4 KB, the outstanding limit, completion after
data, completion entries sharing bursts, a slow slave on every channel, and
the beat counts per packet."""

import random
from collections import deque

import cocotb
import pytest

from models.golden import FlowEntry
from models.host import Q_DESC_HEAD, REG_AXI_LIMIT, qreg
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


DESC_FIFO = 16      # nic_pkg::DEF_DESC_FIFO_DEPTH


async def check_desc_reads(tb):
    """Reads are descriptors only, two beats each. A queue has read every
    descriptor it used and at most a FIFO's worth more, never past the tail."""
    heads = 0
    for q, hq in tb.host.queues.items():
        head = await tb.reg_read(qreg(q, Q_DESC_HEAD))
        ahead = (head - hq.received) & 0xFFFF
        assert ahead <= DESC_FIFO, f"q{q}: {ahead} descriptors read ahead"
        assert ((hq.desc_tail - head) & 0xFFFF) < 0x8000, f"q{q}: read past the tail"
        heads += head
    assert heads < 0x10000 and tb.mem.stats["r"] == 2 * heads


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
    await check_desc_reads(tb)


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
    """With a slave that delays responses and packets close enough together
    to overlap in the DMA, no completion address is issued while a data burst
    into that packet's buffer still waits for its B."""
    tb = await bring_up(dut, rx_kw=dict(gap=20),
                        mem_kw=dict(latency=30, jitter=120, p_awready=0.5, p_wready=0.6,
                                    p_bvalid=0.4, p_rvalid=0.5, p_arready=0.5,
                                    strict_aw=True),
                        cfg=dict(max_outstanding=8))
    open_data = deque()        # (addr, bytes) of data bursts with no B yet, in AW order
    snaps = {}                 # completion slot address -> open bursts when it was issued
    state = dict(cpl=0, overlapped=0, batched=0)
    tb.mem.keep_log = True
    done = [0]

    def watch_b():
        # the log grows by one entry per B issued; one ID answers in order
        while done[0] < len(tb.mem.log):
            e = tb.mem.log[done[0]]
            done[0] += 1
            if e[0] == "b" and e[2] == 0:
                open_data.popleft()

    def on_aw(addr, n, bid):
        watch_b()
        if bid == 0:
            open_data.append((addr, 8 * n))
        else:
            # one burst can carry several entries, two beats each
            assert n % 2 == 0
            for i in range(n // 2):
                snaps.setdefault(addr + 16 * i, deque()).append(list(open_data))
                state["cpl"] += 1
                state["overlapped"] += bool(open_data)
            state["batched"] += n > 2
    tb.mem.on_aw = on_aw
    tb.hooks.append(watch_b)

    def on_completion(q, v, e):
        hq = tb.host.queues[q]
        still_open = snaps[hq.cpl_base + 16 * e["slot"]].popleft()
        lo, hi = e["buf_addr"], e["buf_addr"] + max(e["len"], 1)
        for addr, nbytes in still_open:
            assert addr + nbytes <= lo or addr >= hi, \
                f"q{q}: completion for buffer {lo:#x} issued with data burst {addr:#x} open"
    tb.host.on_completion = on_completion

    await send_random(tb, 400, seed=33, weights=dict(giant=0))
    await tb.finish(timeout=900000, expect_no_drops=False)
    assert state["cpl"] == tb.host.queues[0].received + tb.host.queues[1].received
    assert state["cpl"] > 100
    # the test is only worth something if packets did overlap
    assert state["overlapped"] > 20, state


@cocotb.test()
async def test_completions_share_bursts(dut):
    """Small packets at wire rate with slow memory and the default limit on
    open bursts: completion entries pile up behind the limit and neighbours
    in the ring go out in one burst. The ring is 32 entries and starts four
    entries before a 4 KB boundary, so shared bursts meet both the boundary
    and the wrap. No burst is longer than 16 beats, none crosses the
    boundary (the memory model fails those), and every entry still arrives
    once, after its data."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=3),
                        mem_kw=dict(latency=60, jitter=8),
                        queues={0: {}, 1: dict(base=0x2_0000_0FC0, ring_log2=5)})
    hq = tb.host.queues[1]
    bursts = []

    def on_aw(addr, n, bid):
        if bid != 0:
            bursts.append((addr, n))
    tb.mem.on_aw = on_aw

    rng = random.Random(36)
    for _ in range(700):
        tb.send(frame(rng, 18))
    await tb.finish(timeout=900000, expect_no_drops=False)

    assert hq.received > 150
    assert all(n % 2 == 0 and 2 <= n <= 16 for _, n in bursts), bursts
    assert sum(n // 2 for _, n in bursts) == hq.received
    shared = [b for b in bursts if b[1] > 2]
    assert len(shared) > 20, f"{len(shared)} shared bursts of {len(bursts)}"
    # the boundary and the wrap both cut a shared burst
    page = (hq.cpl_base | 0xFFF) + 1
    ends_at_page = sum(1 for a, n in shared if a + 8 * n == page)
    starts_at_page = sum(1 for a, n in bursts if a == page)
    assert ends_at_page > 0 and starts_at_page > 0, (ends_at_page, starts_at_page)
    last_slot = hq.cpl_base + 16 * 31
    assert any(a <= last_slot < a + 8 * n and n > 2 for a, n in bursts), \
        "no shared burst reached the end of the ring"


@cocotb.test()
async def test_completions_fill_a_burst(dut):
    """Fifteen bursts open and a slave that is slow to take addresses but
    answers in clumps: entries become ready faster than anything can be
    launched, so a shared burst fills to its 16 beats and the next entry has
    to start a new one. The memory model fails a burst of more than 16."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=3),
                        mem_kw=dict(latency=150, jitter=4, p_awready=0.05),
                        cfg=dict(max_outstanding=15))
    bursts = []

    def on_aw(addr, n, bid):
        if bid != 0:
            bursts.append(n)
    tb.mem.on_aw = on_aw

    rng = random.Random(38)
    for _ in range(600):
        tb.send(frame(rng, 18))
    await tb.finish(timeout=900000, expect_no_drops=False)
    assert sum(n // 2 for n in bursts) == tb.host.queues[1].received
    assert max(bursts) == 16, sorted(set(bursts))
    assert bursts.count(16) > 3, bursts.count(16)


@cocotb.test()
async def test_lone_completion_not_starved(dut):
    """One packet for queue 0 in the middle of queue 1 traffic that keeps
    every write slot busy. Data bursts go ahead of a waiting completion
    burst, but only eight of them: the lone packet's completion must not
    wait for the other queue to go quiet."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=3),
                        mem_kw=dict(latency=60, jitter=8))
    rng = random.Random(37)
    # early, while the packet buffer still has room for it
    for _ in range(10):
        tb.send(frame(rng, 18))
    lone = tb.send(frame(rng, 18, q=0))
    for _ in range(900):
        last = tb.send(frame(rng, 18))
    await tb.finish(timeout=900000, expect_no_drops=False)
    assert tb.host.queues[0].received == 1, "the lone packet was dropped"
    assert lone.t_out < last.t_last, "queue 1 went quiet before the lone completion"
    waited = lone.t_out - lone.t_last
    assert waited < 1000, f"the lone completion waited {waited} cycles"
    dut._log.info("lone completion after %d cycles", waited)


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
    """Bus cost of one packet: ceil(len / 8) data beats and 2 completion
    beats. Descriptors are read ahead, 2 beats each, whether or not a packet
    has used them yet. Nothing else touches the bus."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED))
    rng = random.Random(36)
    for n in (18, 19, 25, 26, 27, 100, 1472):
        before_w = tb.mem.stats["w"]
        f = frame(rng, n)
        tb.send(f)
        await tb.drain()
        assert tb.mem.stats["w"] - before_w == beats(len(f)) + 2, f"{len(f)} byte frame"
    await tb.finish()
    await check_desc_reads(tb)


@pytest.mark.system
def test_dma():
    run(toplevel="nic_top", test_module="test_dma", sources=all_rtl())
