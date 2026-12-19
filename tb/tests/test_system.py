"""System tests on nic_top: frames in, completions and accelerator packets out,
everything checked against the golden model."""

import random

import cocotb
import pytest

from models.golden import FlowEntry
from models.packets import arp_frame, ip4, tcp_frame, udp_frame
from runner import all_rtl, run
from sysutil import bring_up, send_random

ACCEL_IP = ip4("10.1.0.1")
SLOW_IP = ip4("10.2.0.1")

TWO_FLOWS = [FlowEntry(dst_ip=ACCEL_IP, dst_port=5000, to_accel=True, flow_id=0x11),
             FlowEntry(dst_ip=SLOW_IP, dst_port=6000, queue=1, flow_id=0x22)]

# Idle cycles between frames at which the slow path keeps up with any frame
# size at the default memory latency. Tests that are not about overload use it.
PACED = 300


@cocotb.test()
async def test_smoke(dut):
    """A few frames of each kind reach the right place with the right status."""
    tb = await bring_up(dut, flows=TWO_FLOWS, rx_kw=dict(gap=PACED))
    rng = random.Random(1)
    for i in range(20):
        tb.send(udp_frame(src_ip="10.0.0.9", dst_ip=ACCEL_IP, sport=1234, dport=5000,
                          payload=rng.randbytes(rng.randrange(1, 300))))
        tb.send(udp_frame(src_ip="10.0.0.9", dst_ip=SLOW_IP, sport=1234, dport=6000,
                          payload=rng.randbytes(rng.randrange(1, 300))))
        tb.send(udp_frame(src_ip="10.0.0.9", dst_ip="10.9.9.9", sport=1, dport=2,
                          payload=rng.randbytes(rng.randrange(1, 300)), vlan=7))
        tb.send(arp_frame(rng))
        tb.send(tcp_frame(rng))
    await tb.finish()
    assert tb.accel_got == 20
    assert tb.host.queues[0].received == 60 and tb.host.queues[1].received == 20


@cocotb.test()
async def test_random_paced(dut):
    """Random mix of every frame kind over a full flow table, slow enough that
    nothing may be lost: every frame has to come out where the golden model
    says, or be counted as an FCS or oversize drop."""
    tb = await bring_up(dut, rx_kw=dict(gap=PACED))
    await send_random(tb, 1500, seed=11)
    c = await tb.finish(timeout=400000)
    assert tb.accel_got > 300 and c["q0_pkts"] > 100 and c["q1_pkts"] > 100


@cocotb.test()
async def test_random_wire_rate(dut):
    """The same mix back to back, with host memory slow enough that the slow
    path cannot keep up. It drops whole frames; every loss has to show up in
    a drop counter, and every frame that does come out has to be intact."""
    tb = await bring_up(dut, rx_kw=dict(gap=3), mem_kw=dict(latency=400))
    await send_random(tb, 3000, seed=12)
    c = await tb.finish(expect_no_drops=False, timeout=400000)
    assert c["drop_buf_full"] > 0, "wire rate did not overload the slow path"
    assert c["drop_accel_full"] == 0, "accelerator port lost packets with tready high"
    assert c["drop_no_desc"] == 0


@cocotb.test()
async def test_accel_wire_rate(dut):
    """Fast path only, back to back, sink always ready: nothing is lost."""
    tb = await bring_up(dut, flows=TWO_FLOWS, rx_kw=dict(gap=3))
    rng = random.Random(13)
    for i in range(2000):
        n = rng.choice((1, 7, 8, 9, 18, 64, 200, 1472, rng.randrange(1, 1473)))
        tb.send(udp_frame(src_ip=rng.getrandbits(32), dst_ip=ACCEL_IP,
                          sport=rng.getrandbits(16), dport=5000, payload=rng.randbytes(n),
                          vlan=rng.choice((None, 5)), ihl=rng.choice((5, 5, 6, 15))))
    await tb.finish()
    assert tb.accel_got == 2000


@cocotb.test()
async def test_accel_backpressure(dut):
    """A slow accelerator: random tready and long stalls. Packets are either
    delivered whole, dropped whole or cut with the discard flag, and the
    drop counter accounts for every one that did not arrive whole."""
    tb = await bring_up(dut, flows=TWO_FLOWS, rx_kw=dict(gap=3),
                        accel_kw=dict(p_ready=0.5))
    rng = random.Random(14)
    for i in range(3000):
        n = rng.choice((1, 8, 18, 64, 200, 600, 1472, rng.randrange(1, 1473)))
        tb.send(udp_frame(src_ip=rng.getrandbits(32), dst_ip=ACCEL_IP,
                          sport=rng.getrandbits(16), dport=5000, payload=rng.randbytes(n)))
        if i % 400 == 399:
            tb.accel.stall(rng.randrange(200, 1500))
            while len(tb.rx.queue) > 20:
                await tb.cycles(100)
    c = await tb.finish(expect_no_drops=False)
    assert tb.accel.backpressured > 1000
    assert c["drop_accel_full"] > 0, "the accelerator FIFO never overflowed"
    assert tb.accel_cut > 0, "no packet was cut mid-way"
    assert tb.accel_got > 1000


@cocotb.test()
async def test_accel_backpressure_does_not_touch_slow_path(dut):
    """With the accelerator port blocked for good, the slow path still works."""
    tb = await bring_up(dut, flows=TWO_FLOWS, rx_kw=dict(gap=PACED))
    tb.accel.stall(10**9)
    rng = random.Random(15)
    for i in range(100):
        tb.send(udp_frame(src_ip=1, dst_ip=ACCEL_IP, sport=1, dport=5000,
                          payload=rng.randbytes(64)))
        tb.send(udp_frame(src_ip=1, dst_ip=SLOW_IP, sport=1, dport=6000,
                          payload=rng.randbytes(rng.randrange(1, 800))))
    while tb.rx.busy():
        await tb.cycles(100)
    await tb.cycles(2000)
    assert tb.host.queues[1].received == 100
    tb.accel.stall_cycles = 0
    c = await tb.finish(expect_no_drops=False)
    assert c["drop_accel_full"] > 0 and c["q1_pkts"] == 100


@cocotb.test()
async def test_flow_table_update(dut):
    """Entries changed at run time take effect for the next frame."""
    tb = await bring_up(dut, flows=TWO_FLOWS, rx_kw=dict(gap=PACED))
    rng = random.Random(16)
    mk = lambda: udp_frame(src_ip=3, dst_ip=ACCEL_IP, sport=9, dport=5000,
                           payload=rng.randbytes(40))
    for _ in range(5):
        tb.send(mk())
    await tb.drain()
    assert tb.accel_got == 5
    # retarget the entry to queue 1, then remove it
    tb.set_flow(0, FlowEntry(dst_ip=ACCEL_IP, dst_port=5000, queue=1, flow_id=0x33))
    await tb.reg_idle()
    for _ in range(5):
        tb.send(mk())
    await tb.drain()
    assert tb.host.queues[1].received == 5
    tb.set_flow(0, None)
    await tb.reg_idle()
    for _ in range(5):
        tb.send(mk())
    await tb.finish()
    assert tb.host.queues[0].received == 5 and tb.accel_got == 5


@cocotb.test()
async def test_rx_disable(dut):
    """With reception off frames are ignored whole. Turning it on in the
    middle of a frame does not let the tail of that frame in, and turning it
    off in the middle of a frame lets that frame finish."""
    tb = await bring_up(dut, flows=TWO_FLOWS, cfg=dict(enable=False), rx_kw=dict(gap=20))
    rng = random.Random(17)
    mk = lambda: udp_frame(src_ip=3, dst_ip=SLOW_IP, sport=9, dport=6000,
                           payload=rng.randbytes(700))
    for _ in range(4):
        tb.rx.send(mk())               # not through the scoreboard: nothing expected
    await tb.cycles(3 * 114 + 40)      # the fourth frame is on the wire
    await tb.configure(enable=True)
    assert tb.rx.busy(), "enable landed after the frame it was meant to split"
    for _ in range(5):
        tb.send(mk())
    while len(tb.rx.queue) > 0:
        await tb.cycles(10)
    await tb.cycles(30)                # inside the last frame
    assert tb.rx.busy()
    await tb.configure(enable=False)
    assert tb.rx.busy(), "disable landed after the frame it was meant to split"
    for _ in range(3):
        tb.rx.send(mk())
    await tb.finish(timeout=400000)
    assert tb.host.queues[1].received == 5


@pytest.mark.system
def test_system():
    run(toplevel="nic_top", test_module="test_system", sources=all_rtl())
