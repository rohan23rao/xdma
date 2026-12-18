#!/usr/bin/env python3
"""docs/img/rings.png: the two rings of one queue."""
import os
from draw import Fig, BLACK, BLUE, GREEN, ORANGE, GREY

f = Fig(13.0, 6.2, "rings of one queue")


def ring(y, n, labels, kinds):
    for i in range(n):
        f.box(3.0 + i * 0.9, y, 0.9, 0.8, labels[i], kinds[i], size=9.5)


# descriptor ring
f.text(0.4, 1.55, "descriptor ring", color=BLACK, ha="left", size=11, weight="bold")
f.text(0.4, 1.9, "software writes,\nhardware reads", ha="left")
ring(1.3, 8, ["", "", "d2", "d3", "d4", "d5", "", ""],
     ["mem", "mem", "comb", "comb", "flop", "flop", "mem", "mem"])
f.line([(4.8, 0.7), (4.8, 1.3)], color=GREEN)
f.text(4.8, 0.5, "used by packets", color=GREEN)
f.line([(6.6, 0.7), (6.6, 1.3)], color=GREEN)
f.text(6.6, 0.5, "Q_DESC_HEAD: read by hardware", color=GREEN, ha="left")
f.line([(8.4, 2.7), (8.4, 2.1)], color=ORANGE)
f.text(8.4, 2.9, "Q_DESC_TAIL: posted by software", color=ORANGE)
f.text(10.6, 1.55, "16 bytes each:", color=BLACK, ha="left", size=10)
f.text(10.6, 1.9, "buffer address, length,\ncookie", ha="left")

# completion ring
f.text(0.4, 4.25, "completion ring", color=BLACK, ha="left", size=11, weight="bold")
f.text(0.4, 4.6, "hardware writes,\nsoftware reads", ha="left")
ring(4.0, 8, ["p=1", "p=1", "p=1", "p=1", "p=0", "p=0", "p=0", "p=0"],
     ["flop", "flop", "comb", "comb", "mem", "mem", "mem", "mem"])
f.line([(4.8, 5.4), (4.8, 4.8)], color=ORANGE)
f.text(4.8, 5.6, "Q_CPL_TAIL: consumed by software", color=ORANGE)
f.line([(6.6, 3.4), (6.6, 4.0)], color=GREEN)
f.text(6.6, 3.2, "Q_CPL_HEAD: written by hardware", color=GREEN, ha="left")
f.text(10.6, 4.25, "16 bytes each:", color=BLACK, ha="left", size=10)
f.text(10.6, 4.7, "length, status, flow id,\nqueue, timestamp, cookie,\nphase bit p", ha="left")

f.text(3.0, 5.95, "Slot = pointer mod ring size. The phase bit flips on every pass, so software "
       "finds new entries without reading a register.", ha="left", size=9.5)
f.save(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rings.png"))
