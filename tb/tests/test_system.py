"""System tests on nic_top: frames in, completions and accelerator packets out,
everything checked against the golden model."""

import random

import cocotb
import pytest

from models.golden import FlowEntry
from models.nic_tb import NicTB
from models.packets import arp_frame, ip4, tcp_frame, udp_frame
from runner import all_rtl, run

ACCEL_IP = ip4("10.1.0.1")
SLOW_IP = ip4("10.2.0.1")


async def bring_up(dut, **kw):
    tb = NicTB(dut, **kw)
    await tb.start()
    tb.add_queue(0)
    tb.add_queue(1)
    tb.set_flow(0, FlowEntry(dst_ip=ACCEL_IP, dst_port=5000, to_accel=True, flow_id=0x11))
    tb.set_flow(1, FlowEntry(dst_ip=SLOW_IP, dst_port=6000, queue=1, flow_id=0x22))
    await tb.configure()
    return tb


@cocotb.test()
async def test_smoke(dut):
    """A few frames of each kind reach the right place with the right status."""
    tb = await bring_up(dut, rx_kw=dict(gap=120))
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


@pytest.mark.system
def test_system():
    run(toplevel="nic_top", test_module="test_system", sources=all_rtl())
