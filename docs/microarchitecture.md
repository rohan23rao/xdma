# Microarchitecture

What each block does, how long it takes and where its critical path is.
The register map and ring formats are in [interface.md](interface.md).

![architecture](img/arch.png)

## The two paths

Every frame goes through the parser and the flow table. After that:

- **Fast path.** A UDP packet that matches a flow entry with `to_accel`
  set has its payload cut out, shifted so that it starts in lane 0, and
  queued for `m_axis_accel`. It is cut through: payload beats leave before
  the frame has ended. The last beat is held until the frame's checks are
  in and carries the verdict.
- **Slow path.** Everything else is written into the packet buffer as it
  arrives. When the frame ends it is either committed (and a record with
  its length, queue, status and timestamp is queued for the DMA) or rolled
  back. The DMA writes committed frames to host memory.

The MAC cannot be stalled. Every place a frame can run out of room drops
the whole frame and counts it: packet buffer full, accelerator FIFO full,
no descriptor or completion slot (if the queue is set to drop).

## Stages

| cycle | fast path | slow path |
|---|---|---|
| 0 | beat on `s_axis_rx` (for the fast path: the beat that completes the UDP header) | the same |
| 1 | parser register; header fields and IP checksum done on the beat that completes the header | the same |
| 2 | flow table compare, steering decision registered | beat written to the packet buffer |
| 3 | payload bytes selected, realigner register | |
| 4 | accelerator FIFO write | |
| 5 | first payload beat on `m_axis_accel` | |
| last + 2 | | commit or rollback, record queued |

![receive pipeline](img/rx_parser.png)

## Parser (`rtl/rx/rx_parser.sv`)

Ethernet II, one optional 802.1Q tag, IPv4 with any header length, UDP.
One register stage. Fields are picked by byte position: every lane
compares its byte index in the frame with the offset of each field. The
offsets move with the tag (IP header at 14 or 18) and the header length
(UDP header at that plus 4 x IHL), so nothing is aligned to a beat.

The IPv4 header checksum is summed here as the header goes by, in the
carry-save form described under the UDP checksum.

- Latency: 1 cycle.
- Critical path: input beat, ethertype compare, layer 3 offset, per-lane
  compares, carry-save rows, compare, `ip_ok` flop.

## UDP checksum (`rtl/rx/rx_csum.sv`)

Beside the parser's output. Each beat adds its four 16-bit words to a
ones' complement sum. Bytes before the UDP header and after the UDP length
(Ethernet padding) are masked. The pseudo-header is added at the end.

The running sum is kept as two 16-bit words, a sum word and a carry word,
and no carry is propagated while the frame goes by. A ones' complement sum
wraps its carry out back into bit 0, so in a carry-save row the carry
word's top bit goes to its bottom bit and nothing else is needed. Six
words (two held, four new) reduce to two in three levels of full adders.
The check at the end needs no adder either: the two words add up to
0xFFFF exactly when one is the inverse of the other, or when both are
0xFFFF.

- Latency: verdict with the frame's last beat, one stage after the parser.
- Critical path: beat, byte mask, carry-save rows for the beat and the
  pseudo-header, compare. The mask and the control around it are now most
  of it.

## Flow table (`rtl/rx/flow_steer.sv`)

16 entries in flops, all compared at once: destination address, port and
optionally source address. Lowest index wins. The action is a queue or the
accelerator, and a flow id.

- Latency: 1 cycle.
- Critical path: header fields, 80-bit compare per entry, priority select,
  action mux.

## Realigner and accelerator port (`rtl/rx/realigner.sv`, `accel_port.sv`)

The payload starts wherever the headers end. The realigner shifts the
first beat down by its start lane, keeps what does not fill an output beat
in a residue register of up to seven bytes, and joins it with the front of
the next beat.

The payload offset is 14 or 18 plus a multiple of 4 plus 8, so it is 2 or
6 mod 8 and never anything else. The stress test's coverage found that:
six of its eight offset bins cannot be hit. The realigner is still written
for all eight.

The accelerator port queues realigned beats in a 32-beat FIFO. If the FIFO
cannot take a packet's first beat the packet is dropped whole. If it fills
mid-packet the packet is ended early with the discard flag; one slot is
always kept for that beat.

- Latency: 2 cycles from a payload beat entering the port to the FIFO
  output; the last beat 1 more. 5 cycles from the beat that completes the
  UDP header on `s_axis_rx` to the first beat out.
- Critical path: byte counts, two shifters, output register.

## Packet buffer (`rtl/rx/pkt_buffer.sv`)

A 2048-word memory with a write pointer, a commit pointer and a read
pointer. Frames are written before anyone knows whether they will be kept.
Commit moves the commit pointer past the frame; rollback moves the write
pointer back. The read side never sees past the commit pointer.

The memory has a write port and a read port (`sram_1r1w`), so the DMA
reads while frames arrive. The two ports never use the same address in the
same cycle: the read pointer stays behind the commit pointer and the write
pointer is at or ahead of it. An assertion checks that. Words read go
through a small output FIFO.

- Latency: a frame is readable 1 cycle after its last beat, first word out
  2 cycles later.
- Critical path: pointers, full compare, write enable.

## DMA (`rtl/dma/`)

![dma](img/dma.png)

Three engines run side by side. Each has its own AXI traffic and none
waits for another except where the ordering rule says so.

**Descriptor fetch** (`desc_fetch.sv`). Each queue has a 16-entry FIFO of
descriptors. When a queue's ring holds descriptors that have not been read
and the FIFO has room, one read burst brings in up to eight: not past the
end of the ring, not across a 4 KB boundary. One burst is in flight at a
time and the queues take turns. The hardware head counts descriptors read,
so it can be up to 16 ahead of descriptors used.

**Write engine** (`dma_wr.sv`). A packet starts when its queue has a
descriptor in the FIFO, a free completion slot and room for one more
packet record. It writes min(frame length, buffer length) bytes in bursts
of up to 16 beats, split at 4 KB boundaries. A burst's address is issued
only when all of its data is ready, and AW and the first W beat are raised
together. The engine never holds AW waiting for data and W never waits for
AWREADY. When the packet's last beat has left the packet buffer the next
packet starts in the next cycle. Nothing waits for write responses here;
`AXI_LIMIT` bounds how many bursts are open.

**Completion writer** (`cpl_wr.sv`). Finished packets queue here as
records, in order. Each record carries the number of the packet's last
data burst. Data bursts share one AXI ID, so their responses come back in
order and a counter of responses is enough: the record at the head is
released when the counter has reached its burst. Then its completion entry
goes to the write engine (2 beats, a different AXI ID), and the completion
head moves when that write's response is back.

**Shared completion bursts.** The write engine stages one completion burst
per queue. An entry whose slot follows the staged burst directly in memory
joins it, up to eight entries, never across a 4 KB boundary. A staged
burst is launched when no data burst wants the slot. Otherwise data goes
first, until the staged burst is in the way of its queue's next entry
(full, ring wrapped, page ended) or eight data bursts have passed it. So
when the limit on open bursts is what holds the path up, eight packets
cost nine bursts instead of sixteen, and when it is not, a completion
leaves as early as before. One response then retires several entries; the
head moves one entry per cycle.

![rings](img/rings.png)

That release condition is the ordering rule. Software reads the buffer as
soon as it sees the completion entry, so the data has to be in memory
first, and on AXI the only proof of that is the B response. W beats that
an interconnect has accepted may still be queued inside it. Within a
queue completions are written in packet order. Between queues the order
is not kept.

A queue with nothing in its FIFO stalls the path until a descriptor
arrives. With drop enabled for the queue the packet is dropped instead,
but only when there is no descriptor anywhere: FIFO empty, ring empty and
no read in flight.

The slot address of each completion ring is a register that steps by 16
and goes back to the base at the end of the ring, and the size and
address of the next descriptor read are worked out a cycle before the
read is issued. Neither computes a 64-bit address on the way out.

- Latency: a 64-byte frame has its completion in memory two memory round
  trips after it reaches the head of the packet buffer (data, then
  completion). The descriptor read is off the packet's path.
- Critical path: descriptor ring head, entries to the end of the ring and
  to the page boundary, fetch plan register.

## Registers (`rtl/csr/`)

AXI4-Lite, one access at a time, answer in the next cycle. Event counters,
per-queue packet and byte counters, two eight-bin latency histograms with
power-of-two bin edges, and interrupt coalescing per queue: a count
threshold and a timer, level output, cleared by the write of the consumed
index.
