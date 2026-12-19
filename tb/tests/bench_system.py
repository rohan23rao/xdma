"""System benchmark: latency per path, throughput at wire rate, DMA bus cost.

Not a correctness test, although every packet still goes through the
scoreboard. Run with `make bench`; results go to sim/bench.json.

Definitions (docs/results.md repeats them next to the numbers):

  cycle numbers   a beat is "in" in the cycle the MAC drives it and "out" in
                  the cycle the design drives it, so a wire would measure 0
                  and each register on the way adds 1
  fast, first     beat holding the last byte of the UDP header in -> first
                  payload beat out
  fast, last      last beat in -> last payload beat out
  slow            last beat in -> write response of the completion entry
  wire rate       frames back to back with 3 idle beats between them
  delivered       packets per cycle leaving in the last three quarters of
                  the offered window, over packets per cycle offered

Fixed seed. The memory answers after 50 cycles plus 0 to 8 of jitter unless
the sweep says otherwise, and is always ready.
"""

import json
import os
import random
import statistics
from pathlib import Path

import cocotb
import pytest

from models.golden import FlowEntry
from models.packets import frame_of_size, ip4
from runner import REPO_ROOT, SIM_DIR, all_rtl, run
from sysutil import bring_up

SEED = 2024
SIZES = (64, 128, 256, 512, 1024, 1518)
IMIX = ((64, 7), (594, 4), (1518, 1))
MEM_LAT = 50
MEM_JITTER = 8
LAT_SWEEP = (20, 50, 100, 200)
Q_SWEEP = (1, 2, 4)
N_LAT = 200            # packets per latency point
THR_CYCLES = 60000     # length of the offered window per throughput point

NUM_Q = int(os.environ.get("NIC_BENCH_Q", "2"))
OUT = os.environ.get("BENCH_OUT", str(REPO_ROOT / "sim" / "bench.json"))
PART = Path(SIM_DIR) / f"bench_part_q{NUM_Q}.json"
_R = {}

ACCEL_IP = ip4("10.1.0.1")
Q_IP = ip4("10.2.0.1")


def flows(nq):
    f = [FlowEntry(dst_ip=ACCEL_IP, dst_port=5000, to_accel=True, flow_id=1)]
    f += [FlowEntry(dst_ip=Q_IP, dst_port=6000 + q, queue=q, flow_id=0x10 + q)
          for q in range(nq)]
    return f


def stats(xs):
    xs = sorted(xs)
    n = len(xs)
    return dict(n=n, min=xs[0], p50=xs[n // 2], p99=xs[min(n - 1, (99 * n) // 100)],
                max=xs[-1], mean=round(statistics.fmean(xs), 2))


async def setup(dut, *, gap, lat=MEM_LAT, jitter=MEM_JITTER, nq=NUM_Q):
    tb = await bring_up(dut, seed=SEED, num_q=nq, flows=flows(nq),
                        queues={q: dict(ring_log2=8) for q in range(nq)},
                        rx_kw=dict(gap=gap), mem_kw=dict(latency=lat, jitter=jitter))
    # cycle numbers from the drivers' own counters, which tick together
    tb.rx.on_first = lambda f, c: setattr(f.v, "r_first", c)
    tb.rx.on_last = lambda f, c: setattr(f.v, "r_last", c)
    cpl_b = {q: [] for q in range(nq)}

    def on_write(addr, n):
        for q, hq in tb.host.queues.items():
            if hq.cpl_base <= addr < hq.cpl_base + (16 << hq.cpl_log2):
                # the response is on the bus the cycle after the model issues it;
                # one burst can carry several 16-byte entries
                cpl_b[q].extend([tb.mem.cycle] * (n // 16))
    tb.mem.on_write = on_write
    tb.cpl_b = cpl_b
    return tb


def mk(rng, size, to, q=0):
    if to == "accel":
        return frame_of_size(rng, size, src_ip=rng.getrandbits(32), dst_ip=ACCEL_IP,
                             sport=rng.getrandbits(16), dport=5000)
    return frame_of_size(rng, size, src_ip=rng.getrandbits(32), dst_ip=Q_IP,
                         sport=rng.getrandbits(16), dport=6000 + q)


def imix_sizes(rng, n):
    pool = [s for s, w in IMIX for _ in range(w)]
    return [rng.choice(pool) for _ in range(n)]


def save():
    PART.write_text(json.dumps(_R, indent=1) + "\n")


@cocotb.test()
async def bench_fast_latency(dut):
    """One packet at a time on the accelerator path."""
    if NUM_Q != 2:
        return
    out = {}
    for size in SIZES:
        tb = await setup(dut, gap=40)
        rng = random.Random(SEED + size)
        vs = [tb.send(mk(rng, size, "accel")) for _ in range(N_LAT)]
        await tb.finish()
        await tb.stop()
        first, last = [], []
        for v in vs:
            hdr_beat = (v.parsed.l4 + 8 - 1) // 8
            first.append(v.t_out - (v.r_first + hdr_beat))
            last.append(v.t_out_last - v.r_last)
        out[str(size)] = dict(hdr_to_first=stats(first), last_to_last=stats(last))
        dut._log.info("fast %4d B: header to first beat %s, last to last %s",
                      size, out[str(size)]["hdr_to_first"]["p50"],
                      out[str(size)]["last_to_last"]["p50"])
    _R["fast_latency"] = out
    save()


@cocotb.test()
async def bench_slow_latency(dut):
    """One packet at a time on the DMA path, per memory latency."""
    if NUM_Q != 2:
        return
    out = {}
    dma = {}
    for lat in LAT_SWEEP:
        out[str(lat)] = {}
        for size in SIZES:
            tb = await setup(dut, gap=8 * lat + 400, lat=lat)
            rng = random.Random(SEED + size)
            vs = [tb.send(mk(rng, size, "queue", 1)) for _ in range(N_LAT)]
            c = await tb.finish(timeout=2000000)
            await tb.stop()
            xs = [b - v.r_last for v, b in zip(vs, tb.cpl_b[1])]
            assert len(xs) == N_LAT
            out[str(lat)][str(size)] = stats(xs)
            if lat == MEM_LAT:
                useful = c["q1_bytes"]
                wr, rd = c["axi_wr_beats"], c["axi_rd_beats"]
                dma[str(size)] = dict(wr_beats_per_pkt=round(wr / N_LAT, 3),
                                      rd_beats_per_pkt=round(rd / N_LAT, 3),
                                      aw_per_pkt=round(tb.mem.stats["aw"] / N_LAT, 3),
                                      useful_bytes=useful, bus_bytes=8 * (wr + rd),
                                      efficiency=round(useful / (8 * (wr + rd)), 4))
            dut._log.info("slow %4d B, memory %3d: %s cycles", size, lat,
                          out[str(lat)][str(size)]["p50"])
    _R["slow_latency"] = out
    _R["dma"] = dma
    save()


async def wire_rate(dut, sizes, to, lat):
    """Offer the frames back to back; return offered and delivered rates."""
    tb = await setup(dut, gap=3, lat=lat)
    rng = random.Random(SEED + sum(sizes[:8]) + lat)
    out_cycles = []
    if to == "accel":
        inner = tb.accel.on_packet

        def on_packet(pkt):
            out_cycles.append(pkt["t_last"])
            inner(pkt)
        tb.accel.on_packet = on_packet
    vs = [tb.send(mk(rng, s, to, i % NUM_Q)) for i, s in enumerate(sizes)]
    c = await tb.finish(expect_no_drops=False, timeout=3000000)
    await tb.stop()
    if to != "accel":
        out_cycles = sorted(x for q in tb.cpl_b for x in tb.cpl_b[q])
    t0, t1 = vs[0].r_first, vs[-1].r_last
    window = t1 - t0 + 1 + 3
    lo = t0 + window // 4
    delivered = sum(1 for x in out_cycles if lo <= x <= t1)
    offered_ppc = len(vs) / window
    delivered_ppc = delivered / (t1 - lo + 1)
    wire_bytes = sum(sizes)
    return dict(frames=len(vs), window_cycles=window,
                offered_ppc=round(offered_ppc, 6),
                delivered_ppc=round(delivered_ppc, 6),
                delivered_frac=round(min(1.0, delivered_ppc / offered_ppc), 4),
                mean_wire_bytes=round(wire_bytes / len(vs), 1),
                total_out=len(out_cycles),
                drop_buf_full=c["drop_buf_full"], drop_accel_full=c["drop_accel_full"])


@cocotb.test()
async def bench_throughput(dut):
    """Wire rate per size and IMIX, both paths; memory latency sweep on the
    2-queue build."""
    rng = random.Random(SEED)
    # as many frames as fill the window: presented beats plus the 3-beat gap
    count = lambda size: THR_CYCLES // ((size - 4 + 7) // 8 + 3)
    mixes = {str(s): [s] * count(s) for s in SIZES}
    mixes["imix"] = imix_sizes(rng, count(sum(s * w for s, w in IMIX) // sum(w for _, w in IMIX)))
    slow = {}
    for lat in (LAT_SWEEP if NUM_Q == 2 else (MEM_LAT,)):
        slow[str(lat)] = {}
        for name, sizes in mixes.items():
            r = await wire_rate(dut, sizes, "queue", lat)
            slow[str(lat)][name] = r
            dut._log.info("slow q=%d mem=%3d %5s: delivered %.4f of offered (%.5f pkt/cycle)",
                          NUM_Q, lat, name, r["delivered_frac"], r["delivered_ppc"])
    _R["slow_throughput"] = slow
    if NUM_Q == 2:
        fast = {}
        for name, sizes in mixes.items():
            fast[name] = await wire_rate(dut, sizes, "accel", MEM_LAT)
            dut._log.info("fast %5s: delivered %.4f of offered", name,
                          fast[name]["delivered_frac"])
        _R["fast_throughput"] = fast
    save()


@pytest.mark.bench
def test_bench():
    merged = dict(params=dict(seed=SEED, sizes=list(SIZES), imix=[list(x) for x in IMIX],
                              mem_latency=MEM_LAT, mem_jitter=MEM_JITTER,
                              lat_sweep=list(LAT_SWEEP), q_sweep=list(Q_SWEEP),
                              n_latency=N_LAT, throughput_window_cycles=THR_CYCLES, gap_beats=3),
                  slow_throughput={})
    for nq in Q_SWEEP:
        part = Path(SIM_DIR) / f"bench_part_q{nq}.json"
        part.unlink(missing_ok=True)
        run(toplevel="nic_top", test_module="bench_system", sources=all_rtl(),
            parameters={"NUM_Q": nq}, tag="bench", extra_env={"NIC_BENCH_Q": str(nq)})
        r = json.loads(part.read_text())
        merged["slow_throughput"][f"q{nq}"] = r.pop("slow_throughput")
        merged.update(r)
        part.unlink()
    Path(OUT).write_text(json.dumps(merged, indent=1) + "\n")
