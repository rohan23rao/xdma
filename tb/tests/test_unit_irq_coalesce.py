"""irq_coalesce against a cycle-exact Python model, plus directed cases for
each rule."""

import random

import cocotb
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge

from runner import rtl, run
from tbutil import u


class Model:
    """The same rules as the RTL, one step() per clock edge."""

    def __init__(self):
        self.timer = 0
        self.irq = 0

    def step(self, en, head, tail, tail_wr, cnt, tmr):
        pending = (head - tail) & 0xFFFF
        if not en or tail_wr:
            self.timer = 0
            self.irq = 0
            return
        hit = pending != 0 and (pending >= cnt or self.timer >= tmr)
        if pending == 0:
            self.timer = 0
        elif self.timer != 0xFFFF:
            self.timer += 1
        if hit:
            self.irq = 1


async def start(dut):
    dut.rst_n.value = 0
    for n in ("en_i", "head_i", "tail_i", "tail_wr_i", "cnt_thresh_i", "timer_thresh_i"):
        getattr(dut, n).value = 0
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for _ in range(3):
        await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)


async def tick(dut, n=1):
    for _ in range(n):
        await FallingEdge(dut.clk)


@cocotb.test()
async def test_count_threshold(dut):
    """Fires when the pending count reaches the threshold, not before."""
    await start(dut)
    dut.en_i.value = 1
    dut.cnt_thresh_i.value = 4
    dut.timer_thresh_i.value = 0xFFFF
    for head in range(1, 4):
        dut.head_i.value = head
        await tick(dut, 5)
        assert u(dut.irq_o) == 0, f"irq with {head} pending, threshold 4"
    dut.head_i.value = 4
    await tick(dut)
    assert u(dut.irq_o) == 1, "irq 1 cycle after the fourth completion"
    await tick(dut, 20)
    assert u(dut.irq_o) == 1, "irq is a level"


@cocotb.test()
async def test_timer(dut):
    """One pending entry fires after the timer, counted from the first entry."""
    await start(dut)
    dut.en_i.value = 1
    dut.cnt_thresh_i.value = 100
    dut.timer_thresh_i.value = 25
    await tick(dut, 40)
    assert u(dut.irq_o) == 0, "timer ran with nothing pending"
    dut.head_i.value = 1
    waited = 0
    while not u(dut.irq_o):
        await tick(dut)
        waited += 1
        assert waited < 100
    assert waited == 26, f"irq after {waited} cycles, expected timer 25 + 1"


@cocotb.test()
async def test_clear_and_rearm(dut):
    """Writing the consumed index drops the line; leftovers restart the timer."""
    await start(dut)
    dut.en_i.value = 1
    dut.cnt_thresh_i.value = 3
    dut.timer_thresh_i.value = 10
    dut.head_i.value = 3
    await tick(dut, 2)
    assert u(dut.irq_o) == 1
    # consume two of three
    dut.tail_i.value = 2
    dut.tail_wr_i.value = 1
    await tick(dut)
    dut.tail_wr_i.value = 0
    assert u(dut.irq_o) == 0, "consumed-index write did not clear the irq"
    waited = 0
    while not u(dut.irq_o):
        await tick(dut)
        waited += 1
        assert waited < 50
    assert waited == 11, f"leftover entry fired after {waited} cycles, expected 11"
    # consume everything: stays down
    dut.tail_i.value = 3
    dut.tail_wr_i.value = 1
    await tick(dut)
    dut.tail_wr_i.value = 0
    await tick(dut, 40)
    assert u(dut.irq_o) == 0


@cocotb.test()
async def test_disable(dut):
    """A disabled queue never interrupts and enabling it starts clean."""
    await start(dut)
    dut.cnt_thresh_i.value = 1
    dut.head_i.value = 5
    await tick(dut, 10)
    assert u(dut.irq_o) == 0
    dut.en_i.value = 1
    await tick(dut)
    assert u(dut.irq_o) == 1
    dut.en_i.value = 0
    await tick(dut)
    assert u(dut.irq_o) == 0


@cocotb.test()
async def test_random_vs_model(dut):
    """Random head movement, acknowledgements and thresholds, every cycle."""
    await start(dut)
    rng = random.Random(70)
    m = Model()
    head = tail = 0xFFF0                 # the pointers wrap during the test
    en, cnt, tmr = 1, 4, 20
    for cyc in range(40000):
        if cyc % 2000 == 0:
            cnt = rng.choice((0, 1, 2, 5, 16))
            tmr = rng.choice((0, 3, 20, 200))
            en = int(rng.random() < 0.9)
        tail_wr = 0
        if rng.random() < 0.08 and ((head - tail) & 0xFFFF) < 30:
            head = (head + 1) & 0xFFFF
        if rng.random() < 0.02:
            pend = (head - tail) & 0xFFFF
            tail = (tail + rng.randrange(0, pend + 1)) & 0xFFFF
            tail_wr = 1
        dut.en_i.value = en
        dut.head_i.value = head
        dut.tail_i.value = tail
        dut.tail_wr_i.value = tail_wr
        dut.cnt_thresh_i.value = cnt
        dut.timer_thresh_i.value = tmr
        await FallingEdge(dut.clk)
        m.step(en, head, tail, tail_wr, cnt, tmr)
        assert u(dut.irq_o) == m.irq, f"cycle {cyc}: irq {u(dut.irq_o)}, model {m.irq}"


@pytest.mark.unit
def test_irq_coalesce():
    run(toplevel="irq_coalesce", test_module="test_unit_irq_coalesce",
        sources=rtl("csr/irq_coalesce"))
