# Results

Every number here is copied by `scripts/report.py` from files under
`results/vN/`, which the benchmark, the synthesis flow and the test runs
write. Nothing is typed in.

## Versions

<!-- report:commits -->
| version | commit |
|---|---|
| v2 | not tagged yet |
| v1 | `311fff382a` |
<!-- /report:commits -->

## How the benchmark works

`tb/tests/bench_system.py`, run with `make bench`. Fixed seed. The memory
model behind the AXI master answers reads and writes after a set number of
cycles plus 0 to 8 cycles of jitter; 50 unless a table says otherwise. The
host model posts buffers back as soon as it sees a completion, so the
rings never run dry: the numbers are the hardware's, not the driver's.

Frame sizes are bytes as the MAC presents them, FCS stripped, so "64" is a
60-byte frame on `s_axis_rx` and 64 on the wire. "Wire rate" is frames back
to back with three idle beats between them, which stands for preamble and
inter-frame gap. IMIX is 7 : 4 : 1 of 64, 594 and 1518 bytes.

Times in ns are cycles multiplied by that version's clock period on ASAP7
at the typical corner.

## Fast path latency

From the input beat that completes the UDP header (the earliest moment the
flow is known) to the first payload beat out, and from the last beat in to
the last beat out. Accelerator always ready, 200 frames per size.

<!-- report:fast -->
| frame | v2 | v1 |
|---|---|---|
| 64 B | 5 / 6 cycles, 14.1 / 17.0 ns | 5 / 6 cycles, 14.1 / 16.9 ns |
| 128 B | 5 / 6 cycles, 14.1 / 17.0 ns | 5 / 6 cycles, 14.1 / 16.9 ns |
| 256 B | 5 / 6 cycles, 14.1 / 17.0 ns | 5 / 6 cycles, 14.1 / 16.9 ns |
| 512 B | 5 / 6 cycles, 14.1 / 17.0 ns | 5 / 6 cycles, 14.1 / 16.9 ns |
| 1024 B | 5 / 6 cycles, 14.1 / 17.0 ns | 5 / 6 cycles, 14.1 / 16.9 ns |
| 1518 B | 5 / 5 cycles, 14.1 / 14.1 ns | 5 / 5 cycles, 14.1 / 14.1 ns |
<!-- /report:fast -->

## Slow path latency

Last beat of the frame to the completion entry's write response, one
frame at a time, 200 frames per size.

<!-- report:slow -->
| memory latency, cycles | frame | v2 | v1 |
|---|---|---|---|
| 20 | 64 B | 75 (worst 87), 212 ns | 107 (worst 118), 302 ns |
| 20 | 128 B | 91 (worst 99), 257 ns | 123 (worst 133), 347 ns |
| 20 | 256 B | 108 (worst 115), 306 ns | 140 (worst 150), 395 ns |
| 20 | 512 B | 142 (worst 150), 402 ns | 174 (worst 185), 491 ns |
| 20 | 1024 B | 211 (worst 218), 597 ns | 242 (worst 253), 683 ns |
| 20 | 1518 B | 275 (worst 283), 778 ns | 307 (worst 319), 867 ns |
| 50 | 64 B | 135 (worst 203), 382 ns | 198 (worst 208), 559 ns |
| 50 | 128 B | 151 (worst 212), 427 ns | 213 (worst 224), 601 ns |
| 50 | 256 B | 169 (worst 209), 478 ns | 230 (worst 240), 649 ns |
| 50 | 512 B | 203 (worst 210), 574 ns | 264 (worst 275), 745 ns |
| 50 | 1024 B | 275 (worst 285), 778 ns | 337 (worst 351), 951 ns |
| 50 | 1518 B | 345 (worst 356), 976 ns | 406 (worst 419), 1146 ns |
| 100 | 64 B | 235 (worst 408), 665 ns | 347 (worst 357), 980 ns |
| 100 | 128 B | 251 (worst 413), 710 ns | 362 (worst 374), 1022 ns |
| 100 | 256 B | 268 (worst 408), 758 ns | 380 (worst 392), 1073 ns |
| 100 | 512 B | 302 (worst 407), 854 ns | 414 (worst 424), 1169 ns |
| 100 | 1024 B | 425 (worst 468), 1202 ns | 536 (worst 549), 1513 ns |
| 100 | 1518 B | 545 (worst 555), 1542 ns | 658 (worst 668), 1858 ns |
| 200 | 64 B | 436 (worst 800), 1233 ns | 647 (worst 657), 1827 ns |
| 200 | 128 B | 451 (worst 806), 1276 ns | 663 (worst 674), 1872 ns |
| 200 | 256 B | 468 (worst 811), 1324 ns | 680 (worst 692), 1920 ns |
| 200 | 512 B | 502 (worst 814), 1420 ns | 714 (worst 723), 2016 ns |
| 200 | 1024 B | 725 (worst 971), 2051 ns | 937 (worst 948), 2645 ns |
| 200 | 1518 B | 945 (worst 1127), 2673 ns | 1156 (worst 1172), 3264 ns |
<!-- /report:slow -->

## Slow path throughput

Frames offered at wire rate for 60,000 cycles to flows that go to host
memory. Delivered frames per offered frame; the rest are dropped whole at
the packet buffer and counted.

<!-- report:throughput -->
| frame | v2 | v1 |
|---|---|---|
| 64 B | 36.3%, 32.98 / kcycle, 11.66 Mpps | 5.4%, 4.89 / kcycle, 1.73 Mpps |
| 128 B | 57.3%, 30.17 / kcycle, 10.66 Mpps | 7.1%, 3.76 / kcycle, 1.33 Mpps |
| 256 B | 69.9%, 19.96 / kcycle, 7.06 Mpps | 6.7%, 1.91 / kcycle, 0.68 Mpps |
| 512 B | 74.9%, 11.19 / kcycle, 3.95 Mpps | 24.7%, 3.69 / kcycle, 1.31 Mpps |
| 1024 B | 80.9%, 6.18 / kcycle, 2.18 Mpps | 33.2%, 2.53 / kcycle, 0.90 Mpps |
| 1518 B | 82.6%, 4.28 / kcycle, 1.51 Mpps | 25.4%, 1.31 / kcycle, 0.47 Mpps |
| imix | 56.3%, 11.48 / kcycle, 4.06 Mpps | 8.3%, 1.70 / kcycle, 0.60 Mpps |
<!-- /report:throughput -->

The same with different memory latencies and numbers of queues, IMIX:

<!-- report:sweep -->
| frame (v2) | 1 queue, memory 50 | 2 queues, memory 50 | 4 queues, memory 50 | 2 queues, memory 20 | 2 queues, memory 100 | 2 queues, memory 200 |
|---|---|---|---|---|---|---|
| 64 B | 36.2%, 11.63 Mpps | 36.3%, 11.66 Mpps | 36.3%, 11.67 Mpps | 69.6%, 22.37 Mpps | 20.0%, 6.41 Mpps | 10.5%, 3.36 Mpps |
| 128 B | 57.3%, 10.65 Mpps | 57.3%, 10.66 Mpps | 57.1%, 10.63 Mpps | 92.2%, 17.16 Mpps | 32.9%, 6.12 Mpps | 17.7%, 3.29 Mpps |
| 256 B | 69.8%, 7.05 Mpps | 69.9%, 7.06 Mpps | 69.9%, 7.06 Mpps | 100.0%, 10.10 Mpps | 40.1%, 4.05 Mpps | 21.5%, 2.17 Mpps |
| 512 B | 75.1%, 3.96 Mpps | 74.9%, 3.95 Mpps | 74.9%, 3.95 Mpps | 97.0%, 5.12 Mpps | 44.5%, 2.35 Mpps | 24.4%, 1.29 Mpps |
| 1024 B | 80.9%, 2.18 Mpps | 80.9%, 2.18 Mpps | 80.9%, 2.18 Mpps | 95.8%, 2.58 Mpps | 48.6%, 1.31 Mpps | 26.5%, 0.71 Mpps |
| 1518 B | 82.6%, 1.51 Mpps | 82.6%, 1.51 Mpps | 82.6%, 1.51 Mpps | 95.1%, 1.74 Mpps | 49.5%, 0.91 Mpps | 26.7%, 0.49 Mpps |
| imix | 55.0%, 3.97 Mpps | 56.3%, 4.06 Mpps | 55.7%, 4.01 Mpps | 90.6%, 6.53 Mpps | 32.2%, 2.32 Mpps | 17.5%, 1.26 Mpps |
<!-- /report:sweep -->

## Fast path throughput

The same offered load to flows that go to the accelerator port, which is
always ready.

<!-- report:fast_throughput -->
| frame | v2 | v1 |
|---|---|---|
| 64 B | 100.0%, 0 dropped | 100.0%, 0 dropped |
| 128 B | 100.0%, 0 dropped | 100.0%, 0 dropped |
| 256 B | 100.0%, 0 dropped | 100.0%, 0 dropped |
| 512 B | 100.0%, 0 dropped | 100.0%, 0 dropped |
| 1024 B | 99.9%, 0 dropped | 99.9%, 0 dropped |
| 1518 B | 99.8%, 0 dropped | 99.8%, 0 dropped |
| imix | 100.0%, 0 dropped | 100.0%, 0 dropped |
<!-- /report:fast_throughput -->

## Bus cost

AXI beats per packet and the share of write beats that carry packet bytes.

<!-- report:dma -->
| frame | v2 | v1 |
|---|---|---|
| 64 B | 10.0 write, 2.3 read, 2.0 bursts, 61% | 10.0 write, 2.0 read, 2.0 bursts, 62% |
| 128 B | 18.0 write, 2.3 read, 2.0 bursts, 76% | 18.0 write, 2.0 read, 2.0 bursts, 78% |
| 256 B | 34.0 write, 2.3 read, 3.0 bursts, 87% | 34.0 write, 2.0 read, 3.0 bursts, 88% |
| 512 B | 66.0 write, 2.3 read, 5.0 bursts, 93% | 66.0 write, 2.0 read, 5.0 bursts, 93% |
| 1024 B | 130.0 write, 2.3 read, 9.0 bursts, 96% | 130.0 write, 2.0 read, 9.0 bursts, 97% |
| 1518 B | 192.0 write, 2.3 read, 13.0 bursts, 97% | 192.0 write, 2.0 read, 13.0 bursts, 98% |
<!-- /report:dma -->

## Synthesis

sv2v, then yosys with abc, then OpenSTA. Each block is synthesized on its
own, flattened, and the smallest period that meets timing is searched for.
ASAP7 RVT cells at the typical and slow corners; sky130 hd at the typical
corner as a second opinion on an older process.

What the numbers assume:

- No wires. There is no placement, so delays are cell delays with the
  library's default loads. Real periods are longer.
- The packet buffer memory is a black box with 200 ps clock-to-output and
  50 ps setup on ASAP7 (scaled up for sky130). The flow table and the
  FIFOs are flops and are in the netlist.
- Block inputs arrive 40% into the cycle and outputs are needed 40% before
  its end, so a path through a block boundary is charged on both sides.
  The MAC inputs `s_axis_rx_*` are an exception: they come from the MAC's
  output register and get 25%.
- Reset is asynchronous assert and synchronous release from one
  synchronizer. Its fan-out is not timed; a real flow builds a tree for
  it.
- Runs of the same RTL differ by up to about 5% because abc is not
  deterministic across restructuring choices. Differences smaller than
  that are not differences.

A block that a version did not change is not synthesized again and says
which version its numbers are from.

ASAP7, typical corner:

<!-- report:blocks_tt -->
| block | v2 | v1 |
|---|---|---|
| nic_top (whole design) | 2.83 ns, 86,570 cells, 19,130 flops | 2.82 ns, 61,016 cells, 13,237 flops |
| parser | 2.63 ns (as v1) | 2.63 ns, 2,775 cells, 333 flops |
| UDP checksum | 4.35 ns (as v1) | 4.35 ns, 1,008 cells, 40 flops |
| flow table | 2.77 ns (as v1) | 2.77 ns, 9,748 cells, 1,795 flops |
| accelerator port | 2.77 ns (as v1) | 2.77 ns, 15,117 cells, 3,580 flops |
| packet buffer | 0.99 ns, 10,830 cells, 2,721 flops | 1.04 ns, 10,832 cells, 2,721 flops |
| DMA | 5.27 ns, 40,035 cells, 9,197 flops | 6.42 ns, 14,537 cells, 3,299 flops |
| registers | 1.71 ns (as v1) | 1.71 ns, 7,957 cells, 1,490 flops |
<!-- /report:blocks_tt -->

ASAP7, slow corner:

<!-- report:blocks_ss -->
| block | v2 | v1 |
|---|---|---|
| nic_top (whole design) | 4.25 ns | 4.26 ns |
| parser | 3.95 ns (as v1) | 3.95 ns |
| UDP checksum | 6.54 ns (as v1) | 6.54 ns |
| flow table | 4.19 ns (as v1) | 4.19 ns |
| accelerator port | 4.14 ns (as v1) | 4.14 ns |
| packet buffer | 1.47 ns | 1.54 ns |
| DMA | 7.88 ns | 9.69 ns |
| registers | 2.60 ns (as v1) | 2.60 ns |
<!-- /report:blocks_ss -->

sky130, typical corner:

<!-- report:blocks_sky130 -->
| block | v2 | v1 |
|---|---|---|
| nic_top (whole design) | 19.15 ns | 19.75 ns |
| parser | 20.28 ns (as v1) | 20.28 ns |
| UDP checksum | 31.95 ns (as v1) | 31.95 ns |
| flow table | 17.47 ns (as v1) | 17.47 ns |
| accelerator port | 18.43 ns (as v1) | 18.43 ns |
| packet buffer | 7.45 ns | 6.65 ns |
| DMA | 42.01 ns | 54.48 ns |
| registers | 13.16 ns (as v1) | 13.16 ns |
<!-- /report:blocks_sky130 -->

Critical paths, ASAP7 typical:

<!-- report:paths -->
| block | ns | critical path | synthesized in |
|---|---|---|---|
| nic_top (whole design) | 2.83 | `s_axis_rx_tvalid` to `u_rx_parser.ip_ok_q`, 69 cells | v2 |
| parser | 2.63 | `s_tvalid_i` to `st_q`, 61 cells | v1 |
| UDP checksum | 4.35 | `beat_i[3]` to `udp_csum_ok_o`, 101 cells | v1 |
| flow table | 2.77 | `tbl_idx_i[2]` to `tbl_rdata_o[21]`, 10 cells | v1 |
| accelerator port | 2.77 | `cyc_i[0]` to `lat_o[11]`, 13 cells | v1 |
| packet buffer | 0.99 | `u_meta_fifo.rd_ptr_q` to `meta_o[13]`, 12 cells | v2 |
| DMA | 5.27 | `cpl_tail_i[0]` to `meta_ready_o`, 29 cells | v2 |
| registers | 1.71 | `slow_lat_i[13]` to `u_slow_hist.bins_q`, 43 cells | v1 |
<!-- /report:paths -->

The `dma_top` number on its own is not a real path. In v1 the block
passes the cycle counter through a subtraction to a latency output; in v2
its worst path runs from the completion tail input to the packet buffer's
ready output. As a block both ends are charged the 40% budgets. Inside
`nic_top` both ends are flops, and `nic_top` is the number to go by.

## What is left out

- No MAC, no PCS, no transmit side.
- No place and route, so no wire delay, no clock tree and no congestion.
- The AXI memory is a model. A real PCIe core or interconnect has its own
  rules about burst sizes and ordering beyond what AXI4 says.
- One clock. A real design has the MAC on a recovered clock and a crossing
  in front of this.
