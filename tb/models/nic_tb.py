"""Testbench for nic_top: clock, reset, the bus models and the scoreboard.

One coroutine runs everything. Each cycle, between clock edges, it calls
tick() on the stream driver, the memory model, the accelerator sink, the
register master and the host model. A test sends frames with send(); each
one is classified by the golden model first, so by the time it reaches the
design the testbench knows where it has to come out.
"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge

from models.axi_mem import AxiMem
from models.axis_driver import AccelSink, RxDriver
from models.golden import FlowEntry, Golden
from models.host import (EV_NAMES, REG_AXI_LIMIT, REG_CTRL, REG_EV, REG_FLOW, REG_MAX_LEN,
                         Q_BYTES, Q_PKTS, AxiLite, Host, HostQueue, qreg)

CLK_NS = 10


class NicTB:
    def __init__(self, dut, *, seed=1, mem_kw=None, rx_kw=None, accel_kw=None,
                 host_kw=None, cov=None, num_q=2, flows=16):
        self.dut = dut
        self.log = dut._log
        self.num_q = num_q
        self.flows = flows
        self.cov = cov
        self.golden = Golden(flows=[None] * flows)
        self.mem = AxiMem(dut, seed=seed, **(mem_kw or {}))
        self.rx = RxDriver(dut, seed=seed + 1, **(rx_kw or {}))
        self.accel = AccelSink(dut, seed=seed + 2, **(accel_kw or {}))
        self.axil = AxiLite(dut)
        self.host = Host(self, self.mem.mem, self.axil, **(host_kw or {}))
        self.cycle = 0
        self.keep_matched = False
        self.rx_enabled = False

        self.accel_expected = []       # verdicts in arrival order
        self.accel_got = 0
        self.accel_cut = 0
        self.accel_skipped = 0
        self.sent = 0
        self.exp_drop_fcs = 0
        self.exp_drop_oversize = 0
        self.unroutable = 0            # frames for a queue the host never set up
        self.missing = []              # verdicts that never came out
        self.hooks = []                # extra per-cycle callables
        self.counters = {}

        self.accel.on_packet = self._on_accel
        self.host.on_completion = self._on_completion
        self.rx.on_first = self._on_first
        self.rx.on_last = self._on_last

    # ---- bring-up ----
    async def start(self):
        self.dut.arst_n.value = 0
        self._clock = cocotb.start_soon(Clock(self.dut.clk, CLK_NS, unit="ns").start())
        for _ in range(4):
            await FallingEdge(self.dut.clk)
        self.dut.arst_n.value = 1
        for _ in range(4):
            await FallingEdge(self.dut.clk)
        self._task = cocotb.start_soon(self._loop())

    async def stop(self):
        """End this testbench so another can reset the design in the same test."""
        await FallingEdge(self.dut.clk)
        self._task.cancel()
        self._clock.cancel()

    async def _loop(self):
        clk = self.dut.clk
        while True:
            await FallingEdge(clk)
            self.cycle += 1
            self.rx.tick()
            self.mem.tick()
            self.accel.tick()
            self.axil.tick()
            self.host.tick()
            for h in self.hooks:
                h()

    async def cycles(self, n: int):
        clk = self.dut.clk
        for _ in range(n):
            await FallingEdge(clk)

    async def reg_idle(self):
        while self.axil.busy():
            await FallingEdge(self.dut.clk)

    async def reg_read(self, addr: int) -> int:
        box = []
        self.axil.read(addr, box.append)
        while not box:
            await FallingEdge(self.dut.clk)
        return box[0]

    async def reg_write(self, addr: int, data: int):
        self.axil.write(addr, data)
        await self.reg_idle()

    # ---- configuration ----
    async def configure(self, *, rx_all=False, default_q=0, max_len=1518, enable=True,
                        max_outstanding=None):
        self.golden.rx_all = rx_all
        self.golden.default_q = default_q
        self.golden.max_len = max_len
        self.axil.write(REG_MAX_LEN, max_len)
        if max_outstanding is not None:
            self.axil.write(REG_AXI_LIMIT, max_outstanding)
        self.axil.write(REG_CTRL, int(enable) | (int(rx_all) << 1) | (default_q << 4))
        await self.reg_idle()
        self.rx_enabled = enable

    def set_flow(self, idx: int, entry: FlowEntry | None):
        """Program one flow table entry: invalidate, write the key, then the action."""
        base = REG_FLOW + 16 * idx
        self.axil.write(base + 12, 0)
        if entry is not None:
            self.axil.write(base + 0, entry.dst_ip)
            self.axil.write(base + 4, entry.src_ip)
            self.axil.write(base + 8, entry.dst_port)
            self.axil.write(base + 12, entry.word3())
        self.golden.flows[idx] = entry

    def add_queue(self, q: int, *, ring_log2=6, cpl_log2=None, buf_len=2048, n_bufs=None,
                  base=None, **kw) -> HostQueue:
        base = (0x1_0000_0000 * (q + 1)) if base is None else base
        n_bufs = (1 << ring_log2) if n_bufs is None else n_bufs
        hq = HostQueue(q, desc_base=base, desc_size_log2=ring_log2,
                       cpl_base=base + 0x10_0000,
                       cpl_size_log2=ring_log2 if cpl_log2 is None else cpl_log2,
                       buf_base=base + 0x100_0000, buf_len=buf_len, n_bufs=n_bufs,
                       buf_stride=kw.pop("buf_stride", None))
        self.host.add_queue(hq, **kw)
        return hq

    # ---- traffic ----
    def send(self, frame):
        """Queue a frame for the MAC side and file what should come of it."""
        v = self.golden.classify(frame.data, frame.fcs_err)
        v.note = frame.note
        v.t_first = v.t_last = v.t_out = None
        frame.v = v
        self.rx.send(frame)
        self.sent += 1
        if v.dest == "accel":
            self.accel_expected.append(v)
        elif v.dest == "queue":
            if v.queue in self.host.queues:
                self.host.queues[v.queue].expected.append(v)
            else:
                self.unroutable += 1
        elif v.dest == "drop_fcs":
            self.exp_drop_fcs += 1
        else:
            self.exp_drop_oversize += 1
        return v

    def _on_first(self, frame, cycle):
        # frames put straight on the driver have no verdict
        if hasattr(frame, "v"):
            frame.v.t_first = self.cycle

    def _on_last(self, frame, cycle):
        if hasattr(frame, "v"):
            frame.v.t_last = self.cycle

    def note_missing(self, v):
        self.missing.append(v)

    def _on_completion(self, q, v, e):
        v.t_out = self.cycle
        if self.cov:
            self.cov.completion(q, v, e["status"])
            self._cov_flow(v)

    def _cov_flow(self, v):
        if v.flow_idx is not None and self.golden.flows[v.flow_idx].match_src:
            self.cov.hit("flow_match_src")

    def _on_accel(self, pkt):
        skipped = 0
        exp = self.accel_expected
        while exp:
            v = exp.pop(0)
            if v.flow_id == pkt["flow"]:
                if pkt["cut"]:
                    if pkt["bad"] and len(pkt["data"]) < len(v.data) and \
                            v.data.startswith(pkt["data"]):
                        self.accel_cut += 1
                        break
                elif pkt["data"] == v.data and pkt["bad"] == v.bad:
                    self.accel_got += 1
                    break
            skipped += 1
            self.missing.append(v)
        else:
            raise AssertionError(
                f"accel: packet flow={pkt['flow']} len={len(pkt['data'])} bad={pkt['bad']} "
                f"cut={pkt['cut']} matches no expected packet: {pkt['data'][:32].hex()}")
        self.accel_skipped += skipped
        v.t_out = pkt["t_first"]
        v.t_out_last = pkt["t_last"]
        if self.cov:
            self.cov.accel(v, pkt)
            self._cov_flow(v)

    # ---- end of test ----
    def quiet(self) -> bool:
        d = self.dut
        return (not self.rx.busy() and not self.axil.busy() and self.mem.idle() and
                not int(d.m_axis_accel_tvalid.value) and
                not int(d.u_pkt_buffer.meta_valid_o.value) and
                int(d.u_dma_top.state_q.value) == 0 and
                self.accel.cur is None and self._host_caught_up())

    def _host_caught_up(self) -> bool:
        """A polling host has seen every completion the hardware wrote. An
        interrupt-driven or paused host may leave some on purpose."""
        if self.host.use_irq or self.host.paused:
            return True
        heads = int(self.dut.u_dma_top.cpl_head_o.value)
        return all(((heads >> (16 * q)) & 0xFFFF) == hq.cpl_next
                   for q, hq in self.host.queues.items())

    async def drain(self, timeout: int = 200000, settle: int = 80):
        """Wait until every frame sent has either come out or cannot any more."""
        calm = 0
        for _ in range(timeout):
            await FallingEdge(self.dut.clk)
            calm = calm + 1 if self.quiet() else 0
            if calm >= settle:
                return
        raise AssertionError(f"design did not go idle within {timeout} cycles")

    async def read_counters(self) -> dict:
        c = {}
        for i, n in enumerate(EV_NAMES):
            c[n] = await self.reg_read(REG_EV + 4 * i)
        for q in range(self.num_q):
            c[f"q{q}_pkts"] = await self.reg_read(qreg(q, Q_PKTS))
            c[f"q{q}_bytes"] = await self.reg_read(qreg(q, Q_BYTES))
        self.counters = c
        return c

    async def finish(self, *, expect_no_drops: bool = True, timeout: int = 200000):
        """Drain, then check every counter against what the testbench saw."""
        await self.drain(timeout)
        c = await self.read_counters()
        left_q = self.host.outstanding()
        left_accel = len(self.accel_expected)
        slow_lost = self.host.dropped + left_q + self.unroutable
        accel_lost = self.accel_skipped + left_accel + self.accel_cut

        assert c["rx_frames"] == self.sent, \
            f"rx_frames {c['rx_frames']}, sent {self.sent}"
        assert c["drop_fcs"] == self.exp_drop_fcs, \
            f"drop_fcs {c['drop_fcs']}, expected {self.exp_drop_fcs}"
        assert c["drop_oversize"] == self.exp_drop_oversize, \
            f"drop_oversize {c['drop_oversize']}, expected {self.exp_drop_oversize}"
        assert c["drop_buf_full"] + c["drop_no_desc"] == slow_lost, \
            (f"slow path lost {slow_lost} packets, counters say buf_full="
             f"{c['drop_buf_full']} no_desc={c['drop_no_desc']}")
        assert c["drop_accel_full"] == accel_lost, \
            f"accel lost {accel_lost} packets, counter says {c['drop_accel_full']}"
        assert c["accel_pkts"] == self.accel_got, \
            f"accel_pkts {c['accel_pkts']}, received whole {self.accel_got}"
        assert c["axi_wr_beats"] == self.mem.stats["w"], \
            f"axi_wr_beats {c['axi_wr_beats']}, memory saw {self.mem.stats['w']}"
        assert c["axi_rd_beats"] == self.mem.stats["r"], \
            f"axi_rd_beats {c['axi_rd_beats']}, memory saw {self.mem.stats['r']}"
        for q, hq in self.host.queues.items():
            assert c[f"q{q}_pkts"] == hq.received, \
                f"q{q}_pkts {c[f'q{q}_pkts']}, host consumed {hq.received}"
        if expect_no_drops:
            assert slow_lost == 0 and accel_lost == 0, \
                (f"unexpected drops: slow {slow_lost}, accel {accel_lost}; first missing: "
                 f"{self.missing[0].note if self.missing else left_q}")
        if self.cov:
            for name in ("buf_full", "no_desc", "accel_full", "fcs", "oversize"):
                if c[f"drop_{name}"]:
                    self.cov.hit(f"drop_{name}")
            if c["stalls"]:
                self.cov.hit("desc_empty_stall")
            if self.accel.backpressured:
                self.cov.hit("accel_backpressure")
            if self.mem.stats["max_wr_outstanding"] >= 2:
                self.cov.hit("wr_outstanding_2")
            for q, hq in self.host.queues.items():
                if hq.received >> hq.cpl_log2:
                    self.cov.hit(f"cpl_ring_wrap_q{q}")
                if hq.desc_tail >> hq.desc_log2:
                    self.cov.hit(f"desc_ring_wrap_q{q}")
        return c
