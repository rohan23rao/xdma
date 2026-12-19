# Results

Every number here is copied by `scripts/report.py` from files under
`results/vN/`, which the benchmark, the synthesis flow and the test runs
write. Nothing is typed in.

## Versions

<!-- report:commits -->
| version | commit |
|---|---|
| v4 | not tagged yet |
| v3 | `73b62949fb` |
| v2 | `ba518bafb7` |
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

The benchmark changed once, at v4: it used to count completion write
responses as delivered packets, and from v4 one response can cover several
entries, so it counts entries. I ran the changed benchmark again on v1, v2
and v3. All three result files were identical to the stored ones.

## Fast path latency

From the input beat that completes the UDP header (the earliest moment the
flow is known) to the first payload beat out, and from the last beat in to
the last beat out. Accelerator always ready, 200 frames per size.

<!-- report:fast -->
| frame | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| 64 B | 5 / 6 cycles, 7.2 / 8.7 ns | 5 / 6 cycles, 7.6 / 9.2 ns | 5 / 6 cycles, 14.1 / 17.0 ns | 5 / 6 cycles, 14.1 / 16.9 ns |
| 128 B | 5 / 6 cycles, 7.2 / 8.7 ns | 5 / 6 cycles, 7.6 / 9.2 ns | 5 / 6 cycles, 14.1 / 17.0 ns | 5 / 6 cycles, 14.1 / 16.9 ns |
| 256 B | 5 / 6 cycles, 7.2 / 8.7 ns | 5 / 6 cycles, 7.6 / 9.2 ns | 5 / 6 cycles, 14.1 / 17.0 ns | 5 / 6 cycles, 14.1 / 16.9 ns |
| 512 B | 5 / 6 cycles, 7.2 / 8.7 ns | 5 / 6 cycles, 7.6 / 9.2 ns | 5 / 6 cycles, 14.1 / 17.0 ns | 5 / 6 cycles, 14.1 / 16.9 ns |
| 1024 B | 5 / 6 cycles, 7.2 / 8.7 ns | 5 / 6 cycles, 7.6 / 9.2 ns | 5 / 6 cycles, 14.1 / 17.0 ns | 5 / 6 cycles, 14.1 / 16.9 ns |
| 1518 B | 5 / 5 cycles, 7.2 / 7.2 ns | 5 / 5 cycles, 7.6 / 7.6 ns | 5 / 5 cycles, 14.1 / 14.1 ns | 5 / 5 cycles, 14.1 / 14.1 ns |
<!-- /report:fast -->

## Slow path latency

Last beat of the frame to the completion entry's write response, one
frame at a time, 200 frames per size.

<!-- report:slow -->
| memory latency, cycles | frame | v4 | v3 | v2 | v1 |
|---|---|---|---|---|---|
| 20 | 64 B | 75 (worst 83), 108 ns | 75 (worst 83), 115 ns | 75 (worst 87), 212 ns | 107 (worst 118), 302 ns |
| 20 | 128 B | 91 (worst 98), 131 ns | 91 (worst 98), 139 ns | 91 (worst 99), 257 ns | 123 (worst 133), 347 ns |
| 20 | 256 B | 108 (worst 116), 156 ns | 108 (worst 116), 165 ns | 108 (worst 115), 306 ns | 140 (worst 150), 395 ns |
| 20 | 512 B | 142 (worst 150), 205 ns | 142 (worst 150), 217 ns | 142 (worst 150), 402 ns | 174 (worst 185), 491 ns |
| 20 | 1024 B | 210 (worst 218), 303 ns | 210 (worst 218), 321 ns | 211 (worst 218), 597 ns | 242 (worst 253), 683 ns |
| 20 | 1518 B | 276 (worst 283), 399 ns | 276 (worst 283), 422 ns | 275 (worst 283), 778 ns | 307 (worst 319), 867 ns |
| 50 | 64 B | 135 (worst 195), 195 ns | 135 (worst 195), 206 ns | 135 (worst 203), 382 ns | 198 (worst 208), 559 ns |
| 50 | 128 B | 151 (worst 213), 218 ns | 151 (worst 213), 231 ns | 151 (worst 212), 427 ns | 213 (worst 224), 601 ns |
| 50 | 256 B | 168 (worst 210), 243 ns | 168 (worst 210), 257 ns | 169 (worst 209), 478 ns | 230 (worst 240), 649 ns |
| 50 | 512 B | 202 (worst 214), 292 ns | 202 (worst 214), 309 ns | 203 (worst 210), 574 ns | 264 (worst 275), 745 ns |
| 50 | 1024 B | 274 (worst 285), 396 ns | 274 (worst 285), 419 ns | 275 (worst 285), 778 ns | 337 (worst 351), 951 ns |
| 50 | 1518 B | 345 (worst 355), 498 ns | 345 (worst 355), 527 ns | 345 (worst 356), 976 ns | 406 (worst 419), 1146 ns |
| 100 | 64 B | 235 (worst 398), 340 ns | 235 (worst 398), 359 ns | 235 (worst 408), 665 ns | 347 (worst 357), 980 ns |
| 100 | 128 B | 251 (worst 398), 363 ns | 251 (worst 398), 383 ns | 251 (worst 413), 710 ns | 362 (worst 374), 1022 ns |
| 100 | 256 B | 268 (worst 404), 387 ns | 268 (worst 404), 409 ns | 268 (worst 408), 758 ns | 380 (worst 392), 1073 ns |
| 100 | 512 B | 302 (worst 402), 436 ns | 302 (worst 402), 461 ns | 302 (worst 407), 854 ns | 414 (worst 424), 1169 ns |
| 100 | 1024 B | 424 (worst 458), 613 ns | 424 (worst 458), 648 ns | 425 (worst 468), 1202 ns | 536 (worst 549), 1513 ns |
| 100 | 1518 B | 545 (worst 556), 787 ns | 545 (worst 556), 833 ns | 545 (worst 555), 1542 ns | 658 (worst 668), 1858 ns |
| 200 | 64 B | 435 (worst 795), 628 ns | 435 (worst 795), 665 ns | 436 (worst 800), 1233 ns | 647 (worst 657), 1827 ns |
| 200 | 128 B | 451 (worst 806), 652 ns | 451 (worst 806), 689 ns | 451 (worst 806), 1276 ns | 663 (worst 674), 1872 ns |
| 200 | 256 B | 468 (worst 803), 676 ns | 468 (worst 803), 715 ns | 468 (worst 811), 1324 ns | 680 (worst 692), 1920 ns |
| 200 | 512 B | 502 (worst 810), 725 ns | 502 (worst 810), 767 ns | 502 (worst 814), 1420 ns | 714 (worst 723), 2016 ns |
| 200 | 1024 B | 725 (worst 964), 1047 ns | 725 (worst 964), 1108 ns | 725 (worst 971), 2051 ns | 937 (worst 948), 2645 ns |
| 200 | 1518 B | 945 (worst 1126), 1365 ns | 945 (worst 1126), 1444 ns | 945 (worst 1127), 2673 ns | 1156 (worst 1172), 3264 ns |
<!-- /report:slow -->

## Slow path throughput

Frames offered at wire rate for 60,000 cycles to flows that go to host
memory. Delivered frames per offered frame; the rest are dropped whole at
the packet buffer and counted.

<!-- report:throughput -->
| frame | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| 64 B | 56.2%, 51.10 / kcycle, 35.37 Mpps | 36.3%, 32.98 / kcycle, 21.59 Mpps | 36.3%, 32.98 / kcycle, 11.66 Mpps | 5.4%, 4.89 / kcycle, 1.73 Mpps |
| 128 B | 86.1%, 45.30 / kcycle, 31.36 Mpps | 57.2%, 30.12 / kcycle, 19.72 Mpps | 57.3%, 30.17 / kcycle, 10.66 Mpps | 7.1%, 3.76 / kcycle, 1.33 Mpps |
| 256 B | 80.8%, 23.09 / kcycle, 15.98 Mpps | 69.7%, 19.92 / kcycle, 13.04 Mpps | 69.9%, 19.96 / kcycle, 7.06 Mpps | 6.7%, 1.91 / kcycle, 0.68 Mpps |
| 512 B | 78.7%, 11.74 / kcycle, 8.13 Mpps | 74.9%, 11.19 / kcycle, 7.32 Mpps | 74.9%, 11.19 / kcycle, 3.95 Mpps | 24.7%, 3.69 / kcycle, 1.31 Mpps |
| 1024 B | 82.7%, 6.31 / kcycle, 4.37 Mpps | 80.9%, 6.18 / kcycle, 4.04 Mpps | 80.9%, 6.18 / kcycle, 2.18 Mpps | 33.2%, 2.53 / kcycle, 0.90 Mpps |
| 1518 B | 82.6%, 4.28 / kcycle, 2.96 Mpps | 82.6%, 4.28 / kcycle, 2.80 Mpps | 82.6%, 4.28 / kcycle, 1.51 Mpps | 25.4%, 1.31 / kcycle, 0.47 Mpps |
| imix | 60.1%, 12.24 / kcycle, 8.47 Mpps | 55.7%, 11.35 / kcycle, 7.43 Mpps | 56.3%, 11.48 / kcycle, 4.06 Mpps | 8.3%, 1.70 / kcycle, 0.60 Mpps |
<!-- /report:throughput -->

The same with different memory latencies and numbers of queues, IMIX:

<!-- report:sweep -->
| frame (v4) | 1 queue, memory 50 | 2 queues, memory 50 | 4 queues, memory 50 | 2 queues, memory 20 | 2 queues, memory 100 | 2 queues, memory 200 |
|---|---|---|---|---|---|---|
| 64 B | 60.2%, 37.89 Mpps | 56.2%, 35.37 Mpps | 51.1%, 32.18 Mpps | 100.0%, 62.92 Mpps | 31.7%, 19.92 Mpps | 16.9%, 10.61 Mpps |
| 128 B | 93.6%, 34.10 Mpps | 86.1%, 31.36 Mpps | 76.6%, 27.89 Mpps | 100.0%, 36.46 Mpps | 51.4%, 18.74 Mpps | 28.4%, 10.34 Mpps |
| 256 B | 86.4%, 17.09 Mpps | 80.8%, 15.98 Mpps | 76.4%, 15.11 Mpps | 100.0%, 19.77 Mpps | 48.9%, 9.68 Mpps | 27.0%, 5.34 Mpps |
| 512 B | 82.1%, 8.48 Mpps | 78.7%, 8.13 Mpps | 74.9%, 7.74 Mpps | 97.0%, 10.02 Mpps | 49.5%, 5.11 Mpps | 26.7%, 2.75 Mpps |
| 1024 B | 85.6%, 4.52 Mpps | 82.7%, 4.37 Mpps | 80.9%, 4.28 Mpps | 95.8%, 5.06 Mpps | 50.7%, 2.68 Mpps | 27.7%, 1.46 Mpps |
| 1518 B | 82.2%, 2.95 Mpps | 82.6%, 2.96 Mpps | 82.6%, 2.96 Mpps | 95.1%, 3.41 Mpps | 49.5%, 1.77 Mpps | 27.1%, 0.97 Mpps |
| imix | 65.0%, 9.17 Mpps | 60.1%, 8.47 Mpps | 59.5%, 8.40 Mpps | 96.9%, 13.66 Mpps | 35.6%, 5.03 Mpps | 19.6%, 2.77 Mpps |
<!-- /report:sweep -->

## Fast path throughput

The same offered load to flows that go to the accelerator port, which is
always ready.

<!-- report:fast_throughput -->
| frame | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| 64 B | 100.0%, 0 dropped | 100.0%, 0 dropped | 100.0%, 0 dropped | 100.0%, 0 dropped |
| 128 B | 100.0%, 0 dropped | 100.0%, 0 dropped | 100.0%, 0 dropped | 100.0%, 0 dropped |
| 256 B | 100.0%, 0 dropped | 100.0%, 0 dropped | 100.0%, 0 dropped | 100.0%, 0 dropped |
| 512 B | 100.0%, 0 dropped | 100.0%, 0 dropped | 100.0%, 0 dropped | 100.0%, 0 dropped |
| 1024 B | 99.9%, 0 dropped | 99.9%, 0 dropped | 99.9%, 0 dropped | 99.9%, 0 dropped |
| 1518 B | 99.8%, 0 dropped | 99.8%, 0 dropped | 99.8%, 0 dropped | 99.8%, 0 dropped |
| imix | 100.0%, 0 dropped | 100.0%, 0 dropped | 100.0%, 0 dropped | 100.0%, 0 dropped |
<!-- /report:fast_throughput -->

## Bus cost

AXI beats per packet and the share of write beats that carry packet bytes.

<!-- report:dma -->
| frame | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| 64 B | 10.0 write, 2.3 read, 2.0 bursts, 61% | 10.0 write, 2.3 read, 2.0 bursts, 61% | 10.0 write, 2.3 read, 2.0 bursts, 61% | 10.0 write, 2.0 read, 2.0 bursts, 62% |
| 128 B | 18.0 write, 2.3 read, 2.0 bursts, 76% | 18.0 write, 2.3 read, 2.0 bursts, 76% | 18.0 write, 2.3 read, 2.0 bursts, 76% | 18.0 write, 2.0 read, 2.0 bursts, 78% |
| 256 B | 34.0 write, 2.3 read, 3.0 bursts, 87% | 34.0 write, 2.3 read, 3.0 bursts, 87% | 34.0 write, 2.3 read, 3.0 bursts, 87% | 34.0 write, 2.0 read, 3.0 bursts, 88% |
| 512 B | 66.0 write, 2.3 read, 5.0 bursts, 93% | 66.0 write, 2.3 read, 5.0 bursts, 93% | 66.0 write, 2.3 read, 5.0 bursts, 93% | 66.0 write, 2.0 read, 5.0 bursts, 93% |
| 1024 B | 130.0 write, 2.3 read, 9.0 bursts, 96% | 130.0 write, 2.3 read, 9.0 bursts, 96% | 130.0 write, 2.3 read, 9.0 bursts, 96% | 130.0 write, 2.0 read, 9.0 bursts, 97% |
| 1518 B | 192.0 write, 2.3 read, 13.0 bursts, 97% | 192.0 write, 2.3 read, 13.0 bursts, 97% | 192.0 write, 2.3 read, 13.0 bursts, 97% | 192.0 write, 2.0 read, 13.0 bursts, 98% |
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
| block | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| nic_top (whole design) | 1.44 ns, 98,058 cells, 22,028 flops | 1.53 ns, 87,754 cells, 19,592 flops | 2.83 ns, 86,570 cells, 19,130 flops | 2.82 ns, 61,016 cells, 13,237 flops |
| parser | 1.54 ns (as v3) | 1.54 ns, 2,896 cells, 349 flops | 2.63 ns (as v1) | 2.63 ns, 2,775 cells, 333 flops |
| UDP checksum | 2.43 ns (as v3) | 2.43 ns, 1,176 cells, 56 flops | 4.35 ns (as v1) | 4.35 ns, 1,008 cells, 40 flops |
| flow table | 2.77 ns (as v3) | 2.77 ns, 9,748 cells, 1,795 flops | 2.77 ns (as v1) | 2.77 ns, 9,748 cells, 1,795 flops |
| accelerator port | 1.43 ns (as v3) | 1.43 ns, 15,112 cells, 3,593 flops | 2.77 ns (as v1) | 2.77 ns, 15,117 cells, 3,580 flops |
| packet buffer | 0.99 ns (as v3) | 0.99 ns, 10,830 cells, 2,721 flops | 0.99 ns, 10,830 cells, 2,721 flops | 1.04 ns, 10,832 cells, 2,721 flops |
| DMA | 5.77 ns, 51,449 cells, 12,052 flops | 6.17 ns, 41,278 cells, 9,616 flops | 5.27 ns, 40,035 cells, 9,197 flops | 6.42 ns, 14,537 cells, 3,299 flops |
| registers | 1.74 ns (as v3) | 1.74 ns, 7,976 cells, 1,490 flops | 1.71 ns (as v1) | 1.71 ns, 7,957 cells, 1,490 flops |
<!-- /report:blocks_tt -->

ASAP7, slow corner:

<!-- report:blocks_ss -->
| block | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| nic_top (whole design) | 2.20 ns | 2.32 ns | 4.25 ns | 4.26 ns |
| parser | 2.31 ns (as v3) | 2.31 ns | 3.95 ns (as v1) | 3.95 ns |
| UDP checksum | 3.64 ns (as v3) | 3.64 ns | 6.54 ns (as v1) | 6.54 ns |
| flow table | 4.19 ns (as v3) | 4.19 ns | 4.19 ns (as v1) | 4.19 ns |
| accelerator port | 2.13 ns (as v3) | 2.13 ns | 4.14 ns (as v1) | 4.14 ns |
| packet buffer | 1.47 ns (as v3) | 1.47 ns | 1.47 ns | 1.54 ns |
| DMA | 8.63 ns | 9.35 ns | 7.88 ns | 9.69 ns |
| registers | 2.64 ns (as v3) | 2.64 ns | 2.60 ns (as v1) | 2.60 ns |
<!-- /report:blocks_ss -->

sky130, typical corner:

<!-- report:blocks_sky130 -->
| block | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| nic_top (whole design) | 9.47 ns | 9.12 ns | 19.15 ns | 19.75 ns |
| parser | 9.00 ns (as v3) | 9.00 ns | 20.28 ns (as v1) | 20.28 ns |
| UDP checksum | 14.64 ns (as v3) | 14.64 ns | 31.95 ns (as v1) | 31.95 ns |
| flow table | 17.47 ns (as v3) | 17.47 ns | 17.47 ns (as v1) | 17.47 ns |
| accelerator port | 9.34 ns (as v3) | 9.34 ns | 18.43 ns (as v1) | 18.43 ns |
| packet buffer | 7.45 ns (as v3) | 7.45 ns | 7.45 ns | 6.65 ns |
| DMA | 42.25 ns | 42.70 ns | 42.01 ns | 54.48 ns |
| registers | 12.82 ns (as v3) | 12.82 ns | 13.16 ns (as v1) | 13.16 ns |
<!-- /report:blocks_sky130 -->

Critical paths, ASAP7 typical:

<!-- report:paths -->
| block | ns | critical path | synthesized in |
|---|---|---|---|
| nic_top (whole design) | 1.44 | `s_axis_rx_tdata[43]` to `u_rx_parser.ip_ok_q`, 35 cells | v4 |
| parser | 1.54 | `s_tdata_i[47]` to `ip_ok_q`, 31 cells | v3 |
| UDP checksum | 2.43 | `beat_i[0]` to `udp_csum_ok_o`, 51 cells | v3 |
| flow table | 2.77 | `tbl_idx_i[2]` to `tbl_rdata_o[21]`, 10 cells | v3 |
| accelerator port | 1.43 | `beat_i[0]` to `u_realigner.out_first_o`, 32 cells | v3 |
| packet buffer | 0.99 | `u_meta_fifo.rd_ptr_q` to `meta_o[13]`, 12 cells | v3 |
| DMA | 5.77 | `desc_tail_i[17]` to `meta_ready_o`, 28 cells | v4 |
| registers | 1.74 | `slow_lat_i[13]` to `u_slow_hist.bins_q`, 44 cells | v3 |
<!-- /report:paths -->

The `dma_top` number on its own is not a real path. In v1 the block
passes the cycle counter through a subtraction to a latency output; from
v2 on its worst path runs from a ring tail input to the packet buffer's
ready output. As a block both ends are charged the 40% budgets. Inside
`nic_top` both ends are flops, and `nic_top` is the number to go by.

## What is left out

- No MAC, no PCS, no transmit side.
- No place and route, so no wire delay, no clock tree and no congestion.
- The AXI memory is a model. A real PCIe core or interconnect has its own
  rules about burst sizes and ordering beyond what AXI4 says.
- One clock. A real design has the MAC on a recovered clock and a crossing
  in front of this.
