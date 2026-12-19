#!/usr/bin/env python3
"""docs/img/rx_parser.png: the receive pipeline, stage by stage."""
import os
from draw import Fig, BLACK, BLUE, GREEN, ORANGE

f = Fig(15.6, 7.6, "receive pipeline")

xs = [2.9, 6.3, 9.7, 12.6]
for x in xs:
    f.vdash(x, 0.9, 6.9)
f.text(1.5, 1.0, "input beat", weight="bold", color="#444444", size=10.5)
f.text(4.6, 1.0, "S1 parse", weight="bold", color="#444444", size=10.5)
f.text(8.0, 1.0, "S2 steer", weight="bold", color="#444444", size=10.5)
f.text(11.15, 1.0, "S3 realign", weight="bold", color="#444444", size=10.5)
f.text(14.0, 1.0, "S4 queue", weight="bold", color="#444444", size=10.5)

# input
f.text(0.3, 2.45, "s_axis_rx", color=BLACK, ha="left", size=10.5)
f.line([(0.3, 2.8), (1.0, 2.8)])
f.box(1.0, 2.2, 1.6, 1.2, "field pick\nby byte\nposition", "comb")
f.box(1.0, 4.0, 1.6, 1.1, "IP header\nchecksum\n3 compressors", "comb")
f.line([(0.65, 2.8), (0.65, 4.55), (1.0, 4.55)])

# S1
f.box(3.3, 2.2, 1.4, 1.2, "beat,\nheader\nfields", "flop")
f.box(3.3, 4.0, 1.4, 1.1, "sum as a\ncarry-save\npair", "flop")
f.line([(2.6, 2.8), (3.3, 2.8)])
f.line([(2.6, 4.55), (3.3, 4.55)])
f.box(5.0, 2.2, 1.1, 1.2, "16-way\ncompare", "comb")
f.line([(4.7, 2.8), (5.0, 2.8)])
f.box(5.0, 5.5, 1.1, 1.1, "UDP sum\nmask +\n3 compr.", "comb")
f.line([(4.5, 3.4), (4.5, 3.7), (4.85, 3.7), (4.85, 6.05), (5.0, 6.05)])

# S2
f.box(6.6, 2.2, 1.5, 1.2, "beat,\ndecision:\nqueue / accel", "flop")
f.line([(6.1, 2.8), (6.6, 2.8)])
f.box(6.6, 5.5, 1.5, 1.1, "UDP pair,\nverdict", "flop")
f.line([(6.1, 6.05), (6.6, 6.05)])
f.box(8.4, 1.5, 1.1, 1.0, "payload\nselect,\nshift", "comb")
f.line([(8.1, 2.5), (8.25, 2.5), (8.25, 2.0), (8.4, 2.0)], color=BLUE)
f.box(8.4, 3.9, 1.1, 1.0, "status,\nkeep or\ndrop", "comb")
f.line([(8.1, 3.1), (8.25, 3.1), (8.25, 4.4), (8.4, 4.4)])
f.line([(8.1, 6.05), (8.95, 6.05), (8.95, 4.9)])
f.text(9.3, 5.6, "at the\nlast beat", size=8.5)

# S3 fast
f.box(10.1, 1.5, 1.7, 1.0, "realigned beat\n+ 7-byte residue", "flop")
f.line([(9.5, 2.0), (10.1, 2.0)], color=BLUE)
# S4 fast
f.box(13.0, 1.5, 1.6, 1.0, "FIFO\n32 beats", "flop")
f.line([(11.8, 2.0), (13.0, 2.0)], color=BLUE)
f.line([(14.6, 2.0), (15.4, 2.0)], color=BLUE)
f.text(14.2, 1.3, "m_axis_accel", color=BLUE, weight="bold", size=9.5)
f.line([(9.5, 4.2), (13.8, 4.2), (13.8, 2.5)], color=BLUE, dashed=True)
f.text(11.6, 3.95, "verdict releases the held last beat", color=BLUE, size=8.5)

# slow
f.box(10.1, 4.8, 1.7, 1.2, "packet buffer\nwrite, then\ncommit / rollback", "sram")
f.line([(9.5, 4.65), (9.8, 4.65), (9.8, 5.4), (10.1, 5.4)])
f.box(13.0, 4.8, 1.6, 1.2, "packet record\nlen, queue,\nstatus, time", "flop")
f.line([(11.8, 5.4), (13.0, 5.4)])
f.line([(14.6, 5.4), (15.4, 5.4)])
f.text(15.0, 5.15, "DMA", size=9.5, color=BLACK)

f.legend(3.3, 7.05)
f.save(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rx_parser.png"))
