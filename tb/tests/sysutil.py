"""Shared bring-up for the nic_top tests."""

import random

from models.nic_tb import NicTB
from traffic import Traffic, stress_flows


async def bring_up(dut, *, flows=None, queues=None, cfg=None, **kw) -> NicTB:
    """Reset, set up the queues and the flow table, enable reception.

    queues: {index: add_queue keyword arguments}; default two plain queues.
    """
    tb = NicTB(dut, **kw)
    await tb.start()
    for q, qkw in (queues if queues is not None else {0: {}, 1: {}}).items():
        tb.add_queue(q, **qkw)
    for i, e in enumerate(stress_flows(tb.num_q) if flows is None else flows):
        tb.set_flow(i, e)
    await tb.configure(**(cfg or {}))
    return tb


async def send_random(tb: NicTB, n: int, seed: int, *, chunk: int = 200, **traffic_kw):
    """Send n random frames, a chunk at a time so the send queue stays short."""
    rng = random.Random(seed)
    tr = Traffic(rng, tb.golden.flows, max_len=tb.golden.max_len, **traffic_kw)
    left = n
    while left:
        k = min(chunk, left)
        for _ in range(k):
            tb.send(tr.frame())
        left -= k
        while len(tb.rx.queue) > chunk // 4:
            await tb.cycles(50)
    return tr
