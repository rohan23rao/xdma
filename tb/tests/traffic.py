"""Random traffic for the system, stress and soak tests.

Traffic builds one frame per call from weighted kinds. It knows the flow
table only to aim frames at it; what should happen to each frame is still
decided by the golden model, never here.
"""

import random

from models.golden import FlowEntry
from models.packets import (Frame, arp_frame, ip4, ipv6_frame, raw_frame, runt_frame,
                            tcp_frame, udp_frame)

DEFAULT_WEIGHTS = dict(
    udp=60,           # good UDP, aimed at a flow entry or at none
    udp_bad_csum=3,
    udp_zero_csum=3,
    ip_bad_csum=2,
    fcs=2,
    frag=2,
    len_err=2,
    trailer=2,
    cut=1,            # frame ends right after the UDP header
    arp=2,
    ipv6=2,
    tcp=3,
    runt=1,
    giant=1,
    other=1,
)

SIZES_SMALL = (1, 2, 3, 4, 5, 6, 7, 8, 9, 15, 16, 17, 18, 22, 26, 31, 32, 33)


def stress_flows(num_q: int = 2) -> list:
    """Sixteen entries: accelerator and queue actions, two source-matched
    entries that sit in front of a plain entry with the same destination."""
    f = []
    for i in range(16):
        dst = ip4("10.1.0.0") + (i // 2)
        port = 4000 + i
        e = FlowEntry(dst_ip=dst, dst_port=port, flow_id=0x100 + i,
                      to_accel=(i % 3 != 2), queue=(i % num_q))
        f.append(e)
    # entries 4 and 9 match on source too and shadow entries 5 and 10 for
    # that one source
    f[4] = FlowEntry(dst_ip=f[5].dst_ip, dst_port=f[5].dst_port, src_ip=ip4("10.7.7.7"),
                     match_src=True, to_accel=False, queue=num_q - 1, flow_id=0x104)
    f[9] = FlowEntry(dst_ip=f[10].dst_ip, dst_port=f[10].dst_port, src_ip=ip4("10.8.8.8"),
                     match_src=True, to_accel=True, flow_id=0x109)
    return f


class Traffic:
    def __init__(self, rng: random.Random, flows: list, *, weights: dict | None = None,
                 max_len: int = 1518, max_payload: int = 1472, p_vlan: float = 0.3,
                 p_opts: float = 0.3, p_hit: float = 0.85, size_bias: str = "mixed"):
        self.rng = rng
        self.flows = [e for e in flows if e is not None]
        w = dict(DEFAULT_WEIGHTS)
        w.update(weights or {})
        self.kinds = [k for k, v in w.items() if v > 0]
        self.weights = [w[k] for k in self.kinds]
        self.max_len = max_len
        self.max_payload = max_payload
        self.p_vlan = p_vlan
        self.p_opts = p_opts
        self.p_hit = p_hit
        self.size_bias = size_bias

    # ---- pieces ----
    def _payload_len(self, room: int) -> int:
        r = self.rng
        room = max(1, room)
        if self.size_bias == "small":
            return min(room, r.choice(SIZES_SMALL + (r.randrange(1, 120),)))
        x = r.random()
        if x < 0.35:
            return min(room, r.choice(SIZES_SMALL))
        if x < 0.75:
            return min(room, r.randrange(1, 300))
        if x < 0.93:
            return r.randrange(1, room + 1)
        return room - r.randrange(0, min(room, 9))

    def _addr(self):
        """(src_ip, dst_ip, dport): aimed at a flow entry most of the time."""
        r = self.rng
        if self.flows and r.random() < self.p_hit:
            e = r.choice(self.flows)
            if e.match_src:
                src = e.src_ip if r.random() < 0.8 else r.getrandbits(32)
            else:
                # sometimes the source a source-matched entry is waiting for
                src = r.choice([x.src_ip for x in self.flows if x.match_src] or [1]) \
                    if r.random() < 0.15 else r.getrandbits(32)
            return src, e.dst_ip, e.dst_port
        if self.flows and r.random() < 0.5:
            # near miss: right address, wrong port, or the other way round
            e = r.choice(self.flows)
            if r.random() < 0.5:
                return r.getrandbits(32), e.dst_ip, (e.dst_port + 1000) & 0xFFFF
            return r.getrandbits(32), e.dst_ip ^ 0x100, e.dst_port
        return r.getrandbits(32), r.getrandbits(32), r.getrandbits(16)

    def _udp(self, note: str, **kw) -> Frame:
        r = self.rng
        vlan = r.getrandbits(12) if r.random() < self.p_vlan else None
        ihl = r.randrange(6, 16) if r.random() < self.p_opts else 5
        hdr = 14 + (4 if vlan is not None else 0) + 4 * ihl + 8
        extra = len(kw.get("trailer", b""))
        room = min(self.max_payload, self.max_len - hdr - extra)
        n = kw.pop("n", None) or self._payload_len(room)
        src, dst, dport = self._addr()
        return udp_frame(src_ip=src, dst_ip=dst, sport=r.getrandbits(16), dport=dport,
                         payload=r.randbytes(n), vlan=vlan, ihl=ihl, note=note, **kw)

    # ---- one frame ----
    def frame(self) -> Frame:
        r = self.rng
        k = r.choices(self.kinds, self.weights)[0]
        if k == "udp":
            return self._udp("udp")
        if k == "udp_bad_csum":
            return self._udp("udp bad csum", udp_csum="bad")
        if k == "udp_zero_csum":
            return self._udp("udp zero csum", udp_csum="zero")
        if k == "ip_bad_csum":
            return self._udp("ip bad csum", ip_bad_csum=True)
        if k == "fcs":
            return self._udp("fcs", fcs_err=True)
        if k == "frag":
            ff = r.choice((0x2000, 0x0001, 0x00B9, 0x2040))
            return self._udp("frag", flags_frag=ff)
        if k == "len_err":
            n = r.randrange(1, 200)
            what = r.randrange(4)
            if what == 0:      # UDP length longer than the datagram
                return self._udp("len udp long", n=n, udp_length=8 + n + r.randrange(1, 40))
            if what == 1:      # UDP length shorter than a header
                return self._udp("len udp short", n=n, udp_length=r.randrange(0, 8))
            if what == 2:      # IP total length longer than the frame
                return self._udp("len ip long", n=n + 30,
                                 ip_total_len=20 + 8 + n + 30 + r.randrange(1, 60))
            return self._udp("len udp 8", n=n, udp_length=8)
        if k == "trailer":
            return self._udp("trailer", n=r.randrange(1, 200),
                             trailer=r.randbytes(r.randrange(1, 24)))
        if k == "cut":
            f = self._udp("cut", n=r.randrange(8, 64))
            vlan = f.data[12:14] == b"\x81\x00"
            l3 = 18 if vlan else 14
            l4 = l3 + 4 * (f.data[l3] & 0xF)
            return Frame(f.data[:l4 + 8 + r.choice((0, 0, 1, 3))], False, "cut")
        if k == "arp":
            return arp_frame(r)
        if k == "ipv6":
            return ipv6_frame(r, r.randrange(40, 400))
        if k == "tcp":
            return tcp_frame(r, r.randrange(20, 600),
                             vlan=r.getrandbits(12) if r.random() < self.p_vlan else None)
        if k == "runt":
            return runt_frame(r, r.randrange(1, 60))
        if k == "giant":
            if r.random() < 0.5:
                # a UDP giant: on the fast path it comes out flagged
                src, dst, dport = self._addr()
                return udp_frame(src_ip=src, dst_ip=dst, sport=1, dport=dport, note="giant",
                                 payload=r.randbytes(self.max_len - 42 + r.randrange(1, 300)))
            f = raw_frame(0x0800 if r.random() < 0.5 else 0x88B5,
                          r.randbytes(self.max_len - 14 + r.randrange(1, 300)))
            return Frame(f.data, False, "giant")
        # unknown ethertype, or IPv4 with a bad version or header length
        what = r.randrange(3)
        if what == 0:
            return raw_frame(0x88B5, r.randbytes(r.randrange(1, 300)), note="other etype",
                             vlan=r.getrandbits(12) if r.random() < 0.3 else None)
        if what == 1:
            f = bytearray(self._udp("other ihl").data)
            l3 = 18 if f[12:14] == b"\x81\x00" else 14
            f[l3] = 0x40 | r.randrange(0, 5)
            return Frame(bytes(f), False, "other ihl")
        f = bytearray(self._udp("other version").data)
        l3 = 18 if f[12:14] == b"\x81\x00" else 14
        f[l3] = (r.choice((5, 6, 0)) << 4) | (f[l3] & 0xF)
        return Frame(bytes(f), False, "other version")
