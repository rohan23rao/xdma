# Verification

cocotb on Verilator, with assertions compiled in. The numbers below are
from the last full run and are filled in by `scripts/report.py`.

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

## How a frame is checked

`tb/models/packets.py` builds frames byte by byte: Ethernet, optional tag,
IPv4 with options, UDP, checksums right or deliberately wrong, padding.

`tb/models/golden.py` is the reference. It parses the same bytes on its
own and says what must happen to the frame: dropped and why, or delivered
to which queue or to the accelerator, with which status bits, flow id and
payload.

`tb/models/nic_tb.py` drives one frame stream and compares everything that
comes out:

- every accelerator packet: payload bytes, flow id, discard flag
- every completion entry: length, status, flow id, queue, cookie, phase,
  reserved bits zero
- the buffer behind each completion: the frame's bytes, and the bytes
  after them untouched
- all event counters at the end of the test, against the model's count of
  each reason

`tb/models/axi_mem.py` is the host memory. It checks the AXI rules as it
goes: burst length, no 4 KB crossing, WLAST position, W in AW order, the
outstanding limit, and that AW and W hold still while they wait. Writes
honour the strobes. Latency and jitter are settable, and every ready and
valid it drives can be made random.

`tb/models/host.py` is the driver. It posts buffers, finds completions by
the phase bit alone and gives buffers back, with settable laziness.

## Tests

| file | what it covers |
|---|---|
| `test_models` | the frame builder and the reference model against hand-worked values and a second checksum routine; no simulator |
| `test_unit_fifo`, `test_unit_sram_1r1w` | library cells: order, flags, port contract |
| `test_parser` | every header variant against the model: tag, every header length, non-IP, non-UDP, fragments, runts, back-to-back frames |
| `test_unit_csum` | IP and UDP checksums against a Python reference: random data, every single-bit error, odd lengths, padding, the 0xFFFF and zero cases |
| `test_unit_realigner` | every start lane with every length from 1 to 64 bytes, then random packets back to back |
| `test_unit_flow_steer` | table access, exact match, source match, lowest index wins, decision timing |
| `test_unit_pkt_buffer` | commit and rollback, full buffer drops whole frames, random verdicts and read stalls |
| `test_unit_irq_coalesce` | a cycle-exact model plus one directed test per rule |
| `test_system` | random traffic paced and at wire rate, accelerator backpressure, flow table updates under traffic, receive disable |
| `test_dma` | 4 KB splits with the crossings predicted, the outstanding limit, completion after data with packets overlapped, completion entries sharing bursts across a page boundary and the ring wrap, a lone completion not starved by another queue, slow and fast slaves, descriptor read-ahead bounded |
| `test_rings` | two-entry rings wrapping hundreds of times, unequal ring sizes, a slow host, descriptors running out, a descriptor ring across a 4 KB boundary, full completion ring, drop mode, truncation, interrupts, reprogramming a queue |
| `test_errors` | FCS errors, bad checksums, single-bit errors, giants, runts, lying length fields, all of it at wire rate |
| `test_stress` | coverage closure, then four soak seeds |

## Coverage

The stress test runs one testbench through phases built to reach every
bin, and fails if a bin is empty at the end. Bins:

- payload start lane 0 to 7
- tag present or not; IPv4 header length 5 to 15
- every status bit set at least once; IP and UDP checksum seen bad
- every drop reason
- every queue; descriptor and completion ring wrap on every queue
- a stall on an empty descriptor ring; truncation
- UDP checksum zero on each path
- accelerator backpressure, a packet flagged bad, a packet cut, an empty
  payload, every number of valid bytes in the last beat
- every flow table entry hit

Six bins are listed as unreachable, and the test fails if one of them is
ever hit:

- payload start lane 0, 1, 3, 4, 5, 7. The payload starts at 14 (or 18
  with a tag) + 4 x IHL + 8. That is 2 or 6 mod 8 for every legal header.

## Assertions

In the RTL, under `ifndef SYNTHESIS`, checked in every simulation.

| module | assertions |
|---|---|
| `accel_port` | `a_hold_free` `a_hold_no_overwrite` `a_m_stable` `a_no_overflow` |
| `cpl_wr` | `a_req_held` `a_space` |
| `desc_fetch` | `a_ar_stable` `a_no_4k` `a_rlast` |
| `dma_top` | `a_cpl_after_data` `a_fetch_has_desc` |
| `dma_wr` | `a_aw_stable` `a_len` `a_no_4k` `a_outstanding` `a_w_after_launch` `a_w_stable` `a_wlast` |
| `fifo` | `a_count_bound` `a_no_rd_when_empty` `a_no_wr_when_full` |
| `flow_steer` | `a_steer_stable` |
| `irq_coalesce` | `a_clear` `a_rise_reason` |
| `nic_top` | `a_csum_aligned` `a_rx_always_ready` `a_steer_by_last` |
| `pkt_buffer` | `a_clean_start` `a_level_bound` `a_out_fifo_room` `a_read_committed` |
| `realigner` | `a_cnt_range` `a_conserve` `a_no_input_in_flush` `a_partial_only_last` |
| `rx_csum` | `a_early_in_header` |
| `rx_parser` | `a_always_ready` `a_keep_contig` `a_keep_full` `a_stb_once` |

The ones that carry the design's promises:

- `a_rx_always_ready`: `s_axis_rx_tready` is never low.
- `a_cpl_after_data`: no completion entry is issued while a data burst of
  its packet has no write response.
- `a_no_4k`, `a_len`, `a_wlast`, `a_outstanding`: the AXI burst rules.
- `a_read_committed`: the packet buffer never reads past the commit
  pointer, so a dropped frame can not leak.
- `a_ports_apart`: the packet buffer's two ports never use the same
  address in the same cycle.
- `a_conserve`: the realigner puts out exactly the bytes it took in.

## Mutations

Each mutation is one small edit to the RTL that breaks one rule. The
runner applies it, runs the one test named for it, and expects that test
to fail. A mutation that survives is a hole in the tests.
`make mutate` runs them all.

<!-- report:mutations -->
| mutation | area | what it breaks | test that has to fail | result |
|---|---|---|---|---|
| `parser-vlan-ethertype` | parser | Behind a tag the real ethertype is two beats in. Without this line a tagged IPv4 frame is not seen as IPv4. | `test_vlan_and_every_ihl` | killed |
| `parser-ihl-ignored` | parser | The UDP header starts after the IP options. Assuming a 20-byte header reads the ports out of the options. | `test_vlan_and_every_ihl` | killed |
| `parser-oversize-off-by-one` | parser | A frame of exactly MAX_LEN bytes is legal. | `test_giants` | killed |
| `csum-no-udp-length` | checksum | The pseudo-header includes the UDP length. | `test_random_good_and_bad` | killed |
| `csum-compare-misses-a-bit` | checksum | Every bit of the sum takes part in the final compare. Leaving one out lets single-bit errors through. | `test_single_bit_errors` | killed |
| `realign-no-flush` | realigner | The bytes left in the residue register after the last input beat need a beat of their own. | `test_every_offset_and_length` | killed |
| `steer-highest-index-wins` | flow table | When two entries match, the lower index wins. | `test_lowest_index_wins` | killed |
| `steer-source-not-compared` | flow table | An entry with match_src set only matches its source address. | `test_source_match` | killed |
| `pktbuf-no-rollback` | packet buffer | A frame that is not kept has to leave the write pointer where the last kept frame ended. | `test_commit_and_rollback` | killed |
| `pktbuf-keeps-overflowed-frame` | packet buffer | A frame that lost a beat to a full buffer must be dropped whole, not delivered short. | `test_full_drops_whole_frames` | killed |
| `accel-no-cut` | accelerator port | When the FIFO fills in the middle of a packet the packet has to end with the discard flag; dropping beats silently delivers a short packet as good. | `test_accel_backpressure` | killed |
| `dma-no-4k-split` | write engine | An AXI burst may not cross a 4 KB boundary. | `test_4k_split` | killed |
| `dma-limit-ignored` | write engine | No more than AXI_LIMIT bursts may be in flight. | `test_outstanding_limit` | killed |
| `cpl-burst-crosses-4k` | write engine | A completion entry at the start of a page cannot join the burst that ends the page before. | `test_completions_share_bursts` | killed |
| `cpl-joins-wrong-slot` | write engine | An entry joins the staged burst only if its slot is the next one in memory. At the ring's wrap it is not. | `test_completions_share_bursts` | killed |
| `cpl-starved-by-data` | write engine | Data may pass a waiting completion burst only eight times. | `test_lone_completion_not_starved` | killed |
| `cpl-retire-one-per-burst` | completion ring | A write response retires every entry its burst carried. | `test_completions_share_bursts` | killed |
| `dma-wlast-early` | write engine | WLAST belongs on the last beat of the burst. | `test_beats_per_packet` | killed |
| `dma-completion-before-data` | completion ring | The completion may only be issued once every data burst has its write response. | `test_completion_after_data` | killed |
| `dma-no-truncation` | sequencer | A frame longer than its buffer is cut at buf_len. | `test_truncation` | killed |
| `dma-drop-en-ignored` | sequencer | With drop_en a queue without descriptors drops instead of holding up the other queue. | `test_drop_en` | killed |
| `cpl-phase-stuck` | completion ring | The phase bit flips on every pass over the ring; software finds new entries by it. | `test_tiny_rings` | killed |
| `desc-empty-ring-read` | descriptor ring | head == tail means empty. Reading on anyway hands out stale descriptors. | `test_descriptors_run_out` | killed |
| `desc-read-crosses-4k` | descriptor ring | A descriptor read burst stops at a 4 KB boundary like any other burst. | `test_desc_ring_crosses_page` | killed |
| `desc-fifo-overrun` | descriptor ring | Descriptors are only read ahead when the FIFO has room for them. | `test_random_paced` | killed |
| `irq-count-off-by-one` | interrupts | The interrupt fires when the pending count reaches the threshold, not one later. | `test_count_threshold` | killed |
| `irq-not-cleared` | interrupts | Writing the consumed index drops the line and restarts the timer. | `test_clear_and_rearm` | killed |
| `top-fcs-frame-kept` | top | A frame with an FCS error is not delivered unless rx_all is set. | `test_fcs_drop` | killed |
| `top-zero-csum-flagged-bad` | top | A UDP checksum of zero means none was computed; the fast path must not flag such a packet. | `test_checksums_fast_path` | killed |

Run at v4.
<!-- /report:mutations -->

## What is not verified

- No formal proofs.
- AXI error responses are counted but nothing recovers from them.
- Reset in the middle of traffic is not tested. A queue is disabled and
  given new rings only while it is idle.
- The memory model is mine. It has not been compared with a real
  interconnect or PCIe core.
