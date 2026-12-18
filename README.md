# nic_dma

The receive side of a 10 G Ethernet NIC. Frames come from the MAC on a
64-bit stream, are parsed down to UDP and matched against a small flow
table. A matched flow can go two ways: its UDP payload straight to an
on-chip accelerator port a few cycles later, or the whole frame into host
memory through a descriptor ring and an AXI4 master. Everything else goes
to host memory on a default queue.

I built it to learn what a receive path costs when it can never push back
on the wire: where frames have to be dropped, what the host's memory
latency does to throughput, and how far the latency of the direct path can
be pushed down.

![architecture](docs/img/arch.png)

Simulated with Verilator and cocotb. Synthesized with yosys and abc and
timed with OpenSTA on ASAP7 (7 nm predictive) and sky130. Synthesis only,
no place and route.

## Results

<!-- report:summary -->
|  | clock, ns | bus rate, Gb/s | fast path, cycles | fast path, ns | slow path 64 B, cycles | slow path 64 B, ns | slow path kept at wire rate, 64 B | 1518 B | cells | flops |
|---|---|---|---|---|---|---|---|---|---|---|
| **v1** | 2.82 | 22.7 | 5 | 14.1 | 198 | 559 | 5.4% | 25.4% | 61,016 | 13,237 |
<!-- /report:summary -->

- **clock**: smallest period that meets timing for the whole design,
  ASAP7 typical corner, packet buffer memory as a black box.
- **bus rate**: 64 bits per clock at that period. 10 G Ethernet needs
  10.3.
- **fast path**: the beat on `s_axis_rx` that completes the UDP header to
  the first payload beat on `m_axis_accel`, 64-byte frames, accelerator
  always ready.
- **slow path**: first beat of a 64-byte frame to its completion entry
  being in host memory, one frame at a time, memory that answers after 50
  cycles.
- **slow path at wire rate**: share of back-to-back 64-byte and 1518-byte
  frames that reach host memory, one queue, same memory.
- **cells, flops**: whole design without the packet buffer memory.

![slow path throughput](docs/img/slow_throughput.png)

![clock period](docs/img/clock_period.png)

How these are measured and what they leave out is in
[docs/results.md](docs/results.md).

## Iterations

Newest first. Each one starts from what the synthesis, timing and benchmark
reports of the one before it said.

### v1: baseline

The simplest thing that is correct. The slow path is store and forward: a
frame is written into the packet buffer as it arrives and thrown away if it
turns out bad or the buffer fills. The DMA then handles one packet from
start to finish before it looks at the next: read a descriptor, write the
data, wait for every write response, write the completion entry, wait for
that response. The fast path starts sending payload before the frame has
ended and marks the last beat if the frame was bad.

**What the reports say.**

- The fast path is 5 cycles and does not lose frames at wire rate.
- The slow path makes three round trips to memory per packet, one after
  the other. With memory that answers in 50 cycles a 64-byte frame takes
  198 cycles, and at wire rate about 5% of 64-byte frames get through. The
  rest are dropped at the packet buffer, whole, and counted.
- The packet buffer memory has one port and writes own it. At wire rate a
  beat arrives in all but three cycles per frame, so the DMA can read only
  in the gaps.
- The clock is set by the IPv4 header checksum in the parser, which is
  folded in the cycle the header arrives: 67 gates from the input pins to
  a flop. The UDP checksum is worse on its own (101 gates) but sits
  behind a register.

## Microarchitecture

[docs/microarchitecture.md](docs/microarchitecture.md) has each block, its
latency and its critical path. [docs/interface.md](docs/interface.md) has
the ports, the ring formats and the register map.

## What limits it now

- Slow path throughput. One packet occupies the DMA for three memory round
  trips. Nothing overlaps.
- The clock. Checksum arithmetic on the input beat with no register in
  front of it.

## Verification

<!-- report:verification -->
|  | v1 |
|---|---|
| test files | 13 |
| tests | 81 |
| failing | 0 |
| coverage bins hit | 84 |
| coverage bins | 90 |
| frames in the soak runs | 104,000 |
| cycles in the soak runs | 10,873,656 |
| mutations | 23 |
| mutations killed | 23 |
<!-- /report:verification -->

Every frame the testbench sends is classified by a Python model first, and
every output (accelerator beats, buffer contents, completion entries,
counters) is compared with that. [docs/verification.md](docs/verification.md)
has the test list, the coverage bins, the assertions and the mutations.

## Running it

    make lint                 # verilator -Wall, style checks, slang
    make test                 # every test, stress last (about 10 minutes)
    make test TEST=test_rings # one file
    make bench                # benchmark, writes sim/bench.json
    make mutate               # mutation set (about 30 minutes)
    make -C syn all           # synthesis and timing, all blocks
    scripts/report.py --plots # tables and plots from results/

## Layout

    rtl/pkg      types and constants
    rtl/common   fifo, reset synchronizer, memory model
    rtl/rx       parser, checksums, flow table, realigner, accelerator port,
                 packet buffer
    rtl/dma      descriptor fetch, write engine, completion writer
    rtl/csr      registers, counters, histograms, interrupt coalescing
    rtl/top      nic_top
    tb/models    frame builder, reference model, AXI memory, host driver
    tb/tests     cocotb tests and the benchmark
    syn          yosys + OpenSTA flow
    results/vN   measured numbers for each version
