#!/usr/bin/env python3
"""docs/img/arch.png: the whole receive path."""
import os
from draw import Fig, BLACK, BLUE, GREEN, ORANGE

f = Fig(15.2, 8.0, "nic_dma")

# MAC side
f.text(0.3, 2.55, "s_axis_rx", color=BLACK, ha="left", size=10.5)
f.text(0.3, 2.85, "64 b, always ready", ha="left")
f.line([(0.3, 3.2), (2.0, 3.2)])

f.box(2.0, 2.6, 1.9, 1.2, "parser\nEth, VLAN,\nIPv4, UDP", "comb")
f.box(2.0, 4.4, 1.9, 1.0, "checksums\nIP header, UDP", "comb")
f.line([(1.2, 3.2), (1.2, 4.9), (2.0, 4.9)])

f.box(4.7, 2.6, 1.9, 1.2, "flow table\n16 entries,\nexact match", "flop")
f.line([(3.9, 3.2), (4.7, 3.2)])
f.text(4.3, 3.0, "key")

# fast path
f.box(7.6, 1.2, 2.0, 1.1, "realign\npayload to lane 0", "comb")
f.box(10.4, 1.2, 2.0, 1.1, "FIFO\n32 beats", "flop")
f.line([(5.65, 2.6), (5.65, 1.75), (7.6, 1.75)], color=BLUE)
f.line([(9.6, 1.75), (10.4, 1.75)], color=BLUE)
f.line([(12.4, 1.75), (14.9, 1.75)], color=BLUE)
f.text(13.7, 1.45, "m_axis_accel", color=BLUE, weight="bold", size=10.5)
f.text(13.7, 2.05, "payload, flow_id,\nbad at tlast", color=BLUE)
f.text(6.5, 1.5, "fast path", color=BLUE, weight="bold")

# slow path
f.box(7.6, 3.6, 2.0, 1.3, "packet buffer\n2048 x 64 b\ncommit / rollback", "sram")
f.box(7.6, 5.3, 2.0, 0.9, "packet records\nlen, queue, status", "flop")
f.line([(6.6, 3.5), (7.1, 3.5), (7.1, 4.25), (7.6, 4.25)])
f.line([(3.9, 4.9), (6.6, 4.9), (6.6, 5.75), (7.6, 5.75)])
f.text(5.2, 4.7, "verdicts at the last beat")
f.text(7.1, 3.2, "slow path", color=BLACK, weight="bold")

f.box(10.4, 3.6, 2.0, 1.3, "write engine\nbursts <= 16 beats,\nno 4 KB crossing", "flop")
f.box(10.4, 5.3, 2.0, 0.9, "completion\nwriter", "flop")
f.box(10.4, 6.6, 2.0, 0.9, "descriptor\nfetch", "flop")
f.line([(9.6, 4.25), (10.4, 4.25)])
f.line([(9.6, 5.75), (10.4, 5.75)])
f.line([(11.4, 5.3), (11.4, 4.9)])
f.line([(12.4, 4.25), (14.9, 4.25)], color=GREEN)
f.line([(12.4, 7.05), (14.9, 7.05)], color=GREEN, both=True)
f.text(13.7, 3.95, "AXI4 write", color=GREEN, weight="bold", size=10.5)
f.text(13.7, 4.55, "packet data,\ncompletion entries", color=GREEN)
f.text(13.7, 6.75, "AXI4 read", color=GREEN, weight="bold", size=10.5)
f.text(13.7, 7.35, "descriptors", color=GREEN)
f.line([(10.4, 6.8), (9.9, 6.8), (9.9, 4.6), (10.4, 4.6)])
f.text(9.3, 6.5, "buffer\naddress")

# CSR
f.box(2.0, 6.3, 4.6, 1.2, "registers\nring pointers, flow table, counters,\nlatency histograms, interrupt coalescing", "flop")
f.line([(0.3, 6.7), (2.0, 6.7)], color=ORANGE, both=True)
f.text(0.3, 6.4, "AXI4-Lite", color=ORANGE, ha="left", weight="bold", size=10.5)
f.line([(2.0, 7.2), (0.3, 7.2)], color=ORANGE)
f.text(0.3, 7.5, "irq[NUM_Q-1:0]", color=ORANGE, ha="left")
f.line([(6.6, 7.25), (10.4, 7.25)], dashed=True, both=True)
f.text(8.3, 7.5, "ring bases and pointers")

f.legend(10.2, 0.3)
f.save(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "arch.png"))
