"""Frame builder: Ethernet II, 802.1Q, IPv4 with options, UDP.

Frames are bytes as the MAC presents them, FCS stripped. Everything is built
by hand so a test can break exactly one thing: a checksum, a length field,
the ethertype.
"""

import random
import struct
from dataclasses import dataclass

ETYPE_IPV4 = 0x0800
ETYPE_VLAN = 0x8100
ETYPE_ARP = 0x0806
ETYPE_IPV6 = 0x86DD
PROTO_UDP = 17
PROTO_TCP = 6
MIN_FRAME = 60   # 64 on the wire, less the FCS


@dataclass
class Frame:
    data: bytes
    fcs_err: bool = False
    note: str = ""

    def __len__(self):
        return len(self.data)


def csum16(data: bytes) -> int:
    """Ones' complement sum of big-endian 16-bit words, folded to 16 bits."""
    if len(data) & 1:
        data = data + b"\x00"
    s = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return s


def ip4(a: str | int) -> int:
    if isinstance(a, int):
        return a
    p = [int(x) for x in a.split(".")]
    return (p[0] << 24) | (p[1] << 16) | (p[2] << 8) | p[3]


def eth_header(dst: bytes, src: bytes, etype: int, vlan: int | None = None) -> bytes:
    h = dst + src
    if vlan is not None:
        h += struct.pack("!HH", ETYPE_VLAN, vlan & 0xFFFF)
    return h + struct.pack("!H", etype)


def ipv4_header(src: int, dst: int, proto: int, payload_len: int, *,
                ihl: int = 5, options: bytes | None = None, ident: int = 0,
                flags_frag: int = 0x4000, ttl: int = 64, total_len: int | None = None,
                bad_csum: bool = False, version: int = 4) -> bytes:
    if options is None:
        options = bytes((1,) * (4 * (ihl - 5)))      # NOP padding
    assert len(options) == 4 * (ihl - 5)
    if total_len is None:
        total_len = 4 * ihl + payload_len
    h = struct.pack("!BBHHHBBHII", (version << 4) | ihl, 0, total_len, ident,
                    flags_frag, ttl, proto, 0, src, dst) + options
    c = (~csum16(h)) & 0xFFFF
    if bad_csum:
        c ^= 0x0101
    return h[:10] + struct.pack("!H", c) + h[12:]


def udp_header(src_ip: int, dst_ip: int, sport: int, dport: int, payload: bytes, *,
               csum: str = "good", length: int | None = None) -> bytes:
    """csum: "good", "bad" or "zero" (sender did not compute one)."""
    ulen = 8 + len(payload) if length is None else length
    if csum == "zero":
        c = 0
    else:
        pseudo = struct.pack("!IIBBH", src_ip, dst_ip, 0, PROTO_UDP, ulen)
        h0 = struct.pack("!HHHH", sport, dport, ulen, 0)
        c = (~csum16(pseudo + h0 + payload)) & 0xFFFF
        if c == 0:
            c = 0xFFFF      # RFC 768: a computed zero is sent as all ones
        if csum == "bad":
            c ^= 0x0180
            if c == 0:
                c = 0x0001
    return struct.pack("!HHHH", sport, dport, ulen, c)


def pad(frame: bytes, minimum: int = MIN_FRAME) -> bytes:
    return frame + bytes(max(0, minimum - len(frame)))


def udp_frame(*, src_ip, dst_ip, sport: int, dport: int, payload: bytes,
              dst_mac: bytes = b"\x02\x00\x00\x00\x00\x01",
              src_mac: bytes = b"\x02\x00\x00\x00\x00\x02",
              vlan: int | None = None, ihl: int = 5, options: bytes | None = None,
              udp_csum: str = "good", ip_bad_csum: bool = False,
              flags_frag: int = 0x4000, udp_length: int | None = None,
              ip_total_len: int | None = None, fcs_err: bool = False,
              do_pad: bool = True, trailer: bytes = b"", note: str = "") -> Frame:
    src_ip, dst_ip = ip4(src_ip), ip4(dst_ip)
    udp = udp_header(src_ip, dst_ip, sport, dport, payload, csum=udp_csum,
                     length=udp_length)
    ip = ipv4_header(src_ip, dst_ip, PROTO_UDP, 8 + len(payload), ihl=ihl,
                     options=options, flags_frag=flags_frag,
                     total_len=ip_total_len, bad_csum=ip_bad_csum)
    f = eth_header(dst_mac, src_mac, ETYPE_IPV4, vlan) + ip + udp + payload + trailer
    return Frame(pad(f) if do_pad else f, fcs_err, note)


def ipv4_frame(*, src_ip, dst_ip, proto: int, l4: bytes, vlan: int | None = None,
               ihl: int = 5, flags_frag: int = 0x4000, bad_csum: bool = False,
               version: int = 4, fcs_err: bool = False, note: str = "") -> Frame:
    ip = ipv4_header(ip4(src_ip), ip4(dst_ip), proto, len(l4), ihl=ihl,
                     flags_frag=flags_frag, bad_csum=bad_csum, version=version)
    f = eth_header(b"\x02\x00\x00\x00\x00\x01", b"\x02\x00\x00\x00\x00\x02",
                   ETYPE_IPV4, vlan) + ip + l4
    return Frame(pad(f), fcs_err, note)


def raw_frame(etype: int, payload: bytes, *, vlan: int | None = None,
              fcs_err: bool = False, do_pad: bool = True, note: str = "") -> Frame:
    f = eth_header(b"\xff" * 6, b"\x02\x00\x00\x00\x00\x02", etype, vlan) + payload
    return Frame(pad(f) if do_pad else f, fcs_err, note)


def arp_frame(rng: random.Random) -> Frame:
    return raw_frame(ETYPE_ARP, rng.randbytes(28), note="arp")


def ipv6_frame(rng: random.Random, n: int = 60) -> Frame:
    return raw_frame(ETYPE_IPV6, rng.randbytes(n), note="ipv6")


def tcp_frame(rng: random.Random, n: int = 40, **kw) -> Frame:
    return ipv4_frame(src_ip=rng.getrandbits(32), dst_ip=rng.getrandbits(32),
                      proto=PROTO_TCP, l4=rng.randbytes(n), note="tcp", **kw)


def runt_frame(rng: random.Random, n: int) -> Frame:
    """n bytes cut from the front of a valid UDP frame."""
    f = udp_frame(src_ip=rng.getrandbits(32), dst_ip=rng.getrandbits(32),
                  sport=rng.getrandbits(16), dport=rng.getrandbits(16),
                  payload=rng.randbytes(64))
    return Frame(f.data[:n], False, f"runt {n}")


def frame_of_size(rng: random.Random, wire_size: int, *, src_ip, dst_ip, sport: int,
                  dport: int, vlan: int | None = None, ihl: int = 5, **kw) -> Frame:
    """A UDP frame that is wire_size bytes on the wire, FCS included."""
    hdr = 14 + (4 if vlan is not None else 0) + 4 * ihl + 8
    n = wire_size - 4 - hdr
    assert n >= 0, "frame size too small for the headers"
    return udp_frame(src_ip=src_ip, dst_ip=dst_ip, sport=sport, dport=dport,
                     payload=rng.randbytes(n), vlan=vlan, ihl=ihl, **kw)


def to_beats(data: bytes) -> list:
    """(tdata, tkeep, tlast) per 64-bit beat, byte 0 in lane 0."""
    out = []
    n = len(data)
    for off in range(0, n, 8):
        chunk = data[off:off + 8]
        keep = (1 << len(chunk)) - 1
        out.append((int.from_bytes(chunk, "little"), keep, off + 8 >= n))
    return out
