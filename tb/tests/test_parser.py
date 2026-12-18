"""rx_parser: every header variant against the golden parse.

Covers plain and tagged frames, every IHL, non-IP and non-UDP frames,
fragments, bad versions, frames cut short at every byte, length fields that
disagree with the frame, and idle cycles inside a frame."""

import random

import cocotb
import pytest

from models.packets import (ETYPE_IPV4, PROTO_UDP, Frame, arp_frame, eth_header,
                            ipv4_frame, ipv6_frame, raw_frame, tcp_frame, udp_frame)
from parse_util import check, send, start
from runner import harness, rtl, run
from tbutil import u

from cocotb.triggers import FallingEdge


def _udp(rng, n=None, **kw):
    n = rng.randrange(1, 120) if n is None else n
    return udp_frame(src_ip=rng.getrandbits(32), dst_ip=rng.getrandbits(32),
                     sport=rng.getrandbits(16), dport=rng.getrandbits(16),
                     payload=rng.randbytes(n), **kw)


@cocotb.test()
async def test_vlan_and_every_ihl(dut):
    """UDP with and without a tag at every IHL from 5 to 15."""
    await start(dut)
    rng = random.Random(10)
    for vlan in (None, 0x123):
        for ihl in range(5, 16):
            for n in (1, 7, 8, 9, 33, 200):
                f = _udp(rng, n, vlan=vlan, ihl=ihl, note=f"vlan={vlan} ihl={ihl} n={n}")
                p = check(f, await send(dut, f))
                assert p.is_udp and p.ip_csum_ok and p.steer_ok
                assert (p.l4 + 8) % 8 in (2, 6)


@cocotb.test()
async def test_not_ip_and_not_udp(dut):
    """ARP, IPv6, TCP, tagged non-IP, IP with a bad version or IHL below 5."""
    await start(dut)
    rng = random.Random(11)
    frames = [arp_frame(rng), ipv6_frame(rng), tcp_frame(rng), tcp_frame(rng, vlan=9),
              tcp_frame(rng, ihl=9), raw_frame(0x88CC, rng.randbytes(50), vlan=3, note="lldp")]
    frames.append(ipv4_frame(src_ip=1, dst_ip=2, proto=PROTO_UDP, l4=rng.randbytes(40),
                             version=6, note="version 6 in an IPv4 ethertype"))
    bad_ihl = bytearray(_udp(rng, 30).data)
    bad_ihl[14] = 0x44
    frames.append(Frame(bytes(bad_ihl), note="ihl 4"))
    for f in frames:
        p = check(f, await send(dut, f))
        assert not p.is_udp


@cocotb.test()
async def test_fragments(dut):
    """More-fragments set, or a non-zero offset: IPv4 but not steerable UDP."""
    await start(dut)
    rng = random.Random(12)
    for ff in (0x2000, 0x0001, 0x00B9, 0x3FFF, 0x1F00):
        f = _udp(rng, 60, flags_frag=ff, note=f"flags_frag={ff:#x}")
        p = check(f, await send(dut, f))
        assert p.is_ipv4 and p.frag and not p.is_udp
    for ff in (0x0000, 0x4000, 0x8000):
        f = _udp(rng, 60, flags_frag=ff, note=f"flags_frag={ff:#x}")
        p = check(f, await send(dut, f))
        assert p.is_udp


@cocotb.test()
async def test_every_cut_length(dut):
    """A frame cut after any number of bytes is classified by what is there."""
    await start(dut)
    rng = random.Random(13)
    for vlan, ihl in ((None, 5), (5, 5), (None, 7), (5, 15)):
        full = _udp(rng, 40, vlan=vlan, ihl=ihl).data
        for n in range(1, len(full) + 1):
            f = Frame(full[:n], note=f"cut {n} of {len(full)} vlan={vlan} ihl={ihl}")
            check(f, await send(dut, f))


@cocotb.test()
async def test_length_fields(dut):
    """IP and UDP lengths that do not fit the frame or each other."""
    await start(dut)
    rng = random.Random(14)
    cases = [dict(udp_length=4), dict(udp_length=7), dict(udp_length=8),
             dict(udp_length=9), dict(udp_length=2000), dict(ip_total_len=20),
             dict(ip_total_len=19), dict(ip_total_len=1400), dict(udp_length=30),
             dict(ip_total_len=40, udp_length=30)]
    for kw in cases:
        for vlan in (None, 1):
            f = _udp(rng, 64, vlan=vlan, note=str(kw), **kw)
            check(f, await send(dut, f))
    # exact fit, no padding: the frame ends on the last payload byte
    for n in range(1, 40):
        f = _udp(rng, n, do_pad=False, note=f"unpadded n={n}")
        p = check(f, await send(dut, f))
        assert not p.len_err


@cocotb.test()
async def test_ip_checksum(dut):
    """Bad IPv4 header checksums are reported, with and without options."""
    await start(dut)
    rng = random.Random(15)
    for ihl in (5, 6, 11, 15):
        for bad in (False, True):
            f = _udp(rng, 50, ihl=ihl, ip_bad_csum=bad, note=f"ihl={ihl} bad={bad}")
            p = check(f, await send(dut, f))
            assert p.ip_csum_ok == (not bad)
    # options full of 0xFF push the sum through several end-around carries
    f = _udp(rng, 20, ihl=15, options=b"\xff" * 40, note="0xFF options")
    assert check(f, await send(dut, f)).ip_csum_ok


@cocotb.test()
async def test_idle_cycles_and_back_to_back(dut):
    """Idle cycles inside frames and no gap between them change nothing."""
    await start(dut)
    rng = random.Random(16)
    for i in range(400):
        kind = rng.randrange(5)
        if kind == 0:
            f = arp_frame(rng)
        elif kind == 1:
            f = tcp_frame(rng, ihl=rng.randrange(5, 16))
        else:
            f = _udp(rng, vlan=rng.choice((None, 2)), ihl=rng.randrange(5, 16),
                     udp_csum=rng.choice(("good", "bad", "zero")))
        f.fcs_err = rng.random() < 0.1
        check(f, await send(dut, f, rng, p_idle=rng.choice((0.0, 0.3)), gap=1))


@cocotb.test()
async def test_oversize_and_disable(dut):
    """Frames longer than max_len are flagged; frames that start while the
    parser is disabled never come out."""
    await start(dut, max_len=200)
    rng = random.Random(17)
    for n in (100, 158, 159, 400):
        f = _udp(rng, n, note=f"payload {n}")
        res = await send(dut, f)
        check(f, res, max_len=200)
    dut.en_i.value = 0
    f = _udp(rng, 40)
    from models.packets import to_beats
    for data, keep, last in to_beats(f.data):
        dut.s_tdata.value = data
        dut.s_tkeep.value = keep
        dut.s_tlast.value = int(last)
        dut.s_tvalid.value = 1
        await FallingEdge(dut.clk)
        assert not u(dut.beat_valid), "a frame got through while disabled"
        # enabling in the middle of a frame must not let the rest through
        dut.en_i.value = 1
    dut.s_tvalid.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)
        assert not u(dut.beat_valid) and not u(dut.frame_stb)
    f = _udp(rng, 40)
    check(f, await send(dut, f), max_len=200)


@pytest.mark.parser
def test_parser():
    run(toplevel="parse_tb", test_module="test_parser",
        sources=rtl("rx/rx_parser", "rx/rx_csum") + [harness("parse_tb")])
