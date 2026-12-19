#!/usr/bin/env python3
"""Group the output of syn/endpoints.tcl by register.

Reads `report_checks -format end` lines on stdin and prints, for each
register or output port, how many of its bits are endpoints and the worst
slack among them, worst first. With the period the report was run at as the
argument, prints the period each register would need instead of the slack.
"""
import re
import sys

period = float(sys.argv[1]) if len(sys.argv) > 1 else None
groups = {}
for line in sys.stdin:
    m = re.match(r"^(\S+)\s.*?(-?\d+\.\d+)\s*(?:\(\w+\))?\s*$", line)
    if not m or line.startswith(("Warning", "Endpoint")):
        continue
    name, slack = m.group(1), float(m.group(2))
    name = re.sub(r"/\w+$", "", name)                 # pin
    name = re.sub(r"_\$_\w+_\$?_?Q?(_\d+)?$", "", name)   # yosys flop suffix
    name = re.sub(r"_\$_.*$", "", name)
    name = re.sub(r"\[\d+\]", "[]", name)
    n, worst = groups.get(name, (0, 1e9))
    groups[name] = (n + 1, min(worst, slack))

for name, (n, worst) in sorted(groups.items(), key=lambda kv: kv[1][1])[:40]:
    val = f"{period - worst:7.3f} ns" if period is not None else f"{worst:7.3f}"
    print(f"{val}  {n:5d}  {name}")
