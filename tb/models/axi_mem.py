"""AXI4 slave memory model, written to be the least helpful legal slave.

- A write takes effect when its B response is issued, not when its W beats
  are accepted. B comes `latency` cycles (plus jitter) after the burst is
  complete, so two bursts can land in either order unless the master waited
  for the first B. Responses with the same ID stay in order.
- strict_aw: AWREADY stays low until the W channel has shown a beat for
  that burst. A master that holds W back until AW is accepted deadlocks.
- READY on AW, W and AR and VALID on B and R are throttled at random.
- Every burst is checked: INCR, full size, at most 16 beats, inside one
  4 KB page, WLAST on the last beat, payload stable while VALID waits.

One tick() per clock cycle, called between edges: it reads the master's
outputs for this cycle and drives the slave's.
"""

import random
from collections import deque


class SparseMem:
    def __init__(self):
        self.pages = {}

    def _page(self, addr):
        pg = self.pages.get(addr >> 12)
        if pg is None:
            pg = self.pages[addr >> 12] = bytearray(4096)
        return pg

    def write(self, addr: int, data: bytes):
        for i, b in enumerate(data):
            self._page(addr + i)[(addr + i) & 0xFFF] = b

    def read(self, addr: int, n: int) -> bytes:
        return bytes(self._page(addr + i)[(addr + i) & 0xFFF] for i in range(n))

    def write_word(self, addr: int, data: int, strb: int):
        pg = self._page(addr)
        off = addr & 0xFFF
        for i in range(8):
            if (strb >> i) & 1:
                pg[off + i] = (data >> (8 * i)) & 0xFF

    def read_word(self, addr: int) -> int:
        pg = self._page(addr)
        off = addr & 0xFFF
        return int.from_bytes(pg[off:off + 8], "little")


class AxiMem:
    def __init__(self, dut, prefix="m_axi_", *, latency=50, jitter=8, seed=1,
                 p_awready=1.0, p_wready=1.0, p_arready=1.0, p_bvalid=1.0,
                 p_rvalid=1.0, strict_aw=False, max_burst=16):
        self.mem = SparseMem()
        self.rng = random.Random(seed)
        self.latency = latency
        self.jitter = jitter
        self.p_awready = p_awready
        self.p_wready = p_wready
        self.p_arready = p_arready
        self.p_bvalid = p_bvalid
        self.p_rvalid = p_rvalid
        self.strict_aw = strict_aw
        self.max_burst = max_burst
        self.cycle = 0

        g = lambda n: getattr(dut, prefix + n)
        self.awvalid, self.awready = g("awvalid"), g("awready")
        self.awaddr, self.awlen, self.awid = g("awaddr"), g("awlen"), g("awid")
        self.awsize, self.awburst = g("awsize"), g("awburst")
        self.wvalid, self.wready = g("wvalid"), g("wready")
        self.wdata, self.wstrb, self.wlast = g("wdata"), g("wstrb"), g("wlast")
        self.bvalid, self.bready, self.bid, self.bresp = g("bvalid"), g("bready"), g("bid"), g("bresp")
        self.arvalid, self.arready = g("arvalid"), g("arready")
        self.araddr, self.arlen = g("araddr"), g("arlen")
        self.arsize, self.arburst = g("arsize"), g("arburst")
        self.rvalid, self.rready = g("rvalid"), g("rready")
        self.rdata, self.rlast, self.rresp = g("rdata"), g("rlast"), g("rresp")

        self.aw_q = deque()        # accepted addresses, waiting for data
        self.w_q = deque()         # accepted beats, waiting for an address
        self.b_wait = []           # [due, id, writes] bursts waiting for latency
        self.b_ready = deque()     # responses that may be issued
        self.r_wait = deque()      # [due, addr, beats]
        self.r_cur = None          # beats of the read being returned
        self.b_active = self.r_active = False
        self.b_rdy = self.r_rdy = 0
        self._hold = {}            # channel -> payload seen while VALID waited
        self._out = {}             # last value driven per signal

        # observers
        self.on_write = None       # called (addr, nbytes) when a burst lands
        self.on_aw = None          # called (addr, beats, id) when an address is taken
        self.stats = dict(aw=0, w=0, b=0, ar=0, r=0, max_wr_outstanding=0,
                          max_rd_outstanding=0, w_before_aw=0)
        self.wr_outstanding = 0
        self.rd_outstanding = 0
        self.log = []              # ("aw"/"b"/"cpl", cycle, ...) for ordering checks
        self.keep_log = False

        for s in (self.awready, self.wready, self.arready, self.bvalid, self.rvalid,
                  self.rlast):
            s.value = 0
        self.bid.value = 0
        self.bresp.value = 0
        self.rdata.value = 0
        self.rresp.value = 0

    def _drive(self, sig, v):
        if self._out.get(sig) != v:
            sig.value = v
            self._out[sig] = v

    def _stable(self, ch, valid, payload_fn, fired):
        """VALID may not drop and its payload may not change before READY."""
        prev = self._hold.get(ch)
        if valid:
            cur = payload_fn()
            if prev is not None:
                assert cur == prev, f"AXI {ch}: payload changed while VALID waited: {prev} -> {cur}"
            self._hold[ch] = None if fired else cur
            return cur
        assert prev is None, f"AXI {ch}: VALID dropped before READY"
        return None

    def _check_burst(self, kind, addr, length, size, burst):
        beats = length + 1
        assert burst == 1, f"{kind}: burst type {burst}, expected INCR"
        assert size == 3, f"{kind}: size {size}, expected 8 bytes"
        assert beats <= self.max_burst, f"{kind}: {beats} beats"
        assert addr % 8 == 0, f"{kind}: unaligned address {addr:#x}"
        assert (addr & 0xFFF) + 8 * beats <= 4096, \
            f"{kind}: burst at {addr:#x} with {beats} beats crosses 4 KB"

    def tick(self):
        rng = self.rng
        c = self.cycle
        self.cycle += 1

        # ---- B: issue a response, apply its writes ----
        # A response driven last cycle was taken if BREADY was high with it.
        if self.b_active and self.b_rdy:
            self.stats["b"] += 1
            self.wr_outstanding -= 1
            self.b_active = False
            self._drive(self.bvalid, 0)
        still = []
        for item in self.b_wait:
            due, bid, _ = item
            # same-ID responses stay in order: only the oldest of an ID may go
            if due <= c and not any(o[1] == bid for o in still):
                self.b_ready.append(item)
            else:
                still.append(item)
        self.b_wait = still
        if not self.b_active and self.b_ready and rng.random() < self.p_bvalid:
            # any ready response may go next: different IDs can overtake
            k = rng.randrange(len(self.b_ready))
            if any(self.b_ready[j][1] == self.b_ready[k][1] for j in range(k)):
                k = 0
            _, bid, writes = self.b_ready[k]
            del self.b_ready[k]
            for addr, data, strb in writes:
                self.mem.write_word(addr, data, strb)
            if self.keep_log:
                self.log.append(("b", c, bid, writes[0][0], len(writes)))
            if self.on_write:
                self.on_write(writes[0][0], 8 * len(writes))
            self._drive(self.bid, bid)
            self._drive(self.bvalid, 1)
            self.b_active = True
        if self.b_active:
            self.b_rdy = int(self.bready.value)

        # ---- AW ----
        awv = int(self.awvalid.value)
        wv = int(self.wvalid.value)
        aw_ok = rng.random() < self.p_awready
        if self.strict_aw:
            # no address is taken until data for it is in sight
            aw_ok = aw_ok and (wv or len(self.w_q) > 0)
        aw_fire = awv and aw_ok
        aw = self._stable("AW", awv, lambda: (int(self.awaddr.value), int(self.awlen.value),
                                             int(self.awid.value)), aw_fire)
        if aw_fire:
            self._check_burst("AW", aw[0], aw[1], int(self.awsize.value),
                              int(self.awburst.value))
            self.aw_q.append(aw)
            self.stats["aw"] += 1
            self.wr_outstanding += 1
            self.stats["max_wr_outstanding"] = max(self.stats["max_wr_outstanding"],
                                                   self.wr_outstanding)
            if self.keep_log:
                self.log.append(("aw", c, aw[2], aw[0], aw[1] + 1))
            if self.on_aw:
                self.on_aw(aw[0], aw[1] + 1, aw[2])
        self._drive(self.awready, int(aw_ok))

        # ---- W ----
        w_ok = rng.random() < self.p_wready
        w_fire = wv and w_ok
        w = self._stable("W", wv, lambda: (int(self.wdata.value), int(self.wstrb.value),
                                           int(self.wlast.value)), w_fire)
        if w_fire:
            if not self.aw_q and not aw_fire:
                self.stats["w_before_aw"] += 1
            self.w_q.append(w)
            self.stats["w"] += 1
        self._drive(self.wready, int(w_ok))

        # pair complete bursts with addresses, in order
        while self.aw_q:
            addr, length, bid = self.aw_q[0]
            beats = length + 1
            if len(self.w_q) < beats:
                # WLAST may not come early
                assert not any(b[2] for b in self.w_q), "W: WLAST before the burst's last beat"
                break
            self.aw_q.popleft()
            writes = []
            for i in range(beats):
                data, strb, last = self.w_q.popleft()
                assert bool(last) == (i == beats - 1), \
                    f"W: WLAST={last} on beat {i} of {beats} at {addr:#x}"
                writes.append((addr + 8 * i, data, strb))
            due = c + self.latency + (rng.randrange(self.jitter + 1) if self.jitter else 0)
            self.b_wait.append((due, bid, writes))

        # ---- R ----
        if self.r_active and self.r_rdy:
            self.stats["r"] += 1
            self.r_cur.popleft()
            if not self.r_cur:
                self.r_cur = None
                self.rd_outstanding -= 1
            self.r_active = False
            self._drive(self.rvalid, 0)
        if self.r_cur is None and self.r_wait and self.r_wait[0][0] <= c:
            _, addr, beats = self.r_wait.popleft()
            # read data is sampled when the response starts
            self.r_cur = deque((self.mem.read_word(addr + 8 * i), i == beats - 1)
                               for i in range(beats))
        if self.r_cur and not self.r_active and rng.random() < self.p_rvalid:
            data, last = self.r_cur[0]
            self._drive(self.rdata, data)
            self._drive(self.rlast, int(last))
            self._drive(self.rvalid, 1)
            self.r_active = True
        if self.r_active:
            self.r_rdy = int(self.rready.value)

        # ---- AR ----
        arv = int(self.arvalid.value)
        ar_ok = rng.random() < self.p_arready
        ar_fire = arv and ar_ok
        ar = self._stable("AR", arv, lambda: (int(self.araddr.value), int(self.arlen.value)),
                          ar_fire)
        if ar_fire:
            self._check_burst("AR", ar[0], ar[1], int(self.arsize.value),
                              int(self.arburst.value))
            due = c + self.latency + (rng.randrange(self.jitter + 1) if self.jitter else 0)
            self.r_wait.append((due, ar[0], ar[1] + 1))
            self.stats["ar"] += 1
            self.rd_outstanding += 1
            self.stats["max_rd_outstanding"] = max(self.stats["max_rd_outstanding"],
                                                   self.rd_outstanding)
        self._drive(self.arready, int(ar_ok))

    def idle(self) -> bool:
        return not (self.aw_q or self.w_q or self.b_wait or self.b_ready or
                    self.r_wait or self.r_cur or self.b_active)
