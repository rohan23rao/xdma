"""Error injection: FCS errors, bad checksums, giants, runts and frames whose
length fields lie. Checksums are reported, never acted on; FCS errors and
giants are dropped whole on the slow path and flagged on the fast path."""

import random

import cocotb
import pytest

from models.golden import (ST_FCS_ERR, ST_IP_CSUM_OK, ST_LEN_ERR, ST_UDP_CSUM_NONE,
                           ST_UDP_CSUM_OK, FlowEntry)
from models.host import REG_MAX_LEN
from models.packets import Frame, ip4, raw_frame, runt_frame, tcp_frame, udp_frame
from runner import all_rtl, run
from sysutil import bring_up, send_random

ACCEL_IP = ip4("10.1.0.1")
Q1_IP = ip4("10.2.0.1")
FLOWS = [FlowEntry(dst_ip=ACCEL_IP, dst_port=5000, to_accel=True, flow_id=0x11),
         FlowEntry(dst_ip=Q1_IP, dst_port=6000, queue=1, flow_id=0x22)]
PACED = 300

ERR_WEIGHTS = dict(udp=10, udp_bad_csum=10, udp_zero_csum=10, ip_bad_csum=10, fcs=10,
                   frag=6, len_err=10, trailer=6, cut=6, arp=2, ipv6=2, tcp=3, runt=8,
                   giant=6, other=6)


def udp(rng, dst, n=None, **kw):
    n = rng.randrange(1, 300) if n is None else n
    return udp_frame(src_ip=rng.getrandbits(32), dst_ip=dst, sport=rng.getrandbits(16),
                     dport=5000 if dst == ACCEL_IP else 6000, payload=rng.randbytes(n), **kw)


@cocotb.test()
async def test_fcs_drop(dut):
    """FCS errors: slow-path frames are dropped whole and counted, their
    neighbours are untouched; fast-path packets arrive with the discard flag."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED))
    rng = random.Random(60)
    n_bad_slow = n_bad_fast = 0
    for i in range(400):
        dst = rng.choice((ACCEL_IP, Q1_IP, ip4("10.9.9.9")))
        bad = rng.random() < 0.4
        if bad and dst == ACCEL_IP:
            n_bad_fast += 1
        elif bad:
            n_bad_slow += 1
        tb.send(udp(rng, dst, fcs_err=bad))
    tb.send(raw_frame(0x0806, rng.randbytes(28), fcs_err=True))
    tb.send(tcp_frame(rng, fcs_err=True))
    bad_seen = [0]
    inner = tb.accel.on_packet

    def on_packet(pkt):
        bad_seen[0] += pkt["bad"]
        inner(pkt)
    tb.accel.on_packet = on_packet
    c = await tb.finish()
    assert c["drop_fcs"] == n_bad_slow + 2
    assert bad_seen[0] == n_bad_fast and n_bad_fast > 20


@cocotb.test()
async def test_fcs_rx_all(dut):
    """With rx_all set, FCS-error frames are delivered with the status bit."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED), cfg=dict(rx_all=True))
    tb.keep_matched = True
    rng = random.Random(61)
    n_bad = 0
    for i in range(200):
        bad = rng.random() < 0.5
        n_bad += bad
        tb.send(udp(rng, Q1_IP, fcs_err=bad))
    c = await tb.finish()
    got = tb.host.queues[1].matched
    assert len(got) == 200 and c["drop_fcs"] == 0
    assert sum(bool(e["status"] & ST_FCS_ERR) for e in got) == n_bad


@cocotb.test()
async def test_checksums_reported(dut):
    """Bad and absent checksums on the slow path: the frame is delivered and
    the status bits say what was found."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED))
    tb.keep_matched = True
    rng = random.Random(62)
    kinds = []
    for i in range(300):
        k = rng.choice(("good", "bad", "zero", "ipbad"))
        kinds.append(k)
        n = rng.choice((1, 2, 3, 17, 18, 19, 255, 256, 1400, rng.randrange(1, 1401)))
        tb.send(udp(rng, Q1_IP, n, vlan=rng.choice((None, 9)), ihl=rng.choice((5, 7, 15)),
                    udp_csum="good" if k == "ipbad" else k, ip_bad_csum=(k == "ipbad")))
    await tb.finish(timeout=600000)
    got = tb.host.queues[1].matched
    assert len(got) == 300
    for k, e in zip(kinds, got):
        s = e["status"]
        assert bool(s & ST_IP_CSUM_OK) == (k != "ipbad"), (k, hex(s))
        assert bool(s & ST_UDP_CSUM_OK) == (k in ("good", "ipbad")), (k, hex(s))
        assert bool(s & ST_UDP_CSUM_NONE) == (k == "zero"), (k, hex(s))


@cocotb.test()
async def test_checksums_fast_path(dut):
    """On the fast path a bad IP or UDP checksum sets the discard flag on the
    last beat; a zero UDP checksum does not."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=3))
    rng = random.Random(63)
    want = []
    for i in range(600):
        k = rng.choice(("good", "bad", "zero", "ipbad"))
        want.append(k in ("bad", "ipbad"))
        n = rng.choice((1, 2, 7, 8, 9, 64, 1400, rng.randrange(1, 1401)))
        tb.send(udp(rng, ACCEL_IP, n, vlan=rng.choice((None, 9)), ihl=rng.choice((5, 6, 15)),
                    udp_csum="good" if k == "ipbad" else k, ip_bad_csum=(k == "ipbad")))
    got = []
    inner = tb.accel.on_packet

    def on_packet(pkt):
        got.append(pkt["bad"])
        inner(pkt)
    tb.accel.on_packet = on_packet
    await tb.finish()
    assert got == want


@cocotb.test()
async def test_one_bit_errors(dut):
    """Flip one bit anywhere in the IP header, UDP header or payload of a
    frame with good checksums. The matching checksum has to fail (flips that
    change where the frame goes are judged by the golden model as usual)."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED))
    tb.keep_matched = True
    rng = random.Random(64)
    n_flip = 0
    for i in range(500):
        f = udp(rng, ip4("10.9.9.9"), rng.randrange(1, 120), ihl=rng.choice((5, 6, 9)))
        d = bytearray(f.data)
        l3 = 14
        end = l3 + int.from_bytes(d[l3 + 2:l3 + 4], "big")
        bit = rng.randrange(8 * l3, 8 * end)
        d[bit // 8] ^= 1 << (bit % 8)
        n_flip += 1
        tb.send(Frame(bytes(d), False, f"flip {bit}"))
    await tb.finish(timeout=600000)
    both_ok = sum(1 for e in tb.host.queues[0].matched
                  if e["status"] & ST_IP_CSUM_OK and e["status"] & ST_UDP_CSUM_OK
                  and not e["status"] & ST_LEN_ERR)
    assert both_ok == 0, f"{both_ok} of {n_flip} one-bit errors passed both checksums"


@cocotb.test()
async def test_giants(dut):
    """Frames longer than MAX_LEN are dropped whole and counted; MAX_LEN
    itself passes. On the fast path a giant arrives flagged."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED))
    rng = random.Random(65)
    for max_len in (1518, 600, 9000, 1518):
        await tb.drain(timeout=600000)
        await tb.reg_write(REG_MAX_LEN, max_len)
        tb.golden.max_len = max_len
        # a 9000-byte frame takes the slow path a few thousand cycles
        tb.rx.gap = 4000 if max_len > 1518 else PACED
        hdr = 14 + 20 + 8
        for n in (max_len - 2, max_len - 1, max_len, max_len + 1, max_len + 2, max_len + 7,
                  max_len + 8, max_len + 9, max_len + 500):
            for dst in (Q1_IP, ACCEL_IP, ip4("10.9.9.9")):
                tb.send(udp(rng, dst, n - hdr))
            tb.send(raw_frame(0x88B5, rng.randbytes(n - 14)))
        for _ in range(10):
            tb.send(udp(rng, Q1_IP))
    c = await tb.finish(timeout=900000)
    assert c["drop_oversize"] == 4 * 6 * 3
    assert c["drop_buf_full"] == 0


@cocotb.test()
async def test_runts(dut):
    """Every frame length from 1 to 70 bytes, cut from valid frames of each
    header shape. Short frames are delivered as they came, never parsed past
    their end."""
    tb = await bring_up(dut, flows=FLOWS, rx_kw=dict(gap=PACED))
    rng = random.Random(66)
    for n in range(1, 71):
        for vlan, ihl in ((None, 5), (3, 5), (None, 8), (3, 15)):
            f = udp(rng, rng.choice((ACCEL_IP, Q1_IP)), 200, vlan=vlan, ihl=ihl)
            tb.send(Frame(f.data[:n], False, f"runt {n}"))
        tb.send(runt_frame(rng, min(n, 59)))
    await tb.finish(timeout=600000)


@cocotb.test()
async def test_error_mix(dut):
    """Mostly broken frames of every kind, paced: all accounted for."""
    tb = await bring_up(dut, rx_kw=dict(gap=PACED))
    await send_random(tb, 1500, seed=67, weights=ERR_WEIGHTS)
    await tb.finish(timeout=900000)


@cocotb.test()
async def test_error_mix_wire_rate(dut):
    """The same at wire rate with rx_all set and a slow accelerator."""
    tb = await bring_up(dut, rx_kw=dict(gap=3), cfg=dict(rx_all=True),
                        accel_kw=dict(p_ready=0.7))
    await send_random(tb, 3000, seed=68, weights=ERR_WEIGHTS)
    await tb.finish(expect_no_drops=False, timeout=900000)


@pytest.mark.system
def test_errors():
    run(toplevel="nic_top", test_module="test_errors", sources=all_rtl())
