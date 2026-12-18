"""AXI-Stream models for the two streaming ports.

RxDriver plays the MAC: it never looks at tready, because a MAC cannot wait.
AccelSink plays the accelerator and may drop tready.
"""

import random
from collections import deque

from models.packets import to_beats


class RxDriver:
    """Drives s_axis_rx. gap = idle cycles between frames; p_idle = chance of
    an idle cycle inside a frame."""

    def __init__(self, dut, prefix="s_axis_rx_", *, gap=3, p_idle=0.0, seed=1):
        g = lambda n: getattr(dut, prefix + n)
        self.tvalid, self.tdata, self.tkeep = g("tvalid"), g("tdata"), g("tkeep")
        self.tlast, self.tuser, self.tready = g("tlast"), g("tuser"), g("tready")
        self.gap = gap
        self.p_idle = p_idle
        self.rng = random.Random(seed)
        self.queue = deque()       # (frame, callback)
        self.beats = None
        self.cur = None
        self.wait = 0
        self.cycle = 0
        self.sent = 0
        self.on_first = None       # called (frame, cycle) when a frame's first beat is driven
        self.on_last = None        # called (frame, cycle) when its last beat is driven
        self.tvalid.value = 0
        self.tdata.value = 0
        self.tkeep.value = 0
        self.tlast.value = 0
        self.tuser.value = 0
        self._valid = 0

    def send(self, frame):
        self.queue.append(frame)

    def busy(self) -> bool:
        return bool(self.queue) or self.beats is not None

    def tick(self):
        c = self.cycle
        self.cycle += 1
        if self._valid:
            assert int(self.tready.value) == 1, "s_axis_rx_tready dropped: the MAC cannot wait"
        if self.wait:
            self.wait -= 1
            self._set_valid(0)
            return
        if self.beats is None:
            if not self.queue:
                self._set_valid(0)
                return
            self.cur = self.queue.popleft()
            self.beats = deque(to_beats(self.cur.data))
            if self.on_first:
                self.on_first(self.cur, c)
        elif self.p_idle and self.rng.random() < self.p_idle:
            self._set_valid(0)
            return
        data, keep, last = self.beats.popleft()
        self.tdata.value = data
        self.tkeep.value = keep
        self.tlast.value = int(last)
        self.tuser.value = int(last and self.cur.fcs_err)
        self._set_valid(1)
        if last:
            if self.on_last:
                self.on_last(self.cur, c)
            self.beats = None
            self.sent += 1
            self.wait = self.gap(self.rng) if callable(self.gap) else self.gap

    def _set_valid(self, v):
        if v != self._valid:
            self.tvalid.value = v
            self._valid = v


class AccelSink:
    """Receives m_axis_accel. p_ready below 1 applies random backpressure;
    stall() holds tready low for a number of cycles."""

    def __init__(self, dut, prefix="m_axis_accel_", *, p_ready=1.0, seed=1):
        g = lambda n: getattr(dut, prefix + n)
        self.tvalid, self.tready, self.tdata = g("tvalid"), g("tready"), g("tdata")
        self.tkeep, self.tlast, self.tuser = g("tkeep"), g("tlast"), g("tuser")
        self.tflow = g("tflow")
        self.p_ready = p_ready
        self.rng = random.Random(seed)
        self.stall_cycles = 0
        self.cycle = 0
        self.cur = None            # packet being received
        self.packets = deque()     # finished: dict(flow, data, bad, cut, t_first, t_last)
        self.on_packet = None
        self.backpressured = 0     # cycles with tvalid high and tready low
        self._ready = None
        self._hold = None

    def stall(self, cycles: int):
        self.stall_cycles = max(self.stall_cycles, cycles)

    def tick(self):
        c = self.cycle
        self.cycle += 1
        if self.stall_cycles:
            self.stall_cycles -= 1
            ready = 0
        else:
            ready = int(self.p_ready >= 1.0 or self.rng.random() < self.p_ready)
        if ready != self._ready:
            self.tready.value = ready
            self._ready = ready
        if not int(self.tvalid.value):
            assert self._hold is None, "m_axis_accel: tvalid dropped before tready"
            return
        beat = (int(self.tdata.value), int(self.tkeep.value), int(self.tlast.value),
                int(self.tuser.value))
        if self._hold is not None:
            assert beat == self._hold, "m_axis_accel: beat changed while stalled"
        if not ready:
            self._hold = beat
            self.backpressured += 1
            return
        self._hold = None
        data, keep, last, user = beat
        if self.cur is None:
            self.cur = dict(flow=int(self.tflow.value), data=bytearray(), bad=False,
                            cut=False, t_first=c, t_last=c)
        n = bin(keep).count("1")
        assert keep == (1 << n) - 1, f"m_axis_accel: tkeep {keep:#x} not contiguous"
        assert last or keep == 0xFF, "m_axis_accel: partial beat before tlast"
        assert last or not user, "m_axis_accel: tuser before tlast"
        self.cur["data"] += data.to_bytes(8, "little")[:n]
        if last:
            self.cur["bad"] = bool(user)
            # an empty last beat after data is the mark of a packet cut short
            self.cur["cut"] = keep == 0 and len(self.cur["data"]) > 0
            self.cur["t_last"] = c
            self.cur["data"] = bytes(self.cur["data"])
            pkt, self.cur = self.cur, None
            if self.on_packet:
                self.on_packet(pkt)
            else:
                self.packets.append(pkt)
