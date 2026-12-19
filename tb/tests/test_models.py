"""The frame builder and the reference model, checked against numbers worked
out by hand or by a second, differently written calculation. No simulator.
Everything else in the testbench trusts these two files."""

import random

from models.golden import parse
from models.packets import csum16, ip4, udp_frame


def slow_sum(data: bytes) -> int:
    """Ones' complement sum one word at a time with the carry wrapped at once.
    Written differently from csum16 on purpose."""
    s = 0
    for i in range(0, len(data), 2):
        hi = data[i]
        lo = data[i + 1] if i + 1 < len(data) else 0
        s += (hi << 8) | lo
        if s > 0xFFFF:
            s -= 0xFFFF
    return s


def test_csum_textbook_header():
    # the IPv4 header example every checksum write-up uses; its checksum
    # field is 0xB861
    hdr = bytes.fromhex("4500 0073 0000 4000 4011 0000 c0a8 0001 c0a8 00c7")
    assert csum16(hdr) ^ 0xFFFF == 0xB861
    full = bytes.fromhex("4500 0073 0000 4000 4011 b861 c0a8 0001 c0a8 00c7")
    assert csum16(full) == 0xFFFF


def test_csum_against_second_implementation():
    rng = random.Random(1)
    for _ in range(2000):
        d = rng.randbytes(rng.randrange(1, 80))
        if not any(d):
            continue
        assert csum16(d) == slow_sum(d), d.hex()
    assert csum16(b"\xff\xff\x00\x01") == 1
    assert csum16(b"\xff") == 0xFF00


def test_frame_layout_by_hand():
    f = udp_frame(src_ip="10.0.0.1", dst_ip="10.0.0.2", sport=0x1234, dport=0x5678,
                  payload=b"hello world, this is a payload")
    d = f.data
    assert d[12:14] == b"\x08\x00"
    assert d[14] == 0x45 and d[23] == 17
    assert d[26:30] == bytes([10, 0, 0, 1]) and d[30:34] == bytes([10, 0, 0, 2])
    assert d[34:38] == bytes.fromhex("12345678")
    ulen = int.from_bytes(d[38:40], "big")
    assert ulen == 8 + 30
    assert d[42:42 + 30] == b"hello world, this is a payload"
    # IP header sums to 0xFFFF; so does pseudo-header + UDP
    assert slow_sum(d[14:34]) == 0xFFFF
    pseudo = d[26:34] + bytes([0, 17]) + d[38:40]
    assert slow_sum(pseudo + d[34:34 + ulen]) == 0xFFFF


def test_parse_round_trip():
    rng = random.Random(2)
    for _ in range(600):
        vlan = rng.choice([None, rng.randrange(1, 4095)])
        opts = rng.randbytes(4 * rng.randrange(0, 11))
        pay = rng.randbytes(rng.randrange(0, 200))
        src, dst = rng.getrandbits(32), rng.getrandbits(32)
        sp, dp = rng.getrandbits(16), rng.getrandbits(16)
        f = udp_frame(src_ip=src, dst_ip=dst, sport=sp, dport=dp, payload=pay,
                      vlan=vlan, ihl=5 + len(opts) // 4, options=opts)
        p = parse(f.data)
        assert p.is_ipv4 and p.is_udp and not p.frag and not p.len_err
        assert p.vlan == (vlan is not None)
        assert p.ihl == 5 + len(opts) // 4
        assert p.l4 == (18 if vlan is not None else 14) + 20 + len(opts)
        assert (p.src_ip, p.dst_ip, p.sport, p.dport) == (src, dst, sp, dp)
        assert p.payload == pay and p.ulen == 8 + len(pay)
        assert p.ip_csum_ok and p.udp_sum_ok
        # the payload always starts at 2 or 6 mod 8
        assert (p.l4 + 8) % 8 in (2, 6)


def test_parse_sees_damage():
    rng = random.Random(3)
    for _ in range(400):
        pay = rng.randbytes(rng.randrange(20, 100))
        f = udp_frame(src_ip=ip4("10.1.1.1"), dst_ip=ip4("10.1.1.2"), sport=7, dport=9,
                      payload=pay)
        d = bytearray(f.data)
        # one bit in the IP header: the header checksum must fail
        i = rng.randrange(14, 34)
        d[i] ^= 1 << rng.randrange(8)
        assert not parse(bytes(d)).ip_csum_ok
        # one bit in the payload: the UDP sum must fail
        d = bytearray(f.data)
        i = rng.randrange(42, 42 + len(pay))
        d[i] ^= 1 << rng.randrange(8)
        assert not parse(bytes(d)).udp_sum_ok
