"""Checksums against a Python reference, with random data.

The IPv4 header checksum (in rx_parser) and the UDP checksum (rx_csum) are
both ones' complement sums; what goes wrong in practice is the carry, the odd
last byte, padding after the datagram, and where the sum starts and stops."""

import random
import struct

import cocotb
import pytest

from models.packets import Frame, csum16, udp_frame
from parse_util import check, send, start
from runner import harness, rtl, run


def _udp(rng, payload, **kw):
    return udp_frame(src_ip=rng.getrandbits(32), dst_ip=rng.getrandbits(32),
                     sport=rng.getrandbits(16), dport=rng.getrandbits(16),
                     payload=payload, **kw)


@cocotb.test()
async def test_random_good_and_bad(dut):
    """2000 random datagrams: good, corrupted and zero checksums."""
    await start(dut)
    rng = random.Random(20)
    for _ in range(2000):
        cs = rng.choice(("good", "good", "bad", "zero"))
        f = _udp(rng, rng.randbytes(rng.randrange(1, 300)),
                 vlan=rng.choice((None, 77)), ihl=rng.randrange(5, 16), udp_csum=cs)
        p = check(f, await send(dut, f, rng, p_idle=rng.choice((0, 0, 0.2))))
        assert p.udp_sum_ok == (cs == "good")


@cocotb.test()
async def test_every_length_and_alignment(dut):
    """Every payload length from 1 to 80, both header alignments: the odd
    last byte and the last-beat mask."""
    await start(dut)
    rng = random.Random(21)
    for vlan in (None, 1):
        for n in range(1, 81):
            for pad in (True, False):
                f = _udp(rng, rng.randbytes(n), vlan=vlan, do_pad=pad,
                         note=f"n={n} vlan={vlan} pad={pad}")
                assert check(f, await send(dut, f)).udp_sum_ok


@cocotb.test()
async def test_carries(dut):
    """Payloads of 0xFF and of alternating words force the end-around carry
    on every beat."""
    await start(dut)
    rng = random.Random(22)
    for n in (2, 8, 64, 65, 513, 1472):
        for fill in (b"\xff", b"\xff\x00", b"\x80\x00", b"\xff\xfe"):
            payload = (fill * n)[:n]
            f = _udp(rng, payload, note=f"fill={fill.hex()} n={n}")
            assert check(f, await send(dut, f)).udp_sum_ok


@cocotb.test()
async def test_single_bit_errors(dut):
    """One flipped bit anywhere in the datagram or the addresses is caught."""
    await start(dut)
    rng = random.Random(23)
    base = _udp(rng, rng.randbytes(90), vlan=5, ihl=6).data
    l3 = 18
    l4 = l3 + 24
    for pos in list(range(l3 + 12, l3 + 20)) + list(range(l4, l4 + 98)):
        d = bytearray(base)
        d[pos] ^= 1 << rng.randrange(8)
        if l3 + 12 <= pos < l3 + 20:
            # keep the IP header checksum right, so only the UDP sum can complain
            d[l3 + 10:l3 + 12] = b"\x00\x00"
            c = (~csum16(bytes(d[l3:l4]))) & 0xFFFF
            d[l3 + 10:l3 + 12] = struct.pack("!H", c)
        f = Frame(bytes(d), note=f"bit flip at byte {pos}")
        p = check(f, await send(dut, f))
        if l4 + 4 <= pos < l4 + 6:
            continue        # the length field: caught as a length error instead
        assert p.is_udp and not p.udp_sum_ok, f.note


@cocotb.test()
async def test_trailer_not_summed(dut):
    """Bytes after the datagram (Ethernet padding, or junk) are not part of
    the checksum."""
    await start(dut)
    rng = random.Random(24)
    for n in (1, 5, 17, 18, 19, 100):
        for extra in (1, 3, 8, 23):
            f = _udp(rng, rng.randbytes(n), trailer=rng.randbytes(extra),
                     note=f"n={n} trailer={extra}")
            assert check(f, await send(dut, f)).udp_sum_ok


@pytest.mark.unit
def test_csum():
    run(toplevel="parse_tb", test_module="test_unit_csum",
        sources=rtl("rx/rx_parser", "rx/rx_csum") + [harness("parse_tb")])
