# Results

Every number here is copied by `scripts/report.py` from files under
`results/vN/`, which the benchmark, the synthesis flow and the test runs
write. Nothing is typed in.

## Versions

<!-- report:commits -->
| version | commit |
|---|---|
| v1 | not tagged yet |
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
| frame | v1 |
|---|---|
| 64 B | 5 / 6 cycles, 14.1 / 16.9 ns |
| 128 B | 5 / 6 cycles, 14.1 / 16.9 ns |
| 256 B | 5 / 6 cycles, 14.1 / 16.9 ns |
| 512 B | 5 / 6 cycles, 14.1 / 16.9 ns |
| 1024 B | 5 / 6 cycles, 14.1 / 16.9 ns |
| 1518 B | 5 / 5 cycles, 14.1 / 14.1 ns |
<!-- /report:fast -->

## Slow path latency

First beat of the frame to the completion entry's write response, one
frame at a time, 200 frames per size.

<!-- report:slow -->
| memory latency, cycles | frame | v1 |
|---|---|---|
| 20 | 64 B | 107 (worst 118), 302 ns |
| 20 | 128 B | 123 (worst 133), 347 ns |
| 20 | 256 B | 140 (worst 150), 395 ns |
| 20 | 512 B | 174 (worst 185), 491 ns |
| 20 | 1024 B | 242 (worst 253), 683 ns |
| 20 | 1518 B | 307 (worst 319), 867 ns |
| 50 | 64 B | 198 (worst 208), 559 ns |
| 50 | 128 B | 213 (worst 224), 601 ns |
| 50 | 256 B | 230 (worst 240), 649 ns |
| 50 | 512 B | 264 (worst 275), 745 ns |
| 50 | 1024 B | 337 (worst 351), 951 ns |
| 50 | 1518 B | 406 (worst 419), 1146 ns |
| 100 | 64 B | 347 (worst 357), 980 ns |
| 100 | 128 B | 362 (worst 374), 1022 ns |
| 100 | 256 B | 380 (worst 392), 1073 ns |
| 100 | 512 B | 414 (worst 424), 1169 ns |
| 100 | 1024 B | 536 (worst 549), 1513 ns |
| 100 | 1518 B | 658 (worst 668), 1858 ns |
| 200 | 64 B | 647 (worst 657), 1827 ns |
| 200 | 128 B | 663 (worst 674), 1872 ns |
| 200 | 256 B | 680 (worst 692), 1920 ns |
| 200 | 512 B | 714 (worst 723), 2016 ns |
| 200 | 1024 B | 937 (worst 948), 2645 ns |
| 200 | 1518 B | 1156 (worst 1172), 3264 ns |
<!-- /report:slow -->

## Slow path throughput

Frames offered at wire rate for 60,000 cycles to flows that go to host
memory. Delivered frames per offered frame; the rest are dropped whole at
the packet buffer and counted.

<!-- report:throughput -->
| frame | v1 |
|---|---|
| 64 B | 5.4%, 4.89 / kcycle, 1.73 Mpps |
| 128 B | 7.1%, 3.76 / kcycle, 1.33 Mpps |
| 256 B | 6.7%, 1.91 / kcycle, 0.68 Mpps |
| 512 B | 24.7%, 3.69 / kcycle, 1.31 Mpps |
| 1024 B | 33.2%, 2.53 / kcycle, 0.90 Mpps |
| 1518 B | 25.4%, 1.31 / kcycle, 0.47 Mpps |
| imix | 8.3%, 1.70 / kcycle, 0.60 Mpps |
<!-- /report:throughput -->

The same with different memory latencies and numbers of queues, IMIX:

<!-- report:sweep -->
| frame (v1) | 1 queue, memory 50 | 2 queues, memory 50 | 4 queues, memory 50 | 2 queues, memory 20 | 2 queues, memory 100 | 2 queues, memory 200 |
|---|---|---|---|---|---|---|
| 64 B | 5.4%, 1.74 Mpps | 5.4%, 1.73 Mpps | 5.4%, 1.73 Mpps | 9.7%, 3.12 Mpps | 3.1%, 1.00 Mpps | 1.7%, 0.54 Mpps |
| 128 B | 7.1%, 1.33 Mpps | 7.1%, 1.33 Mpps | 7.1%, 1.33 Mpps | 10.9%, 2.03 Mpps | 4.6%, 0.85 Mpps | 2.7%, 0.50 Mpps |
| 256 B | 6.7%, 0.68 Mpps | 6.7%, 0.68 Mpps | 6.7%, 0.68 Mpps | 8.0%, 0.81 Mpps | 5.2%, 0.53 Mpps | 3.6%, 0.36 Mpps |
| 512 B | 24.9%, 1.32 Mpps | 24.7%, 1.31 Mpps | 24.7%, 1.31 Mpps | 33.4%, 1.76 Mpps | 14.6%, 0.77 Mpps | 9.1%, 0.48 Mpps |
| 1024 B | 33.2%, 0.90 Mpps | 33.2%, 0.90 Mpps | 33.2%, 0.90 Mpps | 33.2%, 0.90 Mpps | 21.8%, 0.59 Mpps | 12.5%, 0.34 Mpps |
| 1518 B | 25.4%, 0.47 Mpps | 25.4%, 0.47 Mpps | 25.4%, 0.47 Mpps | 33.1%, 0.61 Mpps | 19.8%, 0.36 Mpps | 14.2%, 0.26 Mpps |
| imix | 7.9%, 0.57 Mpps | 8.3%, 0.60 Mpps | 8.5%, 0.62 Mpps | 7.9%, 0.57 Mpps | 6.6%, 0.48 Mpps | 4.0%, 0.29 Mpps |
<!-- /report:sweep -->

## Fast path throughput

The same offered load to flows that go to the accelerator port, which is
always ready.

<!-- report:fast_throughput -->
| frame | v1 |
|---|---|
| 64 B | 100.0%, 0 dropped |
| 128 B | 100.0%, 0 dropped |
| 256 B | 100.0%, 0 dropped |
| 512 B | 100.0%, 0 dropped |
| 1024 B | 99.9%, 0 dropped |
| 1518 B | 99.8%, 0 dropped |
| imix | 100.0%, 0 dropped |
<!-- /report:fast_throughput -->

## Bus cost

AXI beats per packet and the share of write beats that carry packet bytes.

<!-- report:dma -->
| frame | v1 |
|---|---|
| 64 B | 10.0 write, 2.0 read, 2.0 bursts, 62% |
| 128 B | 18.0 write, 2.0 read, 2.0 bursts, 78% |
| 256 B | 34.0 write, 2.0 read, 3.0 bursts, 88% |
| 512 B | 66.0 write, 2.0 read, 5.0 bursts, 93% |
| 1024 B | 130.0 write, 2.0 read, 9.0 bursts, 97% |
| 1518 B | 192.0 write, 2.0 read, 13.0 bursts, 98% |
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
| block | v1 |
|---|---|
| nic_top (whole design) | 2.82 ns, 61,016 cells, 13,237 flops |
| parser | 2.63 ns, 2,775 cells, 333 flops |
| UDP checksum | 4.35 ns, 1,008 cells, 40 flops |
| flow table | 2.77 ns, 9,748 cells, 1,795 flops |
| accelerator port | 2.77 ns, 15,117 cells, 3,580 flops |
| packet buffer | 1.04 ns, 10,832 cells, 2,721 flops |
| DMA | 6.42 ns, 14,537 cells, 3,299 flops |
| registers | 1.71 ns, 7,957 cells, 1,490 flops |
<!-- /report:blocks_tt -->

ASAP7, slow corner:

<!-- report:blocks_ss -->
| block | v1 |
|---|---|
| nic_top (whole design) | 4.26 ns |
| parser | 3.95 ns |
| UDP checksum | 6.54 ns |
| flow table | 4.19 ns |
| accelerator port | 4.14 ns |
| packet buffer | 1.54 ns |
| DMA | 9.69 ns |
| registers | 2.60 ns |
<!-- /report:blocks_ss -->

sky130, typical corner:

<!-- report:blocks_sky130 -->
| block | v1 |
|---|---|
| nic_top (whole design) | 19.75 ns |
| parser | 20.28 ns |
| UDP checksum | 31.95 ns |
| flow table | 17.47 ns |
| accelerator port | 18.43 ns |
| packet buffer | 6.65 ns |
| DMA | 54.48 ns |
| registers | 13.16 ns |
<!-- /report:blocks_sky130 -->

Critical paths, ASAP7 typical:

<!-- report:paths -->
| block | ns | critical path | synthesized in |
|---|---|---|---|
| nic_top (whole design) | 2.82 | `s_axis_rx_tvalid` to `u_rx_parser.ip_ok_q`, 67 cells | v1 |
| parser | 2.63 | `s_tvalid_i` to `st_q`, 61 cells | v1 |
| UDP checksum | 4.35 | `beat_i[3]` to `udp_csum_ok_o`, 101 cells | v1 |
| flow table | 2.77 | `tbl_idx_i[2]` to `tbl_rdata_o[21]`, 10 cells | v1 |
| accelerator port | 2.77 | `cyc_i[0]` to `lat_o[11]`, 13 cells | v1 |
| packet buffer | 1.04 | `beat_valid_i` to `drop_full_stb_o`, 5 cells | v1 |
| DMA | 6.42 | `cyc_i[0]` to `lat_o[0]`, 34 cells | v1 |
| registers | 1.71 | `slow_lat_i[13]` to `u_slow_hist.bins_q`, 43 cells | v1 |
<!-- /report:paths -->

The `dma_top` number on its own is not a real path in v1. The block passes
the cycle counter straight through to a latency output with a subtraction
on the way, and as a block both ends are charged the 40% budgets. Inside
`nic_top` both ends are flops.

## What is left out

- No MAC, no PCS, no transmit side.
- No place and route, so no wire delay, no clock tree and no congestion.
- The AXI memory is a model. A real PCIe core or interconnect has its own
  rules about burst sizes and ordering beyond what AXI4 says.
- One clock. A real design has the MAC on a recovered clock and a crossing
  in front of this.
