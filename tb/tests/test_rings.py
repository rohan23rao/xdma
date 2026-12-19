"""Ring behaviour: tiny rings and many wraps, a slow host, no descriptors
(stall and drop), a full completion ring, interrupts, truncation, and
reprogramming a queue."""

import random

import cocotb
import pytest

from models.golden import FlowEntry
from models.host import (Q_CPL_HEAD, Q_CTRL, Q_DESC_HEAD, Q_IRQ_CNT, Q_IRQ_TIMER, qreg)
from models.packets import ip4, udp_frame
from runner import all_rtl, run
from sysutil import bring_up, send_random

Q1_IP = ip4("10.2.0.1")
FLOWS = [FlowEntry(dst_ip=Q1_IP, dst_port=6000, queue=1, flow_id=0x22)]
PACED = 300


def frame(rng, q, n=None):
    n = rng.randrange(1, 400) if n is None else n
    return udp_frame(src_ip=rng.getrandbits(32), dst_ip=Q1_IP if q == 1 else "10.9.9.9",
                     sport=rng.getrandbits(16), dport=6000, payload=rng.randbytes(n))


@cocotb.test()
async def test_tiny_rings(dut):
    """Two-entry descriptor and completion rings wrap hundreds of times."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED),
                        queues={0: dict(ring_log2=1), 1: dict(ring_log2=1)})
    rng = random.Random(40)
    for _ in range(800):
        tb.send(frame(rng, rng.randrange(2)))
    await tb.finish(timeout=600000)
    for q in (0, 1):
        hq = tb.host.queues[q]
        assert hq.wraps > 150, f"q{q}: only {hq.wraps} wraps"
        assert await tb.reg_read(qreg(q, Q_CPL_HEAD)) == hq.received & 0xFFFF
        # the descriptor head counts descriptors read, and all posted ones are
        assert await tb.reg_read(qreg(q, Q_DESC_HEAD)) == hq.desc_tail & 0xFFFF
        assert hq.desc_tail == (hq.received + 2) & 0xFFFF


@cocotb.test()
async def test_ring_sizes(dut):
    """Different sizes for the two rings of a queue, and for the two queues."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED),
                        queues={0: dict(ring_log2=3, cpl_log2=5),
                                1: dict(ring_log2=4, cpl_log2=2)})
    rng = random.Random(41)
    for _ in range(600):
        tb.send(frame(rng, rng.randrange(2)))
    await tb.finish(timeout=600000)


@cocotb.test()
async def test_slow_host_stalls(dut):
    """The host looks at its rings rarely and hands buffers back late. The
    path stalls on an empty descriptor ring, loses nothing, and counts the
    stalls."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=1100),
                        queues={0: dict(ring_log2=2), 1: dict(ring_log2=2)},
                        host_kw=dict(poll_every=6000, ack_every=3))
    rng = random.Random(42)
    for _ in range(300):
        tb.send(frame(rng, rng.randrange(2), rng.randrange(1, 200)))
    c = await tb.finish(timeout=1500000)
    assert c["stalls"] >= 10, f"only {c['stalls']} stalls"
    assert c["drop_no_desc"] == 0 and c["drop_buf_full"] == 0


@cocotb.test()
async def test_descriptors_run_out(dut):
    """One buffer per queue and a completion ring with plenty of room: the
    only thing the path can run out of is descriptors. It waits for the host
    to post more and never reads past the tail."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=2500),
                        queues={0: dict(ring_log2=2, cpl_log2=6, n_bufs=1),
                                1: dict(ring_log2=2, cpl_log2=6, n_bufs=1)},
                        host_kw=dict(poll_every=3000))
    rng = random.Random(47)
    for _ in range(200):
        tb.send(frame(rng, rng.randrange(2), rng.randrange(1, 200)))
    c = await tb.finish(timeout=1500000)
    assert c["stalls"] >= 10, f"only {c['stalls']} stalls"
    assert c["drop_no_desc"] == 0 and c["drop_buf_full"] == 0


@cocotb.test()
async def test_desc_ring_crosses_page(dut):
    """Descriptor rings that start four entries before a 4 KB boundary. The
    hardware reads descriptors several at a time and has to stop the first
    burst at the boundary. The memory model fails any burst that crosses."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED),
                        queues={0: dict(base=0x1_0000_0FC0), 1: dict(base=0x2_0000_0FC0)})
    rng = random.Random(48)
    for _ in range(300):
        tb.send(frame(rng, rng.randrange(2)))
    await tb.finish(timeout=600000)
    for q in (0, 1):
        assert tb.host.queues[q].received > 100


@cocotb.test()
async def test_stall_fills_buffer(dut):
    """Host away, no drop_en: the path waits, the packet buffer fills, whole
    frames are dropped at the input and counted as buffer-full. When the host
    returns everything that was kept is delivered intact."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=20),
                        queues={0: dict(ring_log2=3), 1: dict(ring_log2=3)})
    rng = random.Random(43)
    tb.host.paused = True
    for _ in range(200):
        tb.send(frame(rng, rng.randrange(2), rng.randrange(200, 1400)))
    while tb.rx.busy():
        await tb.cycles(100)
    await tb.cycles(3000)
    assert int(dut.u_dma_top.state_q.value) == 0 and int(dut.u_pkt_buffer.meta_valid_o.value), \
        "the slow path should be waiting with a packet at the head"
    tb.host.paused = False
    c = await tb.finish(expect_no_drops=False, timeout=600000)
    assert c["drop_buf_full"] > 50 and c["drop_no_desc"] == 0
    assert c["stalls"] >= 1
    # and the path is fine afterwards
    tb.rx.gap = PACED
    for _ in range(50):
        tb.send(frame(rng, rng.randrange(2)))
    # frames lost at the tail of the first phase are still on the expected
    # list; the first new arrival moves them to the dropped count
    lost = tb.host.dropped + tb.host.outstanding() - 50
    await tb.finish(expect_no_drops=False)
    assert tb.host.dropped == lost and tb.host.outstanding() == 0


@cocotb.test()
async def test_drop_en(dut):
    """Queue 1 has drop_en and no descriptors: its packets are dropped and
    counted, and queue 0 behind them is not held up."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED),
                        queues={0: {}, 1: dict(ring_log2=2, drop_en=True)})
    rng = random.Random(44)
    tb.host.repost = False             # queue 1 runs dry after 4 packets
    n1 = 0
    for i in range(300):
        q = rng.randrange(2)
        n1 += q
        tb.send(frame(rng, q))
    # queue 0 has 64 descriptors and gets about 150 packets: give them back by hand
    def refill():
        tb.host.post(0, 8)
    tb.hooks.append(refill)
    c = await tb.finish(expect_no_drops=False, timeout=600000)
    assert tb.host.queues[1].received == 4
    assert c["drop_no_desc"] == n1 - 4, (c["drop_no_desc"], n1)
    assert tb.host.queues[0].received == 300 - n1
    assert c["drop_buf_full"] == 0 and c["stalls"] == 0


@cocotb.test()
async def test_cpl_ring_full(dut):
    """Plenty of descriptors, a 2-entry completion ring and a host that
    acknowledges late: the path waits for completion space and loses nothing."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=900),
                        queues={0: dict(ring_log2=5, cpl_log2=1),
                                1: dict(ring_log2=5, cpl_log2=1)},
                        host_kw=dict(poll_every=1500, ack_every=2))
    rng = random.Random(45)
    for _ in range(300):
        tb.send(frame(rng, rng.randrange(2), rng.randrange(1, 100)))
    c = await tb.finish(timeout=1500000)
    assert c["stalls"] > 20


@cocotb.test()
async def test_truncation(dut):
    """Frames longer than the buffer: buf_len bytes are written, not one more,
    the completion carries the full length and the truncated bit."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED),
                        queues={0: dict(buf_len=250, buf_stride=4096),
                                1: dict(buf_len=64, buf_stride=4096)})
    rng = random.Random(46)
    guard = bytes(range(0xA0, 0xB0))
    bufs = {}
    for q, hq in tb.host.queues.items():
        for addr, blen, _ in hq.posted:
            tb.mem.mem.write(addr + blen, guard)
            bufs[addr] = blen
    tb.keep_matched = True
    for _ in range(400):
        tb.send(frame(rng, rng.randrange(2),
                      rng.choice((1, 18, 22, 23, 190, 207, 208, 209, 216, 600, 1472))))
    c = await tb.finish(timeout=600000)
    n_trunc = sum(e["trunc"] for hq in tb.host.queues.values() for e in hq.matched)
    n_whole = sum(not e["trunc"] for hq in tb.host.queues.values() for e in hq.matched)
    assert n_trunc > 100 and n_whole > 50
    assert c["trunc_pkts"] == n_trunc
    for addr, blen in bufs.items():
        assert tb.mem.mem.read(addr + blen, 16) == guard, \
            f"bytes written past the end of the buffer at {addr:#x}"


@cocotb.test()
async def test_irq_count_and_timer(dut):
    """Queue 0 interrupts on 4 pending completions, queue 1 on a 600-cycle
    timer. The host only looks at a ring while its interrupt is up."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED),
                        queues={0: dict(irq_en=True, irq_cnt=4, irq_timer=0xFFFF),
                                1: dict(irq_en=True, irq_cnt=0xFFFF, irq_timer=600)},
                        host_kw=dict(use_irq=True))
    rng = random.Random(47)
    hq0, hq1 = tb.host.queues[0], tb.host.queues[1]

    for _ in range(3):
        tb.send(frame(rng, 0, 30))
    await tb.drain()
    await tb.cycles(1000)
    assert int(dut.irq.value) == 0 and hq0.received == 0, "irq below the count threshold"
    tb.send(frame(rng, 0, 30))
    await tb.drain()
    await tb.cycles(20)
    assert hq0.received == 4, "fourth completion did not raise the interrupt"
    assert int(dut.irq.value) == 0, "irq still up after the consumed index was written"

    # timer: one packet, the interrupt comes 600 cycles after its completion
    t = dict(cpl=None, irq=None)

    def on_write(addr, n):
        if hq1.cpl_base <= addr < hq1.cpl_base + 16 * 64 and t["cpl"] is None:
            t["cpl"] = tb.cycle

    def watch():
        if t["irq"] is None and (int(dut.irq.value) >> 1) & 1:
            t["irq"] = tb.cycle
    tb.mem.on_write = on_write
    tb.hooks.insert(0, watch)
    tb.send(frame(rng, 1, 30))
    await tb.drain()
    await tb.cycles(800)
    assert hq1.received == 1
    lag = t["irq"] - t["cpl"]
    # the write lands, B returns, the head moves, the timer runs, irq registers
    assert 600 <= lag <= 606, f"timer interrupt {lag} cycles after the completion write"

    # irq disabled: line stays low, completions still happen
    await tb.reg_write(qreg(0, Q_CTRL), 0x1)
    for _ in range(6):
        tb.send(frame(rng, 0, 30))
    await tb.drain()
    await tb.cycles(200)
    assert int(dut.irq.value) & 1 == 0
    assert await tb.reg_read(qreg(0, Q_CPL_HEAD)) == 10
    tb.host.use_irq = False
    await tb.finish()


@cocotb.test()
async def test_irq_random(dut):
    """Interrupt-driven host under random traffic with random thresholds:
    every packet is eventually consumed (the timer catches the stragglers)."""
    tb = await bring_up(dut, rx_kw=dict(gap=PACED),
                        queues={0: dict(irq_en=True, irq_cnt=5, irq_timer=2000),
                                1: dict(irq_en=True, irq_cnt=1, irq_timer=0)},
                        host_kw=dict(use_irq=True))
    rng = random.Random(48)
    for phase in range(4):
        await send_random(tb, 250, seed=480 + phase, weights=dict(giant=0))
        await tb.drain()
        await tb.cycles(5000)
        await tb.reg_write(qreg(0, Q_IRQ_CNT), rng.choice((1, 2, 8, 30)))
        await tb.reg_write(qreg(0, Q_IRQ_TIMER), rng.choice((100, 1000, 3000)))
    await tb.finish(timeout=600000)
    assert int(dut.irq.value) == 0


@cocotb.test()
async def test_queue_reprogram(dut):
    """Disabling a queue resets its pointers; it can then be given new rings
    somewhere else in memory and used again."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED),
                        queues={0: dict(ring_log2=3), 1: dict(ring_log2=3)})
    rng = random.Random(49)
    for _ in range(21):
        tb.send(frame(rng, 1))
    await tb.drain()
    assert await tb.reg_read(qreg(1, Q_CPL_HEAD)) == 21
    await tb.reg_write(qreg(1, Q_CTRL), 0)
    assert await tb.reg_read(qreg(1, Q_CPL_HEAD)) == 0
    assert await tb.reg_read(qreg(1, Q_DESC_HEAD)) == 0
    old = tb.host.queues[1].received
    tb.add_queue(1, ring_log2=4, base=0x7_0000_0000)
    await tb.reg_idle()
    for _ in range(40):
        tb.send(frame(rng, 1))
        tb.send(frame(rng, 0))
    await tb.drain()
    assert tb.host.queues[1].received == 40
    c = await tb.read_counters()
    assert c["q1_pkts"] == old + 40
    assert tb.host.outstanding() == 0 and c["drop_no_desc"] == 0 and c["drop_buf_full"] == 0


@pytest.mark.system
def test_rings():
    run(toplevel="nic_top", test_module="test_rings", sources=all_rtl())
