#!/usr/bin/env python3
"""Results tables and plots, from results/v*/.

    scripts/report.py                 rewrite the generated parts of README.md
                                      and docs/results.md
    scripts/report.py --plots         also write docs/img/*.png
    scripts/report.py --collect v2    copy the latest benchmark, synthesis
                                      summaries and test counts into results/v2
    scripts/report.py --collect v2 --blocks rx_csum,nic_top
                                      the same, synthesis for those blocks only

Generated text sits between `<!-- report:NAME -->` and `<!-- /report:NAME -->`
markers; everything outside them is written by hand and left alone.

A block that an iteration did not touch is not synthesized again; its numbers
carry over from the last iteration that changed it and the tables say so.
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLOCKS = [("nic_top", "nic_top (whole design)"), ("rx_parser", "parser"),
          ("rx_csum", "UDP checksum"), ("flow_steer", "flow table"),
          ("accel_port", "accelerator port"), ("pkt_buffer", "packet buffer"),
          ("dma_top", "DMA"), ("csr", "registers")]
TOP = "nic_top"


# ---------------------------------------------------------------- collect
def collect(version, blocks):
    d = os.path.join(ROOT, "results", version)
    os.makedirs(os.path.join(d, "synth"), exist_ok=True)
    bench = os.path.join(ROOT, "sim", "bench.json")
    if os.path.exists(bench):
        shutil.copy2(bench, os.path.join(d, "bench.json"))
    for p in glob.glob(os.path.join(ROOT, "syn", "out", "*", "summary.json")):
        name = os.path.basename(os.path.dirname(p))
        if blocks and name.split(".")[0] not in blocks:
            continue
        shutil.copy2(p, os.path.join(d, "synth", name + ".json"))

    # test counts: one cocotb result file per pytest test
    files = cases = failed = 0
    for p in glob.glob(os.path.join(ROOT, "tb", "tests", "*.result.xml")):
        if os.path.basename(p).startswith("test_bench"):
            continue
        files += 1
        for tc in ET.parse(p).getroot().iter("testcase"):
            if any(c.tag == "skipped" for c in tc):
                continue
            cases += 1
            failed += any(c.tag in ("failure", "error") for c in tc)
    v = dict(pytest_tests=files, cocotb_tests=cases, failed=failed,
             test_files=len(glob.glob(os.path.join(ROOT, "tb", "tests", "test_*.py"))))
    cov = os.path.join(ROOT, "sim", "coverage.json")
    if os.path.exists(cov):
        c = json.load(open(cov))
        v["coverage_bins"] = len(c["bins"])
        v["coverage_hit"] = c["hit"]
        v["coverage_frames"] = c["frames"]
    soak = [json.load(open(p)) for p in sorted(glob.glob(os.path.join(ROOT, "sim", "soak_*.json")))]
    v["soak_seeds"] = len(soak)
    v["soak_frames"] = sum(s["frames"] for s in soak)
    v["soak_cycles"] = sum(s["cycles"] for s in soak)
    mut = os.path.join(ROOT, "sim", "mutations.json")
    if os.path.exists(mut):
        m = json.load(open(mut))
        v["mutations"] = len(m)
        v["mutations_killed"] = sum(1 for x in m if x["verdict"] == "KILLED")
        shutil.copy2(mut, os.path.join(d, "mutations.json"))
    with open(os.path.join(d, "verification.json"), "w") as f:
        json.dump(v, f, indent=1)
        f.write("\n")
    print(f"collected into results/{version}: {sorted(os.listdir(d))}")


# ------------------------------------------------------------------- load
def versions():
    v = [os.path.basename(p) for p in glob.glob(os.path.join(ROOT, "results", "v*"))]
    return sorted(v, key=lambda s: int(s[1:]))


def commit_of(v):
    r = subprocess.run(["git", "-C", ROOT, "rev-list", "-n1", v], capture_output=True, text=True)
    return r.stdout.strip()[:10] if r.returncode == 0 and r.stdout.strip() else None


def load():
    """{version: {"bench", "synth": {(block, pdk): summary}, "verif", "muts"}}"""
    out, carried = {}, {}
    for v in versions():
        d = os.path.join(ROOT, "results", v)
        bench = json.load(open(os.path.join(d, "bench.json")))
        for p in glob.glob(os.path.join(d, "synth", "*.json")):
            block, pdk, _corner = os.path.basename(p)[:-5].split(".")
            carried[(block, pdk)] = dict(json.load(open(p)), version=v)
        vp = os.path.join(d, "verification.json")
        mp = os.path.join(d, "mutations.json")
        out[v] = dict(bench=bench, synth=dict(carried),
                      verif=json.load(open(vp)) if os.path.exists(vp) else None,
                      muts=json.load(open(mp)) if os.path.exists(mp) else None,
                      commit=commit_of(v))
    return out


def period(r, block, pdk="asap7", corner="tt"):
    s = r["synth"].get((block, pdk))
    if s is None:
        return None
    return s["corners"].get(corner) if corner != "tt" else s["min_period_ns"]


def clock(r, pdk="asap7", corner="tt"):
    """Period of the whole design, synthesized flat."""
    return period(r, TOP, pdk, corner)


def path_words(s):
    """The critical path as start -> end, with the flow's flop names cut back
    to the register they implement."""
    def tidy(n):
        if n is None:
            return "?"
        n = re.sub(r"_\$_S?DFFE?_[A-Z0-9]+__?Q?(_\d+)?$", "", n)
        n = re.sub(r"_\$_.*$", "", n)
        return f"`{n}`"
    p = s.get("critical_path") or {}
    return f"{tidy(p.get('start'))} to {tidy(p.get('end'))}, {p.get('levels')} cells"


# ----------------------------------------------------------------- tables
def md_table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def summary_table(res):
    head = ["", "clock, ns", "bus rate, Gb/s", "fast path, cycles", "fast path, ns",
            "slow path 64 B, cycles", "slow path 64 B, ns", "slow path kept at wire rate, 64 B",
            "1518 B", "cells", "flops"]
    rows = []
    for v in reversed(list(res)):
        r, b = res[v], res[v]["bench"]
        clk = clock(r)
        fast = b["fast_latency"]["64"]["hdr_to_first"]["p50"]
        slow = b["slow_latency"]["50"]["64"]["p50"]
        thr = b["slow_throughput"]["q2"]["50"]
        s = r["synth"][(TOP, "asap7")]
        rows.append([f"**{v}**", f"{clk:.2f}", f"{64 / clk:.1f}", fast, f"{fast * clk:.1f}",
                     slow, f"{slow * clk:.0f}",
                     f"{100 * thr['64']['delivered_frac']:.1f}%",
                     f"{100 * thr['1518']['delivered_frac']:.1f}%",
                     f"{s['cells']:,}", f"{s['flops']:,}"])
    return md_table(head, rows)


def block_table(res, pdk="asap7", corner="tt", detail=True):
    vs = list(reversed(list(res)))
    rows = []
    for blk, name in BLOCKS:
        row = [name]
        for v in vs:
            p = period(res[v], blk, pdk, corner)
            if p is None:
                row.append("not run")
                continue
            s = res[v]["synth"][(blk, pdk)]
            if s["version"] != v:
                row.append(f"{p:.2f} ns (as {s['version']})")
            elif detail:
                row.append(f"{p:.2f} ns, {s['cells']:,} cells, {s['flops']:,} flops")
            else:
                row.append(f"{p:.2f} ns")
        rows.append(row)
    return md_table(["block"] + vs, rows)


def path_table(res):
    v = list(res)[-1]
    rows = []
    for blk, name in BLOCKS:
        s = res[v]["synth"].get((blk, "asap7"))
        if s:
            rows.append([name, f"{s['min_period_ns']:.2f}", path_words(s), s["version"]])
    return md_table(["block", "ns", "critical path", "synthesized in"], rows)


def fast_table(res):
    vs = list(reversed(list(res)))
    rows = []
    for size in res[vs[0]]["bench"]["params"]["sizes"]:
        row = [f"{size} B"]
        for v in vs:
            f = res[v]["bench"]["fast_latency"][str(size)]
            clk = clock(res[v])
            a, b = f["hdr_to_first"], f["last_to_last"]
            row.append(f"{a['p50']} / {b['p50']} cycles, {a['p50'] * clk:.1f} / {b['p50'] * clk:.1f} ns"
                       + ("" if a["min"] == a["max"] and b["min"] == b["max"]
                          else f" (worst {a['max']} / {b['max']})"))
        rows.append(row)
    return md_table(["frame"] + vs, rows)


def slow_table(res):
    vs = list(reversed(list(res)))
    p = res[vs[0]]["bench"]["params"]
    rows = []
    for lat in p["lat_sweep"]:
        for size in p["sizes"]:
            row = [lat, f"{size} B"]
            for v in vs:
                s = res[v]["bench"]["slow_latency"][str(lat)][str(size)]
                row.append(f"{s['p50']} (worst {s['max']}), {s['p50'] * clock(res[v]):.0f} ns")
            rows.append(row)
    return md_table(["memory latency, cycles", "frame"] + vs, rows)


def thr_cell(t, clk):
    return (f"{100 * t['delivered_frac']:.1f}%, {1000 * t['delivered_ppc']:.2f} / kcycle, "
            f"{1000 * t['delivered_ppc'] / clk:.2f} Mpps")


def throughput_table(res):
    vs = list(reversed(list(res)))
    p = res[vs[0]]["bench"]["params"]
    names = [str(s) for s in p["sizes"]] + ["imix"]
    rows = []
    for n in names:
        row = [n + (" B" if n != "imix" else "")]
        for v in vs:
            row.append(thr_cell(res[v]["bench"]["slow_throughput"]["q2"][str(p["mem_latency"])][n],
                                clock(res[v])))
        rows.append(row)
    return md_table(["frame"] + vs, rows)


def sweep_table(res):
    """Latest version only: queues and memory latency."""
    v = list(res)[-1]
    b, clk = res[v]["bench"], clock(res[v])
    p = b["params"]
    names = [str(s) for s in p["sizes"]] + ["imix"]
    cols = [(f"{q} queue" + ("s" if q > 1 else "") + f", memory {p['mem_latency']}",
             b["slow_throughput"][f"q{q}"][str(p["mem_latency"])]) for q in p["q_sweep"]]
    cols += [(f"2 queues, memory {lat}", b["slow_throughput"]["q2"][str(lat)])
             for lat in p["lat_sweep"] if lat != p["mem_latency"]]
    rows = [[n + (" B" if n != "imix" else "")] +
            [f"{100 * c[n]['delivered_frac']:.1f}%, {1000 * c[n]['delivered_ppc'] / clk:.2f} Mpps"
             for _, c in cols] for n in names]
    return md_table([f"frame ({v})"] + [h for h, _ in cols], rows)


def fast_thr_table(res):
    vs = list(reversed(list(res)))
    p = res[vs[0]]["bench"]["params"]
    names = [str(s) for s in p["sizes"]] + ["imix"]
    rows = []
    for n in names:
        row = [n + (" B" if n != "imix" else "")]
        for v in vs:
            t = res[v]["bench"]["fast_throughput"][n]
            row.append(f"{100 * t['delivered_frac']:.1f}%, {t['drop_accel_full']} dropped")
        rows.append(row)
    return md_table(["frame"] + vs, rows)


def dma_table(res):
    vs = list(reversed(list(res)))
    rows = []
    for size in res[vs[0]]["bench"]["params"]["sizes"]:
        row = [f"{size} B"]
        for v in vs:
            d = res[v]["bench"]["dma"][str(size)]
            row.append(f"{d['wr_beats_per_pkt']:.1f} write, {d['rd_beats_per_pkt']:.1f} read, "
                       f"{d['aw_per_pkt']:.1f} bursts, {100 * d['efficiency']:.0f}%")
        rows.append(row)
    return md_table(["frame"] + vs, rows)


def verif_table(res):
    vs = list(reversed(list(res)))
    keys = [("test_files", "test files"), ("cocotb_tests", "tests"), ("failed", "failing"),
            ("coverage_hit", "coverage bins hit"), ("coverage_bins", "coverage bins"),
            ("soak_frames", "frames in the soak runs"), ("soak_cycles", "cycles in the soak runs"),
            ("mutations", "mutations"), ("mutations_killed", "mutations killed")]
    rows = []
    for k, name in keys:
        rows.append([name] + [f"{res[v]['verif'][k]:,}" if res[v]["verif"] and k in res[v]["verif"]
                              else "not run" for v in vs])
    return md_table([""] + vs, rows)


def commit_table(res):
    return md_table(["version", "commit"],
                    [[v, f"`{res[v]['commit']}`" if res[v]["commit"] else "not tagged yet"]
                     for v in reversed(list(res))])


def mutation_table(res):
    v = [x for x in res if res[x]["muts"]]
    if not v:
        return "not run"
    m = res[v[-1]]["muts"]
    rows = [[f"`{x['name']}`", x["area"], x["why"], f"`{x['case']}`", x["verdict"].lower()]
            for x in m]
    return md_table(["mutation", "area", "what it breaks", "test that has to fail", "result"],
                    rows) + f"\n\nRun at {v[-1]}."


# ------------------------------------------------------------------ plots
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"
SEQ = ["#d6e8fb", "#bcd9f9", "#84b9f3", "#4f9aea", "#257de0", "#0f4a96"]   # oldest to newest


def _axes(plt, w, h):
    import matplotlib as mpl
    mpl.rcParams.update({"font.family": ["Inter", "DejaVu Sans"], "font.size": 10,
                         "text.color": INK, "axes.labelcolor": INK2,
                         "xtick.color": INK2, "ytick.color": INK,
                         "axes.edgecolor": GRID, "svg.fonttype": "none"})
    fig, ax = plt.subplots(figsize=(w, h), dpi=200)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.tick_params(length=0)
    ax.set_axisbelow(True)
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    return fig, ax


def _grouped(plt, res, groups, value, label, xlabel, title, path, nd=2):
    """Horizontal bars: one group per entry of `groups`, one bar per version."""
    vs = list(res)
    fig, ax = _axes(plt, 7.6, 1.0 + 0.27 * len(vs) * len(groups))
    h = 0.74 / len(vs)
    colors = SEQ[len(SEQ) - len(vs):]
    for gi, (key, _name) in enumerate(groups):
        for vi, v in enumerate(vs):
            y = gi + (vi - (len(vs) - 1) / 2) * (h + 0.02)
            x = value(res[v], key)
            if x is None:
                ax.text(0, y, f" {v}: not run", va="center", fontsize=8.5, color=INK2)
                continue
            ax.barh(y, x, height=h, color=colors[vi])
            ax.text(x, y, " " + label(x, nd), va="center", fontsize=8.5)
    ax.set_yticks(range(len(groups)), [n for _, n in groups])
    ax.set_ylim(len(groups) - 0.45, -0.55)
    ax.margins(x=0.12)
    ax.set_xlabel(xlabel)
    ax.set_title(title, loc="left", fontsize=11, fontweight="bold", pad=26)
    handles = [plt.Rectangle((0, 0), 1, 1, color=c) for c in colors]
    ax.legend(handles, vs, ncol=len(vs), frameon=False, fontsize=9, loc="lower left",
              bbox_to_anchor=(-0.01, 1.0), handlelength=1.0, handleheight=1.0)
    fig.tight_layout()
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def plots(res):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    img = os.path.join(ROOT, "docs", "img")
    os.makedirs(img, exist_ok=True)
    num = lambda x, nd: f"{x:.{nd}f}"
    _grouped(plt, res, BLOCKS, lambda r, k: period(r, k), num,
             "minimum clock period, ns (ASAP7, typical corner)", "Clock period by block",
             os.path.join(img, "clock_period.png"))
    p = res[list(res)[0]]["bench"]["params"]
    names = [(str(s), f"{s} B") for s in p["sizes"]] + [("imix", "IMIX")]
    lat = str(p["mem_latency"])
    _grouped(plt, res, names,
             lambda r, k: 1000 * r["bench"]["slow_throughput"]["q2"][lat][k]["delivered_ppc"] / clock(r),
             num, "packets delivered to host memory, million per second, input at wire rate",
             "Slow path throughput", os.path.join(img, "slow_throughput.png"))
    _grouped(plt, res, [(str(s), f"{s} B") for s in p["sizes"]],
             lambda r, k: r["bench"]["slow_latency"][lat][k]["p50"] * clock(r), num,
             f"ns from the last byte in to the completion's write response, memory latency {lat} cycles",
             "Slow path latency", os.path.join(img, "slow_latency.png"), nd=0)
    _grouped(plt, res, [("hdr_to_first", "UDP header in to first payload beat out"),
                        ("last_to_last", "last byte in to last byte out")],
             lambda r, k: r["bench"]["fast_latency"]["64"][k]["p50"] * clock(r), num,
             "ns, 64-byte frames", "Fast path latency",
             os.path.join(img, "fast_latency.png"), nd=1)


# ------------------------------------------------------------------ write
def splice(path, parts):
    txt = open(path).read()
    for name, body in parts.items():
        pat = re.compile(rf"(<!-- report:{name} -->\n).*?(<!-- /report:{name} -->)", re.S)
        if not pat.search(txt):
            continue
        txt = pat.sub(lambda m: m.group(1) + body + "\n" + m.group(2), txt)
    open(path, "w").write(txt)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plots", action="store_true")
    ap.add_argument("--collect", metavar="VERSION")
    ap.add_argument("--blocks", default="", help="with --collect: only these blocks' synthesis")
    a = ap.parse_args()
    if a.collect:
        collect(a.collect, [b for b in a.blocks.split(",") if b])
        return
    res = load()
    parts = dict(
        summary=summary_table(res),
        blocks_tt=block_table(res),
        blocks_ss=block_table(res, corner="ss", detail=False),
        blocks_sky130=block_table(res, pdk="sky130", detail=False),
        paths=path_table(res),
        fast=fast_table(res),
        slow=slow_table(res),
        throughput=throughput_table(res),
        sweep=sweep_table(res),
        fast_throughput=fast_thr_table(res),
        dma=dma_table(res),
        verification=verif_table(res),
        commits=commit_table(res),
        mutations=mutation_table(res),
    )
    for f in ("README.md", "docs/results.md", "docs/verification.md"):
        p = os.path.join(ROOT, f)
        if os.path.exists(p):
            splice(p, parts)
    if a.plots:
        plots(res)


if __name__ == "__main__":
    main()
