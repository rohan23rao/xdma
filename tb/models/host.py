"""Host side: register access and the driver's view of the rings.

AxiLite is a minimal AXI4-Lite master. Host is the driver model: it lays the
rings out in the memory model, posts descriptors, finds completions by their
phase bit without ever reading the hardware head, checks each one against
the golden model, and gives the buffer back.

Register addresses are the map in docs/interface.md.
"""

from collections import deque

from models.golden import ST_TRUNC, STATUS_NAMES

# global registers
REG_ID, REG_CTRL, REG_MAX_LEN, REG_AXI_LIMIT, REG_STATUS, REG_CYCLES = 0, 4, 8, 0xC, 0x10, 0x14
REG_EV = 0x040
EV_NAMES = ["rx_frames", "accel_pkts", "drop_buf_full", "drop_no_desc", "drop_accel_full",
            "drop_fcs", "drop_oversize", "axi_wr_beats", "axi_rd_beats", "trunc_pkts",
            "stalls"]
# per queue, offset from 0x100 + 0x40 * q
Q_DESC_BASE_LO, Q_DESC_BASE_HI, Q_DESC_SIZE, Q_DESC_TAIL, Q_DESC_HEAD = 0, 4, 8, 0xC, 0x10
Q_CPL_BASE_LO, Q_CPL_BASE_HI, Q_CPL_SIZE, Q_CPL_HEAD, Q_CPL_TAIL = 0x14, 0x18, 0x1C, 0x20, 0x24
Q_IRQ_CNT, Q_IRQ_TIMER, Q_CTRL, Q_PKTS, Q_BYTES = 0x28, 0x2C, 0x30, 0x34, 0x38
REG_FLOW = 0x400
REG_HIST_FAST, REG_HIST_SLOW = 0x800, 0x820


def qreg(q: int, off: int) -> int:
    return 0x100 + 0x40 * q + off


class AxiLite:
    """Queue of register operations, one on the bus at a time."""

    def __init__(self, dut, prefix="s_axil_"):
        g = lambda n: getattr(dut, prefix + n)
        self.awvalid, self.awaddr = g("awvalid"), g("awaddr")
        self.wvalid, self.wdata = g("wvalid"), g("wdata")
        self.bvalid, self.bready = g("bvalid"), g("bready")
        self.arvalid, self.araddr = g("arvalid"), g("araddr")
        self.rvalid, self.rready, self.rdata = g("rvalid"), g("rready"), g("rdata")
        self.ops = deque()         # ("w", addr, data, cb) / ("r", addr, None, cb)
        self.cur = None
        self.awvalid.value = 0
        self.wvalid.value = 0
        self.arvalid.value = 0
        self.awaddr.value = 0
        self.wdata.value = 0
        self.araddr.value = 0
        self.bready.value = 1
        self.rready.value = 1

    def write(self, addr: int, data: int, cb=None):
        self.ops.append(("w", addr, data & 0xFFFFFFFF, cb))

    def read(self, addr: int, cb):
        self.ops.append(("r", addr, None, cb))

    def busy(self) -> bool:
        return bool(self.ops) or self.cur is not None

    def tick(self):
        if self.cur is not None:
            kind, _, _, cb = self.cur
            if kind == "w" and int(self.bvalid.value):
                # the response is up, so the request was taken at the last edge
                self.awvalid.value = 0
                self.wvalid.value = 0
                self.cur = None
                if cb:
                    cb()
            elif kind == "r" and int(self.rvalid.value):
                self.arvalid.value = 0
                self.cur = None
                cb(int(self.rdata.value))
            return
        if self.ops:
            self.cur = self.ops.popleft()
            kind, addr, data, _ = self.cur
            if kind == "w":
                self.awaddr.value = addr
                self.wdata.value = data
                self.awvalid.value = 1
                self.wvalid.value = 1
            else:
                self.araddr.value = addr
                self.arvalid.value = 1


class HostQueue:
    """One RX queue as the driver sees it."""

    def __init__(self, q, desc_base, desc_size_log2, cpl_base, cpl_size_log2,
                 buf_base, buf_len, n_bufs, buf_stride=None):
        self.q = q
        self.desc_base = desc_base
        self.desc_log2 = desc_size_log2
        self.cpl_base = cpl_base
        self.cpl_log2 = cpl_size_log2
        self.buf_len = buf_len
        stride = buf_stride or ((buf_len + 4095) // 4096) * 4096
        self.free = deque(buf_base + i * stride for i in range(n_bufs))
        self.posted = deque()      # (addr, len, cookie) in ring order
        self.desc_tail = 0         # descriptors posted, free-running 16 bit
        self.cpl_next = 0          # completions consumed, free-running 16 bit
        self.cookie = 0
        self.expected = deque()    # Verdicts the golden model routed here
        self.received = 0
        self.wraps = 0
        self.matched = []


class Host:
    def __init__(self, tb, mem, axil, *, poll_every=1, ack_every=1, repost=True,
                 use_irq=False):
        self.tb = tb
        self.mem = mem
        self.axil = axil
        self.queues = {}
        self.poll_every = poll_every   # cycles between looks at the rings
        self.ack_every = ack_every     # completions per consumed-index write
        self.repost = repost           # give buffers back as they are consumed
        self.use_irq = use_irq         # only look at a ring while its irq is up
        self.cycle = 0
        self.dropped = 0               # expected packets that never completed
        self.on_completion = None      # called (queue, verdict, entry dict)
        self.paused = False
        self.pending_ack = {}

    # ---- setup ----
    def add_queue(self, hq: HostQueue, *, drop_en=False, irq_en=False, irq_cnt=1,
                  irq_timer=0, post=None):
        self.queues[hq.q] = hq
        self.pending_ack[hq.q] = 0
        w = self.axil.write
        w(qreg(hq.q, Q_DESC_BASE_LO), hq.desc_base & 0xFFFFFFFF)
        w(qreg(hq.q, Q_DESC_BASE_HI), hq.desc_base >> 32)
        w(qreg(hq.q, Q_DESC_SIZE), hq.desc_log2)
        w(qreg(hq.q, Q_CPL_BASE_LO), hq.cpl_base & 0xFFFFFFFF)
        w(qreg(hq.q, Q_CPL_BASE_HI), hq.cpl_base >> 32)
        w(qreg(hq.q, Q_CPL_SIZE), hq.cpl_log2)
        w(qreg(hq.q, Q_IRQ_CNT), irq_cnt)
        w(qreg(hq.q, Q_IRQ_TIMER), irq_timer)
        w(qreg(hq.q, Q_CTRL), 1 | (int(drop_en) << 1) | (int(irq_en) << 2))
        self.post(hq.q, len(hq.free) if post is None else post)

    def post(self, q: int, n: int):
        """Write up to n descriptors and move the tail past them."""
        hq = self.queues[q]
        size = 1 << hq.desc_log2
        done = 0
        while done < n and hq.free and len(hq.posted) < size:
            addr = hq.free.popleft()
            slot = hq.desc_tail & (size - 1)
            cookie = hq.cookie
            hq.cookie = (hq.cookie + 1) & 0xFFFF
            entry = (addr.to_bytes(8, "little") + hq.buf_len.to_bytes(4, "little") +
                     cookie.to_bytes(4, "little"))
            self.mem.write(hq.desc_base + 16 * slot, entry)
            hq.posted.append((addr, hq.buf_len, cookie))
            hq.desc_tail = (hq.desc_tail + 1) & 0xFFFF
            done += 1
        if done:
            self.axil.write(qreg(q, Q_DESC_TAIL), hq.desc_tail)
        return done

    # ---- runtime ----
    def tick(self):
        self.cycle += 1
        if self.paused or self.cycle % self.poll_every:
            return
        for q, hq in self.queues.items():
            if self.use_irq and not (int(self.tb.dut.irq.value) >> q) & 1:
                continue
            while self._poll_one(hq):
                pass
            if self.pending_ack[q] and (self.pending_ack[q] >= self.ack_every or self.use_irq):
                self.ack(q)

    def ack(self, q: int):
        self.pending_ack[q] = 0
        self.axil.write(qreg(q, Q_CPL_TAIL), self.queues[q].cpl_next)

    def _poll_one(self, hq: HostQueue) -> bool:
        size = 1 << hq.cpl_log2
        slot = hq.cpl_next & (size - 1)
        # phase is 1 on the first pass over the ring, 0 on the second, ...
        want = 1 - ((hq.cpl_next >> hq.cpl_log2) & 1)
        raw = self.mem.read(hq.cpl_base + 16 * slot, 16)
        if raw[15] >> 7 != want:
            return False
        e = dict(len=int.from_bytes(raw[0:2], "little"),
                 status=int.from_bytes(raw[2:4], "little"),
                 flow_id=int.from_bytes(raw[4:6], "little"),
                 queue=raw[6],
                 ts=int.from_bytes(raw[8:12], "little"),
                 cookie=int.from_bytes(raw[12:14], "little"),
                 slot=slot, cycle=self.cycle)
        assert raw[7] == 0 and (int.from_bytes(raw[14:16], "little") & 0x7FFF) == 0, \
            f"q{hq.q}: reserved completion bits set: {raw.hex()}"
        self._check(hq, e)
        hq.cpl_next = (hq.cpl_next + 1) & 0xFFFF
        if hq.cpl_next & (size - 1) == 0:
            hq.wraps += 1
        hq.received += 1
        self.pending_ack[hq.q] += 1
        return True

    def _check(self, hq: HostQueue, e: dict):
        q = hq.q
        assert hq.posted, f"q{q}: completion with no descriptor posted"
        addr, buf_len, cookie = hq.posted.popleft()
        assert e["queue"] == q, f"q{q}: completion says queue {e['queue']}"
        assert e["cookie"] == cookie, \
            f"q{q}: completion cookie {e['cookie']:#x}, descriptor in ring order has {cookie:#x}"
        wr = min(e["len"], buf_len)
        got = self.mem.read(addr, wr)
        # the completion is visible, so the data has to be there already
        skipped = 0
        while hq.expected:
            v = hq.expected.popleft()
            want_status = v.status | (ST_TRUNC if len(v.data) > buf_len else 0)
            if (len(v.data) == e["len"] and v.data[:wr] == got and
                    want_status == e["status"] and v.flow_id == e["flow_id"]):
                break
            skipped += 1
            self.tb.note_missing(v)
        else:
            raise AssertionError(
                f"q{q}: completion len={e['len']} status={self._st(e['status'])} "
                f"flow={e['flow_id']} matches no expected packet; buffer {addr:#x} "
                f"holds {got[:32].hex()}...")
        self.dropped += skipped
        e["verdict"] = v
        e["trunc"] = bool(e["status"] & ST_TRUNC)
        e["buf_addr"] = addr
        if self.tb.keep_matched:
            hq.matched.append(e)
        if self.on_completion:
            self.on_completion(q, v, e)
        hq.free.append(addr)
        if self.repost:
            self.post(q, 1)

    @staticmethod
    def _st(s: int) -> str:
        return "|".join(n for i, n in enumerate(STATUS_NAMES) if (s >> i) & 1) or "0"

    def outstanding(self) -> int:
        return sum(len(hq.expected) for hq in self.queues.values())
