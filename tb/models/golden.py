"""Reference model: what the receive path should do with each frame.

parse() reads the frame bytes on its own, with the same definitions as
docs/interface.md, and classify() applies the flow table. Nothing here looks
at how the frame was built, so a malformed frame gets whatever verdict its
bytes deserve.
"""

from dataclasses import dataclass, field

from models.packets import ETYPE_IPV4, ETYPE_VLAN, PROTO_UDP, csum16

# completion status bits (nic_pkg::ST_*)
ST_IP_CSUM_OK = 1 << 0
ST_UDP_CSUM_OK = 1 << 1
ST_NOT_IP = 1 << 2
ST_NOT_UDP = 1 << 3
ST_FCS_ERR = 1 << 4
ST_TRUNC = 1 << 5
ST_FRAG = 1 << 6
ST_UDP_CSUM_NONE = 1 << 7
ST_LEN_ERR = 1 << 8
ST_VLAN = 1 << 9
ST_FLOW_HIT = 1 << 10
STATUS_NAMES = ["ip_csum_ok", "udp_csum_ok", "not_ip", "not_udp", "fcs_err", "trunc",
                "frag", "udp_csum_none", "len_err", "vlan", "flow_hit"]


@dataclass
class Parsed:
    n: int
    vlan: bool = False
    is_ipv4: bool = False
    is_udp: bool = False
    frag: bool = False
    ihl: int = 0
    l3: int = 14
    l4: int = 0
    ip_csum_ok: bool = False
    udp_csum_zero: bool = False
    udp_sum_ok: bool = False     # the sum itself, whatever the checksum field says
    len_err: bool = False
    steer_ok: bool = False
    src_ip: int = 0
    dst_ip: int = 0
    sport: int = 0
    dport: int = 0
    ulen: int = 0
    payload: bytes = b""


def parse(d: bytes) -> Parsed:
    n = len(d)
    p = Parsed(n=n)
    if n < 14:
        return p
    et = int.from_bytes(d[12:14], "big")
    p.vlan = et == ETYPE_VLAN
    p.l3 = 18 if p.vlan else 14
    if p.vlan:
        et_ip = n >= 18 and int.from_bytes(d[16:18], "big") == ETYPE_IPV4
    else:
        et_ip = et == ETYPE_IPV4
    if not et_ip or n <= p.l3:
        return p
    ver, p.ihl = d[p.l3] >> 4, d[p.l3] & 0xF
    if ver != 4 or p.ihl < 5 or n < p.l3 + 20:
        return p
    p.is_ipv4 = True
    l3 = p.l3
    ip_len = int.from_bytes(d[l3 + 2:l3 + 4], "big")
    ff = int.from_bytes(d[l3 + 6:l3 + 8], "big")
    p.frag = bool(ff & 0x3FFF)
    proto = d[l3 + 9]
    p.src_ip = int.from_bytes(d[l3 + 12:l3 + 16], "big")
    p.dst_ip = int.from_bytes(d[l3 + 16:l3 + 20], "big")
    p.l4 = l4 = l3 + 4 * p.ihl
    p.ip_csum_ok = n >= l4 and csum16(d[l3:l4]) == 0xFFFF
    p.len_err = l3 + ip_len > n or ip_len < 4 * p.ihl
    if proto != PROTO_UDP or p.frag or n < l4 + 8:
        return p
    p.is_udp = True
    p.sport = int.from_bytes(d[l4:l4 + 2], "big")
    p.dport = int.from_bytes(d[l4 + 2:l4 + 4], "big")
    p.ulen = int.from_bytes(d[l4 + 4:l4 + 6], "big")
    ucsum = int.from_bytes(d[l4 + 6:l4 + 8], "big")
    p.udp_csum_zero = ucsum == 0
    p.len_err = p.len_err or p.ulen < 8 or 4 * p.ihl + p.ulen > ip_len
    p.steer_ok = p.ulen > 8 and 4 * p.ihl + p.ulen <= ip_len
    if p.ulen >= 8 and n >= l4 + p.ulen:
        pseudo = (p.src_ip.to_bytes(4, "big") + p.dst_ip.to_bytes(4, "big") +
                  bytes([0, PROTO_UDP]) + p.ulen.to_bytes(2, "big"))
        p.udp_sum_ok = csum16(pseudo + d[l4:l4 + p.ulen]) == 0xFFFF
    p.payload = d[l4 + 8:l4 + max(p.ulen, 8)]
    return p


def status_of(p: Parsed, fcs_err: bool, hit: bool) -> int:
    s = 0
    if p.is_ipv4 and p.ip_csum_ok:
        s |= ST_IP_CSUM_OK
    if p.is_udp and not p.udp_csum_zero and p.udp_sum_ok and not p.len_err:
        s |= ST_UDP_CSUM_OK
    if not p.is_ipv4:
        s |= ST_NOT_IP
    if not p.is_udp:
        s |= ST_NOT_UDP
    if fcs_err:
        s |= ST_FCS_ERR
    if p.is_ipv4 and p.frag:
        s |= ST_FRAG
    if p.is_udp and p.udp_csum_zero:
        s |= ST_UDP_CSUM_NONE
    if p.len_err:
        s |= ST_LEN_ERR
    if p.vlan:
        s |= ST_VLAN
    if hit:
        s |= ST_FLOW_HIT
    return s


@dataclass
class FlowEntry:
    dst_ip: int
    dst_port: int
    src_ip: int = 0
    match_src: bool = False
    to_accel: bool = False
    queue: int = 0
    flow_id: int = 0
    valid: bool = True

    def word3(self) -> int:
        return ((self.flow_id << 16) | (self.queue << 4) | (int(self.to_accel) << 2) |
                (int(self.match_src) << 1) | int(self.valid))


@dataclass
class Verdict:
    """Where a frame goes and what should come out."""
    dest: str                      # "accel", "queue", "drop_fcs", "drop_oversize"
    queue: int = 0
    flow_id: int = 0
    flow_idx: int | None = None
    status: int = 0
    data: bytes = b""              # frame bytes (queue) or UDP payload (accel)
    bad: bool = False              # accel: discard flag
    parsed: Parsed | None = None


@dataclass
class Golden:
    flows: list = field(default_factory=list)   # FlowEntry or None, by index
    default_q: int = 0
    rx_all: bool = False
    max_len: int = 1518

    def lookup(self, p: Parsed):
        if not p.steer_ok:
            return None
        for i, e in enumerate(self.flows):
            if (e is not None and e.valid and e.dst_ip == p.dst_ip and
                    e.dst_port == p.dport and (not e.match_src or e.src_ip == p.src_ip)):
                return i
        return None

    def classify(self, data: bytes, fcs_err: bool) -> Verdict:
        p = parse(data)
        idx = self.lookup(p)
        e = self.flows[idx] if idx is not None else None
        oversize = p.n > self.max_len
        if e is not None and e.to_accel:
            bad = (fcs_err or oversize or p.len_err or not p.ip_csum_ok or
                   (not p.udp_csum_zero and not p.udp_sum_ok))
            return Verdict("accel", flow_id=e.flow_id, flow_idx=idx, bad=bad,
                           data=p.payload, parsed=p)
        q = e.queue if e is not None else self.default_q
        fid = e.flow_id if e is not None else 0
        v = Verdict("queue", queue=q, flow_id=fid, flow_idx=idx, data=data, parsed=p,
                    status=status_of(p, fcs_err, e is not None))
        if oversize:
            v.dest = "drop_oversize"
        elif fcs_err and not self.rx_all:
            v.dest = "drop_fcs"
        return v
