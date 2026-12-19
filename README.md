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
| **v4** | 1.44 | 44.3 | 5 | 7.2 | 135 | 195 | 56.2% | 82.6% | 98,058 | 22,028 |
| **v3** | 1.53 | 41.9 | 5 | 7.6 | 135 | 206 | 36.3% | 82.6% | 87,754 | 19,592 |
| **v2** | 2.83 | 22.6 | 5 | 14.1 | 135 | 382 | 36.3% | 82.6% | 86,570 | 19,130 |
| **v1** | 2.82 | 22.7 | 5 | 14.1 | 198 | 559 | 5.4% | 25.4% | 61,016 | 13,237 |
<!-- /report:summary -->

- **clock**: smallest period that meets timing for the whole design,
  ASAP7 typical corner, packet buffer memory as a black box.
- **bus rate**: 64 bits per clock at that period. 10 G Ethernet needs
  10.3.
- **fast path**: the beat on `s_axis_rx` that completes the UDP header to
  the first payload beat on `m_axis_accel`, 64-byte frames, accelerator
  always ready.
- **slow path**: last beat of a 64-byte frame to its completion entry
  being in host memory, one frame at a time, memory that answers after 50
  cycles.
- **slow path at wire rate**: share of back-to-back 64-byte and 1518-byte
  frames that reach host memory, two queues, same memory.
- **cells, flops**: whole design without the packet buffer memory.

![slow path throughput](docs/img/slow_throughput.png)

![clock period](docs/img/clock_period.png)

How these are measured and what they leave out is in
[docs/results.md](docs/results.md).

## Iterations

Newest first. Each one starts from what the synthesis, timing and benchmark
reports of the one before it said.

### v4: completion entries share bursts

**What the v3 reports said.** The slow path was held by the limit on open
write bursts, not by anything inside the design. `AXI_LIMIT` resets to 4.
A 64-byte packet costs two bursts, its data and its completion entry, and
with 50-cycle memory four bursts come back about every 58 cycles: one
packet per 30 cycles against one per 11 on the wire. 36% were kept.

**What changed.** The data of two packets cannot share a burst, the
buffers are apart. Their completion entries can: they are neighbours in
the ring.

- The write engine stages one completion burst per queue. An entry whose
  slot follows the staged burst in memory joins it, up to eight entries,
  not across a 4 KB boundary.
- A staged completion burst is launched when no data burst wants the slot.
  Otherwise data goes first, until the staged burst blocks its queue's
  next entry or eight data bursts have gone past it.
- One write response now retires several entries. Each queue keeps its own
  list of entries in flight, because bursts of different queues are no
  longer launched in packet order.

**Result.** Same benchmark, two queues, share of frames kept at wire rate.

| memory latency | frame | v3 | v4 |
|---|---|---|---|
| 50 cycles | 64 B | 36.3% | 56.2% |
| 50 cycles | 128 B | 57.2% | 86.1% |
| 50 cycles | 256 B | 69.7% | 80.8% |
| 50 cycles | 1518 B | 82.6% | 82.6% |
| 50 cycles | IMIX | 55.7% | 60.1% |
| 20 cycles | 64 B | 69.6% | 100.0% |
| 20 cycles | IMIX | 90.3% | 96.9% |

The latency of a lone packet is the same as in v3 at every size and every
memory latency: with nothing else waiting, a completion leaves at once.

**Cost.** 87,754 to 98,058 cells and 19,592 to 22,028 flops: a 16-beat
staging FIFO and a list of entries in flight for each queue. The clock
reads 1.44 ns against 1.53; that is about the noise of the flow and I do
not count it. Under saturation a completion can now sit behind up to eight
data bursts; a test holds that bound for a lone packet on one queue while
another queue fills every slot. The order of completions between queues
is no longer the order of the packets. Within a queue it still is.

**What went wrong on the way.**

- The first version staged a single burst and launched completions ahead
  of data, as before. In the test I wrote for it 1 burst of 253 carried
  more than one entry. A completion that goes first never waits long
  enough to get a neighbour, and with two queues taking turns two entries
  in a row are never neighbours anyway. Hence one staged burst per queue
  and data first.
- The benchmark then said 64-byte throughput had fallen to 8%. The drop
  counter in the same run said 61% were kept. The benchmark counted
  completion write responses, which had been one per packet until now. It
  counts entries now. I re-ran the changed benchmark on v1, v2 and v3 and
  the three result files came out identical to the stored ones, byte for
  byte.
- A mutation that lets a shared burst grow past 16 beats survived. The
  staging FIFO is 16 beats deep, so the burst cannot grow further whatever
  the comparison says. I replaced the mutation with one that joins an
  entry to the wrong slot, and added a test that fills a burst to exactly
  16 beats, which the first test never did.

### v3: the clock

**What the v2 reports said.** The whole design closed at 2.83 ns and the
worst path had not moved since v1: 69 cells from the input pins through
the IPv4 header checksum to one flop in the parser. The UDP checksum block
on its own was worse, 4.35 ns and 101 cells. Both fold a ones' complement
sum with full carry-propagate adders in the cycle the data arrives.

**What changed.**

- Both checksums keep their running sum as two words, sum and carry, and
  never propagate a carry. The end-around carry of ones' complement
  arithmetic is a wire in that form. The final check compares the two
  words with each other and needs no adder.
- The number of valid bytes in a beat comes from a priority encode of
  `tkeep` instead of a population count. `tkeep` is contiguous; an
  assertion holds the MAC to that.
- The parser's field muxes are steered by a registered "not in a frame"
  flag instead of one worked out from `tvalid` in the same cycle.
- With the checksums out of the way I listed the worst slack per register
  for the whole design and gave three more paths a register stage: the
  completion slot address (now stepped, not computed), the descriptor
  fetch plan, and the fast path's latency output.

**Result.**

| | v2 | v3 |
|---|---|---|
| clock, ASAP7 typical | 2.83 ns | 1.53 ns |
| clock, ASAP7 slow | 4.25 ns | 2.32 ns |
| clock, sky130 | 19.15 ns | 9.12 ns |
| parser alone | 2.63 ns | 1.54 ns |
| UDP checksum alone | 4.35 ns | 2.43 ns |
| fast path | 5 cycles, 14.1 ns | 5 cycles, 7.6 ns |
| 64 B slow path latency, median | 135 cycles, 382 ns | 135 cycles, 206 ns |

Nothing changed in cycles: the benchmark's median latencies are within one
cycle of v2 and its throughput shares within one percentage point.

**Cost.** 86,570 to 87,754 cells, which is inside the noise of the flow,
and 19,130 to 19,592 flops for the new register stages and the wider
checksum state.

**What went wrong on the way.**

- One of my mutations stopped meaning anything. It made the old compare
  accept a sum of zero; in the new form the matching edit accepts a state
  that no input can produce, so no test can kill it. I replaced it with
  one that drops a bit from the compare.
- After the reset problem in v2 I added a check to the timing script that
  counts flop data pins the reset can reach. It reported zero. I ran it on
  the v2 commit that had the bug and it still reported zero: it used a
  command OpenSTA does not have, inside a `catch`. Fixed, it found 2,944
  pins on that commit. Then it failed the whole design for one pin, the
  second flop of the reset synchronizer, which I had to exclude.
- The checksum block on its own still reports 2.43 ns, mostly the byte
  mask plus the 40% input and output budgets a block is charged. In the
  whole design it is not near the top of the list.

### v2: the slow path stops waiting for itself

**What the v1 reports said.** A packet held the DMA for three memory round
trips in a row, and the packet buffer could not be read while a frame was
arriving. 5.4% of 64-byte frames and 25% of 1518-byte frames survived wire
rate with memory that answers in 50 cycles.

**What changed.**

- Descriptors are read ahead of the packets that need them, up to eight
  per burst into a 16-entry FIFO per queue. The read is off the packet's
  path.
- Packets overlap. The write engine starts the next packet as soon as the
  last beat of the current one has left the packet buffer. It no longer
  waits for write responses.
- The ordering rule moved to the completion writer. Finished packets queue
  there with the number of their last data burst, and an entry is written
  only when that burst's response has been counted.
- The packet buffer memory has a write port and a read port.

**Result.** Same benchmark, two queues, memory latency 50 cycles.

| | v1 | v2 |
|---|---|---|
| 64 B kept at wire rate | 5.4% | 36.3% |
| 1518 B kept at wire rate | 25.4% | 82.6% |
| IMIX kept at wire rate | 8.3% | 56.3% |
| 64 B slow path latency, median | 198 cycles | 135 cycles |
| 1518 B slow path latency, median | 406 cycles | 345 cycles |

With memory that answers in 20 cycles, 256-byte frames and longer now get
through at wire rate with at most 5% lost; v1 lost at least two thirds
of them.

**Cost.** 61,016 to 86,570 cells and 13,237 to 19,130 flops. The two
descriptor FIFOs are 2,732 of the new flops; the rest is the record queue
and the completion staging. The clock did not move (2.82 to 2.83 ns): the
critical path is still the parser's checksum. Descriptor reads per packet
went from 2.00 to 2.32 beats in the benchmark, because descriptors read
ahead and not used by the end of a run are counted. The first packet
after a queue is enabled still waits for a descriptor read (203 cycles for
64 bytes; the other 199 in the run took 127 to 143).

**What went wrong on the way.**

- My first completion release was one burst early: it compared against the
  number of the last burst issued minus one. No test saw it because the
  memory model's responses were close together. The assertion I had
  written independently of the counters (`a_cpl_after_data`, which keeps
  its own list of open bursts) fired on the first system test.
- I pushed descriptors into the FIFO on the first beat of the two instead
  of the second, so every cookie was wrong. The golden model caught it.
- With only the DMA changed and the one-port memory kept, 64-byte frames
  went to 36% but 256-byte frames stayed at 9% and 1518-byte frames at 33%
  whatever the memory latency. Reads were still being starved by writes.
  That measurement (`results/v2/bench_one_port.json`) is why the second
  port went in.
- The first synthesis of the whole design came back at 10.3 ns. I had put
  the descriptor FIFO's storage in the same block as its reset, so the
  reset became a data input to 2,732 write enables, and the flow times
  reset as an unbuffered ideal net with a very slow edge. Moving the
  storage to a block without reset brought it back to 2.83 ns.
- The stall counter counted packets waiting for a descriptor read that was
  already in flight. It now counts only waits that software caused.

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

- The memory behind the AXI master. With four open bursts and 50-cycle
  memory, eight small packets need nine bursts and a 1518-byte frame needs
  twelve. `AXI_LIMIT` goes up to 15 if the slave allows it. I have not
  measured other settings.
- The fast path is five cycles. One of them is the register between the
  realigner and the accelerator FIFO. The payload only ever starts in lane
  2 or 6, so the realigner could be a two-way mux and might fit in the
  FIFO's write cycle. Not tried.
- The clock has no single worst path left. In v3 the ten slowest registers
  were within 13% of each other, spread over the parser, the register
  block, the descriptor fetch, the checksum and the write engine.

## Verification

<!-- report:verification -->
|  | v4 | v3 | v2 | v1 |
|---|---|---|---|---|
| test files | 14 | 13 | 13 | 13 |
| tests | 89 | 86 | 86 | 81 |
| failing | 0 | 0 | 0 | 0 |
| coverage bins hit | 84 | 84 | 84 | 84 |
| coverage bins | 90 | 90 | 90 | 90 |
| frames in the soak runs | 104,000 | 104,000 | 104,000 | 104,000 |
| cycles in the soak runs | 10,742,957 | 10,747,634 | 10,747,982 | 10,873,656 |
| mutations | 29 | 25 | 25 | 23 |
| mutations killed | 29 | 25 | 25 | 23 |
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
    make -C syn asap7 sky130  # synthesis and timing, all blocks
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
