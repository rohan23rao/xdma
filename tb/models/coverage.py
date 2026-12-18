"""Functional coverage: named bins, counted as the testbench sees them.

A bin is hit by what came out of the design (a completion, an accelerator
packet, a counter), not by what was sent in. The stress test builds one
Coverage, runs its traffic and calls check(); any empty bin that is not in
UNREACHABLE fails the test.
"""

from models.golden import STATUS_NAMES

FLOWS = 16
NUM_Q = 2

# The UDP payload starts at 14 (+4 with a tag) + 4*IHL + 8. Every term but
# the first is a multiple of 4, so the start lane is 2 or 6 and nothing else.
UNREACHABLE = {
    f"pay_off_{k}": "payload offset is 14 or 18 plus multiples of 4: lane 2 or 6 only"
    for k in (0, 1, 3, 4, 5, 7)
}


def all_bins(num_q: int = NUM_Q, flows: int = FLOWS) -> list:
    b = []
    b += [f"pay_off_{k}" for k in range(8)]
    b += ["vlan_yes", "vlan_no"]
    b += [f"ihl_{k}" for k in range(5, 16)]
    b += [f"status_{n}" for n in STATUS_NAMES]
    b += ["status_ip_csum_bad", "status_udp_csum_bad"]
    b += [f"drop_{r}" for r in ("buf_full", "no_desc", "accel_full", "fcs", "oversize")]
    b += [f"queue_{q}" for q in range(num_q)]
    b += [f"cpl_ring_wrap_q{q}" for q in range(num_q)]
    b += [f"desc_ring_wrap_q{q}" for q in range(num_q)]
    b += ["desc_empty_stall", "truncation", "udp_csum_zero_slow", "udp_csum_zero_accel"]
    b += ["accel_backpressure", "accel_bad", "accel_cut", "accel_empty"]
    b += [f"accel_tail_{k}" for k in range(1, 9)]
    b += [f"flow_hit_{e}" for e in range(flows)]
    b += ["flow_match_src", "flow_miss"]
    b += ["kind_arp", "kind_ipv6", "kind_tcp", "kind_frag", "kind_runt", "kind_giant"]
    b += ["burst_split_4k", "burst_16", "wr_outstanding_2", "irq_count", "irq_timer"]
    return b


class Coverage:
    def __init__(self, num_q: int = NUM_Q, flows: int = FLOWS):
        self.bins = {n: 0 for n in all_bins(num_q, flows)}

    def hit(self, name: str, n: int = 1):
        if name not in self.bins:
            raise KeyError(f"no coverage bin named {name}")
        self.bins[name] += n

    def missing(self) -> list:
        return [n for n, c in self.bins.items() if c == 0 and n not in UNREACHABLE]

    def check(self, log=None):
        hit = sum(1 for n, c in self.bins.items() if c)
        if log:
            log.info("coverage: %d of %d bins hit, %d documented unreachable",
                     hit, len(self.bins), len(UNREACHABLE))
        for n in UNREACHABLE:
            assert self.bins[n] == 0, f"bin {n} is listed as unreachable but was hit"
        miss = self.missing()
        assert not miss, f"empty coverage bins: {miss}"
        return hit

    # ---- samplers ----
    def packet(self, v, kind: str):
        """A packet came out. v is the golden Verdict; kind is "queue" or "accel"."""
        p = v.parsed
        if p.is_udp:
            self.hit(f"pay_off_{(p.l4 + 8) % 8}")
        if p.is_ipv4:
            self.hit(f"ihl_{p.ihl}")
        self.hit("vlan_yes" if p.vlan else "vlan_no")
        if v.flow_idx is not None:
            self.hit(f"flow_hit_{v.flow_idx}")
        elif p.is_udp:
            self.hit("flow_miss")
        note = getattr(v, "note", "")
        for k in ("arp", "ipv6", "tcp", "runt", "giant"):
            if note.startswith(k):
                self.hit(f"kind_{k}")
        if p.is_ipv4 and p.frag:
            self.hit("kind_frag")

    def completion(self, q: int, v, status: int):
        self.packet(v, "queue")
        self.hit(f"queue_{q}")
        for i, n in enumerate(STATUS_NAMES):
            if (status >> i) & 1:
                self.hit(f"status_{n}")
        p = v.parsed
        if p.is_ipv4 and not (status & 1):
            self.hit("status_ip_csum_bad")
        if p.is_udp and not p.udp_csum_zero and not (status & 2):
            self.hit("status_udp_csum_bad")
        if p.is_udp and p.udp_csum_zero:
            self.hit("udp_csum_zero_slow")
        if (status >> 5) & 1:
            self.hit("truncation")

    def accel(self, v, pkt: dict):
        self.packet(v, "accel")
        if pkt["cut"]:
            self.hit("accel_cut")
            return
        if pkt["bad"]:
            self.hit("accel_bad")
        if len(pkt["data"]) == 0:
            self.hit("accel_empty")
        else:
            self.hit(f"accel_tail_{(len(pkt['data']) - 1) % 8 + 1}")
        if v.parsed.udp_csum_zero and not pkt["bad"]:
            self.hit("udp_csum_zero_accel")
