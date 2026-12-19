#!/usr/bin/env python3
"""docs/img/dma.png: the slow path from the packet buffer to the AXI master."""
import os
from draw import Fig, BLACK, BLUE, GREEN, ORANGE

f = Fig(15.6, 8.2, "DMA")

# packet side
f.box(0.5, 2.2, 1.9, 1.1, "packet buffer\n2048 x 65 b\n2 ports", "sram")
f.box(0.5, 3.9, 1.9, 0.9, "packet records", "flop")
f.line([(2.4, 2.75), (4.9, 2.75)])
f.text(3.6, 2.5, "data, 1 beat / cycle")
f.line([(2.4, 4.35), (3.2, 4.35)])

f.box(3.2, 3.8, 1.5, 1.1, "start\ndescriptor?\nslot? room?", "comb")
f.line([(3.95, 3.8), (3.95, 3.1), (4.9, 3.1)])
f.text(4.4, 3.35, "address,\nbytes", size=8.5)

# descriptor fetch
f.box(3.2, 6.2, 2.4, 1.1, "descriptor FIFOs\n16 per queue", "flop")
f.box(6.6, 6.2, 2.2, 1.1, "fetch\nup to 8 per burst,\nqueues take turns", "comb")
f.line([(6.6, 6.75), (5.6, 6.75)])
f.line([(3.95, 6.2), (3.95, 4.9)])
f.line([(8.8, 6.55), (15.3, 6.55)], color=GREEN)
f.line([(15.3, 6.95), (8.8, 6.95)], color=GREEN)
f.text(14.3, 6.3, "AR", color=GREEN, weight="bold")
f.text(14.3, 7.2, "R", color=GREEN, weight="bold")
f.text(11.6, 7.25, "descriptors, read ahead of the packets", color=GREEN)

# collector
f.box(4.9, 2.2, 1.9, 1.3, "burst split\n<= 16 beats,\nstop at 4 KB", "comb")
f.box(7.6, 1.4, 1.8, 0.9, "W queue\n32 beats", "flop")
f.box(7.6, 2.7, 1.8, 0.9, "AW queue\n4 bursts", "flop")
f.line([(6.8, 2.5), (7.2, 2.5), (7.2, 1.85), (7.6, 1.85)])
f.line([(6.8, 3.15), (7.6, 3.15)])

# completion writer
f.box(4.9, 4.4, 1.9, 1.0, "records waiting\nfor their data\n16 packets", "flop")
f.line([(4.7, 4.6), (4.9, 4.6)])
f.box(7.6, 4.4, 1.8, 1.0, "completion bursts\n1 staged per queue\n<= 8 entries", "flop")
f.line([(6.8, 4.9), (7.6, 4.9)])
f.text(8.5, 4.0, "issued when data responses >=\nbursts queued for the packet", size=8.5)

# launch
f.box(10.3, 2.2, 2.0, 1.6, "launch\ndata first unless a\ncompletion is urgent,\nopen < AXI_LIMIT", "comb")
f.line([(9.4, 3.15), (10.3, 3.15)])
f.line([(9.4, 4.9), (9.9, 4.9), (9.9, 3.5), (10.3, 3.5)])
f.box(10.3, 0.9, 2.0, 0.8, "launch order", "flop")
f.line([(11.3, 2.2), (11.3, 1.7)])
f.box(13.0, 1.2, 1.2, 1.1, "W mux", "comb")
f.line([(9.4, 1.85), (13.0, 1.85)])
f.line([(12.3, 1.3), (12.65, 1.3), (12.65, 1.5), (13.0, 1.5)])
f.line([(14.2, 1.75), (15.3, 1.75)], color=GREEN)
f.text(14.75, 1.5, "W", color=GREEN, weight="bold")
f.line([(12.3, 3.0), (15.3, 3.0)], color=GREEN)
f.text(14.75, 2.75, "AW", color=GREEN, weight="bold")
f.text(13.8, 3.3, "ID 0 data, ID 1 completions", color=GREEN, size=8.5)

# B
f.line([(15.3, 4.5), (12.9, 4.5)], color=GREEN)
f.text(14.75, 4.25, "B", color=GREEN, weight="bold")
f.box(10.9, 4.1, 2.0, 0.8, "count by ID", "flop")
f.line([(10.9, 4.35), (10.5, 4.35), (10.5, 5.7), (5.85, 5.7), (5.85, 5.4)], color=ORANGE)
f.line([(11.9, 4.9), (11.9, 5.35), (13.2, 5.35)], color=ORANGE)
f.text(14.2, 5.35, "ID 1: completion head moves,\ninterrupt logic", color=ORANGE, size=8.5)
f.text(9.9, 5.95, "ID 0: data responses", color=ORANGE, size=8.5, ha="left")

f.legend(10.2, 0.25)
f.save(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dma.png"))
