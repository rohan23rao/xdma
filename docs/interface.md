# Interface

Ports of `nic_top`, the ring formats and the register map. One clock, one
active-low reset (asynchronous assert, synchronized release inside).

Parameters: `NUM_Q` receive queues (default 2, at most 4), `FLOWS` flow
table entries (default 16).

## Frames in: `s_axis_rx`

| signal | width | |
|---|---|---|
| `tvalid` | 1 | |
| `tready` | 1 | constant 1 |
| `tdata` | 64 | first byte on the wire in bits 7:0 |
| `tkeep` | 8 | all ones except on the last beat, where it is contiguous from bit 0 |
| `tlast` | 1 | |
| `tuser` | 1 | at `tlast`: the MAC saw an FCS error |

Frames start at the destination MAC address and have the FCS stripped.
The MAC cannot be stalled, so `tready` never drops. When there is no room
the frame is dropped whole and a counter says why. A frame is never cut
short on its way to host memory because of a full buffer.

## Payload out: `m_axis_accel`

| signal | width | |
|---|---|---|
| `tvalid`, `tready` | 1 | |
| `tdata` | 64 | UDP payload, first payload byte in bits 7:0 of the first beat |
| `tkeep` | 8 | as above |
| `tlast` | 1 | |
| `tuser` | 1 | at `tlast`: discard this packet |
| `flow_id` | 16 | from the flow table entry, stable for the whole packet |

Only packets that match a flow table entry with `to_accel` set come out
here. The payload starts before the frame has ended, so the checks that
need the whole frame (FCS, UDP checksum, length) arrive with the last
beat: `tuser` is set if any of them failed, or if the port's FIFO filled
and the packet was cut. A consumer must not act on a packet before its
last beat. A UDP checksum field of zero means the sender did not compute
one and is not an error. A packet with no payload bytes produces no beats.

If the consumer holds `tready` low until the FIFO fills, new packets are
dropped whole and counted. A packet already under way is cut, ended with
`tuser` set, and counted.

## Host memory: AXI4 master

64-bit data, 64-bit addresses, 2-bit IDs.

- INCR bursts of at most 16 beats. No burst crosses a 4 KB boundary.
- Packet data is written with ID 0, completion entries with ID 1.
  Descriptors are read with ID 0.
- At most `AXI_LIMIT` write bursts are outstanding (issued, no response
  yet).
- A completion entry is issued only after the write response for the last
  data burst of its packet. Software may read the buffer as soon as it
  sees the entry.
- Completion entries of one queue that are neighbours in memory can share
  a burst, up to eight entries. Software cannot tell: every entry is still
  written whole, in ring order, with its phase bit.
- W beats follow the order of the AW channel. There is no interleaving.
- Error responses are counted in `STATUS` and otherwise ignored.

## Rings

Each queue has a descriptor ring and a completion ring in host memory,
each a power-of-two number of 16-byte entries, 2 to 32,768.

Pointers are free-running 16-bit counters. The slot of pointer `p` in a
ring of size `2**n` is `p mod 2**n`. A ring is empty when head equals
tail, so no slot is wasted.

![rings](img/rings.png)

Descriptor, written by software:

| bits | |
|---|---|
| 63:0 | buffer address, 8-byte aligned |
| 95:64 | buffer length in bytes |
| 111:96 | cookie, copied to the completion entry |
| 127:112 | ignored |

Software fills slots and then writes `Q_DESC_TAIL`: the number of
descriptors posted so far, mod 65,536.

Completion entry, written by the hardware:

| bits | |
|---|---|
| 15:0 | frame length in bytes, before any truncation |
| 31:16 | status, see below |
| 47:32 | flow id, 0 with no match |
| 55:48 | queue |
| 95:64 | cycle counter when the frame's first beat arrived |
| 111:96 | cookie of the descriptor that was used |
| 127 | phase |

One packet uses one descriptor and produces one completion entry, in
order within its queue. If the frame is longer than the buffer, the first `buffer length`
bytes are written, nothing past them, and the status says so.

The phase bit is 1 on the first pass over the completion ring, 0 on the
second, and so on. Software keeps its own index, looks at the next slot,
and takes the entry if the phase bit is the one expected for this pass. It
never has to read a hardware register on the data path. After consuming
entries it writes `Q_CPL_TAIL`, which frees the slots and re-arms the
interrupt.

Status bits:

| bit | name | |
|---|---|---|
| 0 | `IP_CSUM_OK` | IPv4 header checksum verified |
| 1 | `UDP_CSUM_OK` | UDP checksum verified |
| 2 | `NOT_IP` | no usable IPv4 header |
| 3 | `NOT_UDP` | not UDP, or a fragment |
| 4 | `FCS_ERR` | MAC flagged the frame (only delivered with `RX_ALL`) |
| 5 | `TRUNC` | longer than the buffer, cut |
| 6 | `FRAG` | IPv4 fragment |
| 7 | `UDP_CSUM_NONE` | UDP checksum field was zero |
| 8 | `LEN_ERR` | IP or UDP length does not fit the frame |
| 9 | `VLAN` | 802.1Q tag present |
| 10 | `FLOW_HIT` | matched a flow table entry |

Checksums are reported, never acted on: a frame with a bad checksum is
delivered with the OK bit clear.

## Steering

Ethernet II, one optional 802.1Q tag, IPv4 with any header length, UDP.
The key is destination address, destination port and, if the entry asks
for it, source address. Lowest matching entry wins. Fragments and anything
that is not UDP over IPv4 do not match and go to the default queue.

## Registers: AXI4-Lite

32-bit registers, 12-bit byte addresses. A write needs AW and W valid in
the same cycle. Unmapped addresses read zero.

| address | name | |
|---|---|---|
| 0x000 | `ID` | 0x4E494301, read only |
| 0x004 | `CTRL` | [0] receive enable, [1] `RX_ALL`: deliver frames with FCS errors, [5:4] default queue |
| 0x008 | `MAX_LEN` | longest frame accepted, bytes, reset 1518 |
| 0x00C | `AXI_LIMIT` | write bursts outstanding, 1 to 15, reset 4; 0 means 1 |
| 0x010 | `STATUS` | [0] a write got an error response, [1] a read did; write 1 to clear |
| 0x014 | `CYCLES` | cycle counter, the time base of the completion timestamps |
| 0x040 + 4n | event counter n | wraps, read only |

Event counters: 0 frames accepted, 1 packets to the accelerator, 2 dropped
packet buffer full, 3 dropped no descriptor or completion slot, 4 dropped
or cut accelerator FIFO full, 5 dropped FCS error, 6 dropped longer than
`MAX_LEN`, 7 AXI write beats, 8 AXI read beats, 9 packets truncated, 10
times the slow path waited for a descriptor or a completion slot.

Queue `q` at 0x100 + 0x40 q:

| offset | name | |
|---|---|---|
| 0x00, 0x04 | `Q_DESC_BASE` | descriptor ring address, low and high |
| 0x08 | `Q_DESC_SIZE` | log2 of the ring size, 1 to 15 |
| 0x0C | `Q_DESC_TAIL` | descriptors posted |
| 0x10 | `Q_DESC_HEAD` | descriptors the hardware has read, read only |
| 0x14, 0x18 | `Q_CPL_BASE` | completion ring address |
| 0x1C | `Q_CPL_SIZE` | log2 of the ring size |
| 0x20 | `Q_CPL_HEAD` | completion entries written, read only |
| 0x24 | `Q_CPL_TAIL` | completion entries consumed |
| 0x28 | `Q_IRQ_CNT` | interrupt when this many entries are pending |
| 0x2C | `Q_IRQ_TIMER` | or when one has been pending this many cycles |
| 0x30 | `Q_CTRL` | [0] enable, [1] drop when out of descriptors, [2] interrupt enable |
| 0x34 | `Q_PKTS` | packets delivered |
| 0x38 | `Q_BYTES` | bytes of those frames |

Disabling a queue resets its pointers. Program the rings, then enable.

With `Q_CTRL[1]` clear, a queue with no descriptor or no completion slot
holds up the slow path until software catches up; frames meanwhile fill
the packet buffer and are then dropped at the input. With it set, packets
for that queue are dropped and the other queues keep going.

`irq[q]` is a level. It rises when the pending count reaches `Q_IRQ_CNT`
or the oldest pending entry is `Q_IRQ_TIMER` cycles old, and falls when
software writes `Q_CPL_TAIL`.

Flow table entry `e` at 0x400 + 0x10 e:

| offset | |
|---|---|
| 0x0 | destination IPv4 address |
| 0x4 | source IPv4 address |
| 0x8 | [15:0] destination UDP port |
| 0xC | [0] valid, [1] match source address too, [2] to accelerator, [5:4] queue, [31:16] flow id |

Write word 0xC last when adding an entry and first (with valid clear) when
changing one.

Latency histograms at 0x800 (fast path, frame in to first payload beat
out) and 0x820 (slow path, frame in to completion written), eight 32-bit
bins each. Bin 0 counts values below 4 cycles (fast) or 32 cycles (slow),
each later bin is twice as wide, the last takes everything above.
