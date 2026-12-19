"""Stress, last in the run.

test_coverage_closure drives one testbench through every condition on the
coverage list and fails on any empty bin that is not documented as
unreachable. test_soak is plain volume: random traffic while the pacing, the
accelerator, the memory and the host all change under it. Soak length and
seed come from the environment so one module serves several pytest runs.
"""

import json
import os
import random
from pathlib import Path

import cocotb
import pytest

from models.coverage import Coverage
from models.host import Q_CTRL, qreg
from runner import SIM_DIR, all_rtl, run
from sysutil import bring_up, send_random

SOAK_SEEDS = (1, 2, 3, 4)
SOAK_FRAMES = int(os.environ.get("NIC_SOAK_FRAMES", "26000"))


def watch_bus(tb, cov):
    """Coverage that is seen on the AXI bus and the interrupt lines."""
    last = dict(end=None)

    def on_aw(addr, n, bid):
        if bid != 0:
            return
        if n == 16:
            cov.hit("burst_16")
        if last["end"] == addr and addr % 4096 == 0:
            cov.hit("burst_split_4k")
        last["end"] = addr + 8 * n
    tb.mem.on_aw = on_aw

    prev = [0]
    thresh = {}

    def irq():
        v = int(tb.dut.irq.value)
        rose = v & ~prev[0]
        prev[0] = v
        if not rose:
            return
        heads = int(tb.dut.u_dma_top.cpl_head_o.value)
        tails = int(tb.dut.u_dma_top.cpl_tail_i.value)
        for q in thresh:
            if (rose >> q) & 1:
                pend = ((heads >> (16 * q)) - (tails >> (16 * q))) & 0xFFFF
                # below the count threshold only the timer can have fired
                cov.hit("irq_count" if pend >= thresh[q] else "irq_timer")
    tb.hooks.insert(0, irq)
    return thresh


@cocotb.test()
async def test_coverage_closure(dut):
    cov = Coverage()
    # buffers that straddle page boundaries and are short enough to truncate
    tb = await bring_up(dut, cov=cov, rx_kw=dict(gap=300),
                        queues={0: dict(ring_log2=4, buf_len=2048, buf_stride=0x2FF8,
                                        irq_en=True, irq_cnt=4, irq_timer=3000),
                                1: dict(ring_log2=3, buf_len=700, buf_stride=0x1FF8,
                                        irq_en=True, irq_cnt=0xFFFF, irq_timer=400)})
    thresh = watch_bus(tb, cov)
    thresh.update({0: 4, 1: 0xFFFF})
    log = dut._log

    log.info("phase 1: paced mix, polling host")
    await send_random(tb, 2500, seed=100)
    await tb.drain(timeout=600000)

    log.info("phase 2: paced mix, interrupt-driven host, FCS errors delivered")
    await tb.configure(rx_all=True)
    tb.host.use_irq = True
    await send_random(tb, 1500, seed=101)
    await tb.drain(timeout=600000)
    await tb.cycles(4000)              # the timers pick up what is left
    tb.host.use_irq = False
    await tb.configure(rx_all=False)

    log.info("phase 3: wire rate, slow accelerator")
    tb.rx.gap = 3
    tb.accel.p_ready = 0.5
    for k in range(4):
        tb.accel.stall(1500)
        await send_random(tb, 600, seed=102 + k)
    await tb.drain(timeout=600000)
    tb.accel.p_ready = 1.0

    log.info("phase 3b: wire rate, slow memory; the packet buffer fills")
    fast = tb.mem.latency
    tb.mem.latency = 400
    await send_random(tb, 1200, seed=106)
    await tb.drain(timeout=900000)
    tb.mem.latency = fast

    log.info("phase 4: host away; the path stalls, then with drop_en it drops")
    tb.rx.gap = 300
    tb.host.paused = True
    await send_random(tb, 120, seed=110, max_payload=200)
    await tb.cycles(3000)
    tb.host.paused = False
    await tb.drain(timeout=600000)
    # a stalled queue 0 would hold queue 1's packets behind it: drop_en on both
    await tb.reg_write(qreg(0, Q_CTRL), 0x7)
    await tb.reg_write(qreg(1, Q_CTRL), 0x7)
    tb.host.paused = True
    await send_random(tb, 200, seed=111, max_payload=200,
                      weights=dict(giant=0, fcs=0))
    while tb.rx.busy():
        await tb.cycles(100)
    await tb.cycles(3000)
    tb.host.paused = False
    await tb.drain(timeout=600000)
    await tb.reg_write(qreg(0, Q_CTRL), 0x5)
    await tb.reg_write(qreg(1, Q_CTRL), 0x5)

    log.info("phase 5: slow memory on every channel")
    tb.mem.p_awready = tb.mem.p_wready = tb.mem.p_bvalid = 0.4
    tb.mem.p_rvalid = tb.mem.p_arready = 0.4
    tb.rx.gap = 1500
    await send_random(tb, 400, seed=112)
    c = await tb.finish(expect_no_drops=False, timeout=1500000)

    hit = cov.check(log)
    out = Path(SIM_DIR) / "coverage.json"
    out.write_text(json.dumps(dict(bins=cov.bins, hit=hit, frames=tb.sent, counters=c),
                              indent=1) + "\n")


@cocotb.test()
async def test_soak(dut):
    seed = int(os.environ.get("NIC_SOAK_SEED", "1"))
    rng = random.Random(1000 + seed)
    tb = await bring_up(dut, seed=seed, rx_kw=dict(gap=3),
                        queues={0: dict(ring_log2=rng.randrange(2, 7)),
                                1: dict(ring_log2=rng.randrange(2, 7),
                                        buf_len=rng.choice((512, 1024, 2048)),
                                        drop_en=bool(rng.getrandbits(1)))},
                        mem_kw=dict(latency=rng.choice((5, 20, 50)), jitter=rng.choice((0, 8, 40))))
    left = SOAK_FRAMES
    phase = 0
    while left > 0:
        n = min(left, rng.randrange(300, 1500))
        tb.rx.gap = rng.choice((3, 3, 3, 20, 100, 300))
        tb.rx.p_idle = rng.choice((0.0, 0.0, 0.2))
        tb.accel.p_ready = rng.choice((1.0, 1.0, 0.8, 0.3))
        tb.host.poll_every = rng.choice((1, 1, 50, 2000))
        tb.host.ack_every = rng.choice((1, 3))
        for name in ("p_awready", "p_wready", "p_bvalid", "p_rvalid", "p_arready"):
            setattr(tb.mem, name, rng.choice((1.0, 1.0, 0.5)))
        # mostly fast-path traffic in the wire-rate phases, as on a feed handler port
        await send_random(tb, n, seed=rng.getrandbits(32),
                          size_bias=rng.choice(("mixed", "small")))
        left -= n
        phase += 1
        if rng.random() < 0.3:
            await tb.drain(timeout=2000000)
    tb.host.poll_every = 1
    c = await tb.finish(expect_no_drops=False, timeout=2000000)
    dut._log.info("soak seed %d: %d frames in %d phases, %d cycles; accel %d, queues %d + %d; "
                  "drops buf_full %d no_desc %d accel_full %d fcs %d oversize %d",
                  seed, tb.sent, phase, tb.cycle, tb.accel_got, c["q0_pkts"], c["q1_pkts"],
                  c["drop_buf_full"], c["drop_no_desc"], c["drop_accel_full"],
                  c["drop_fcs"], c["drop_oversize"])
    out = Path(SIM_DIR) / f"soak_{seed}.json"
    out.write_text(json.dumps(dict(seed=seed, frames=tb.sent, cycles=tb.cycle, counters=c),
                              indent=1) + "\n")


@pytest.mark.stress
def test_stress_coverage():
    run(toplevel="nic_top", test_module="test_stress", sources=all_rtl(), tag="cov",
        extra_env={"COCOTB_TEST_FILTER": "test_coverage_closure"})


@pytest.mark.stress
@pytest.mark.parametrize("seed", SOAK_SEEDS)
def test_stress_soak(seed):
    run(toplevel="nic_top", test_module="test_stress", sources=all_rtl(), tag=f"soak{seed}",
        extra_env={"COCOTB_TEST_FILTER": "test_soak", "NIC_SOAK_SEED": str(seed)})
