"""RTL mutations, each paired with the test that has to fail when it is applied.

Each entry gives the file, the text to replace (must occur exactly once), the
replacement, and the test case expected to fail. scripts/mutate.py applies them
one at a time and reports any that survive.
"""

PARSER = "rtl/rx/rx_parser.sv"
CSUM = "rtl/rx/rx_csum.sv"
PKG = "rtl/pkg/nic_pkg.sv"
STEER = "rtl/rx/flow_steer.sv"
REALIGN = "rtl/rx/realigner.sv"
ACCEL = "rtl/rx/accel_port.sv"
PKTBUF = "rtl/rx/pkt_buffer.sv"
DESC = "rtl/dma/desc_fetch.sv"
DMAWR = "rtl/dma/dma_wr.sv"
CPL = "rtl/dma/cpl_wr.sv"
DMATOP = "rtl/dma/dma_top.sv"
IRQ = "rtl/csr/irq_coalesce.sv"
TOP = "rtl/top/nic_top.sv"

MUTATIONS = [
    dict(
        name="parser-vlan-ethertype",
        area="parser",
        file=PARSER,
        why="Behind a tag the real ethertype is two beats in. Without this "
            "line a tagged IPv4 frame is not seen as IPv4.",
        find="      st_d.et_ip = ({b[0], b[1]} == ETYPE_IPV4) && s_tkeep_i[1];\n",
        replace="",
        test="tests/test_parser.py",
        case="test_vlan_and_every_ihl",
    ),
    dict(
        name="parser-ihl-ignored",
        area="parser",
        file=PARSER,
        why="The UDP header starts after the IP options. Assuming a 20-byte "
            "header reads the ports out of the options.",
        find="    l4_base = l3_c + {1'b0, base.ihl, 2'b00};",
        replace="    l4_base = l3_c + 7'd20;",
        test="tests/test_parser.py",
        case="test_vlan_and_every_ihl",
    ),
    dict(
        name="parser-oversize-off-by-one",
        area="parser",
        file=PARSER,
        why="A frame of exactly MAX_LEN bytes is legal.",
        find="    eof_o.oversize   = nbytes_q > max_len_i;",
        replace="    eof_o.oversize   = nbytes_q >= max_len_i;",
        test="tests/test_errors.py",
        case="test_giants",
    ),
    dict(
        name="csum-no-udp-length",
        area="checksum",
        file=CSUM,
        why="The pseudo-header includes the UDP length.",
        find="                         16'(PROTO_UDP), hdr_i.udp_len);",
        replace="                         16'(PROTO_UDP), 16'd0);",
        test="tests/test_unit_csum.py",
        case="test_random_good_and_bad",
    ),
    dict(
        name="csum-compare-misses-a-bit",
        area="checksum",
        file=PKG,
        why="Every bit of the sum takes part in the final compare. Leaving "
            "one out lets single-bit errors through.",
        find="    return (p.s == ~p.c) || ((&p.s) && (&p.c));",
        replace="    return (p.s[14:0] == ~p.c[14:0]) || ((&p.s) && (&p.c));",
        test="tests/test_unit_csum.py",
        case="test_single_bit_errors",
    ),
    dict(
        name="realign-no-flush",
        area="realigner",
        file=REALIGN,
        why="The bytes left in the residue register after the last input "
            "beat need a beat of their own.",
        find="          flush_q     <= in_last_i && (tot != 5'd8);",
        replace="          flush_q     <= 1'b0;",
        test="tests/test_unit_realigner.py",
        case="test_every_offset_and_length",
    ),
    dict(
        name="steer-highest-index-wins",
        area="flow table",
        file=STEER,
        why="When two entries match, the lower index wins.",
        find="    for (int e = int'(FLOWS) - 1; e >= 0; e--) begin\n",
        replace="    for (int e = 0; e < int'(FLOWS); e++) begin\n",
        test="tests/test_unit_flow_steer.py",
        case="test_lowest_index_wins",
    ),
    dict(
        name="steer-source-not-compared",
        area="flow table",
        file=STEER,
        why="An entry with match_src set only matches its source address.",
        find="                 (!match_src_q[e] || (hdr_i.src_ip == src_ip_q[e]));",
        replace="                 1'b1;",
        test="tests/test_unit_flow_steer.py",
        case="test_source_match",
    ),
    dict(
        name="pktbuf-no-rollback",
        area="packet buffer",
        file=PKTBUF,
        why="A frame that is not kept has to leave the write pointer where "
            "the last kept frame ended.",
        find="            wr_ptr_q <= commit_ptr_q;",
        replace="            wr_ptr_q <= wr_ptr_n;",
        test="tests/test_unit_pkt_buffer.py",
        case="test_commit_and_rollback",
    ),
    dict(
        name="pktbuf-keeps-overflowed-frame",
        area="packet buffer",
        file=PKTBUF,
        why="A frame that lost a beat to a full buffer must be dropped "
            "whole, not delivered short.",
        find="  assign keep     = beat_valid_i && beat_i.last && commit_i && !ovf_n && meta_wr_ready;",
        replace="  assign keep     = beat_valid_i && beat_i.last && commit_i && meta_wr_ready;",
        test="tests/test_unit_pkt_buffer.py",
        case="test_full_drops_whole_frames",
    ),
    dict(
        name="accel-no-cut",
        area="accelerator port",
        file=ACCEL,
        why="When the FIFO fills in the middle of a packet the packet has "
            "to end with the discard flag; dropping beats silently delivers "
            "a short packet as good.",
        find="      else if (req_mid && !drop_q && !room2)      drop_q <= 1'b1;",
        replace="      else if (1'b0)                              drop_q <= 1'b1;",
        test="tests/test_system.py",
        case="test_accel_backpressure",
    ),
    dict(
        name="dma-no-4k-split",
        area="write engine",
        file=DMAWR,
        why="An AXI burst may not cross a 4 KB boundary.",
        find="    if (to_4k < 10'(blen_c))         blen_c = to_4k[BL_W-1:0];\n",
        replace="",
        test="tests/test_dma.py",
        case="test_4k_split",
    ),
    dict(
        name="dma-limit-ignored",
        area="write engine",
        file=DMAWR,
        why="No more than AXI_LIMIT bursts may be in flight.",
        find="(outstanding_q < {1'b0, limit})",
        replace="(outstanding_q < 5'd16)",
        test="tests/test_dma.py",
        case="test_outstanding_limit",
    ),
    dict(
        name="cpl-burst-crosses-4k",
        area="write engine",
        file=DMAWR,
        why="A completion entry at the start of a page cannot join the burst "
            "that ends the page before.",
        find=" && (cpl_addr_i[11:0] != 12'd0) &&",
        replace=" &&",
        test="tests/test_dma.py",
        case="test_completions_share_bursts",
    ),
    dict(
        name="cpl-joins-wrong-slot",
        area="write engine",
        file=DMAWR,
        why="An entry joins the staged burst only if its slot is the next "
            "one in memory. At the ring's wrap it is not.",
        find="  assign c_fit     = (cpl_addr_i == cb_next_q[cpl_q_i]) && (cpl_addr_i[11:0] != 12'd0) &&",
        replace="  assign c_fit     = (cpl_addr_i[11:0] != 12'd0) &&",
        test="tests/test_dma.py",
        case="test_completions_share_bursts",
    ),
    dict(
        name="cpl-starved-by-data",
        area="write engine",
        file=DMAWR,
        why="Data may pass a waiting completion burst only eight times.",
        find="                            (cb_wait_q[gq] == 4'(CPL_PATIENCE)));",
        replace="                            1'b0);",
        test="tests/test_dma.py",
        case="test_lone_completion_not_starved",
    ),
    dict(
        name="cpl-retire-one-per-burst",
        area="completion ring",
        file=CPL,
        why="A write response retires every entry its burst carried.",
        find="? 5'(cpl_b_cnt_i) : 5'd0)",
        replace="? 5'd1 : 5'd0)",
        test="tests/test_dma.py",
        case="test_completions_share_bursts",
    ),
    dict(
        name="dma-wlast-early",
        area="write engine",
        file=DMAWR,
        why="WLAST belongs on the last beat of the burst.",
        find="  assign w_wr.last   = (bcnt_q == BL_W'(1));",
        replace="  assign w_wr.last   = (bcnt_q == BL_W'(2));",
        test="tests/test_dma.py",
        case="test_beats_per_packet",
    ),
    dict(
        name="dma-completion-before-data",
        area="completion ring",
        file=CPL,
        why="The completion may only be issued once every data burst has "
            "its write response.",
        find="  assign cpl_valid_o = ent_valid_q && data_landed;",
        replace="  assign cpl_valid_o = ent_valid_q;",
        test="tests/test_dma.py",
        case="test_completion_after_data",
    ),
    dict(
        name="dma-no-truncation",
        area="sequencer",
        file=DMATOP,
        why="A frame longer than its buffer is cut at buf_len.",
        find="  assign wr_bytes = too_long ? dq.buf_len[LEN_W-1:0] : meta_i.len;",
        replace="  assign wr_bytes = meta_i.len;",
        test="tests/test_rings.py",
        case="test_truncation",
    ),
    dict(
        name="dma-drop-en-ignored",
        area="sequencer",
        file=DMATOP,
        why="With drop_en a queue without descriptors drops instead of "
            "holding up the other queue.",
        find="  assign may_drop = !q_live || (drop_en_i[qi] && (desc_none[qi] || !cpl_space[qi]));",
        replace="  assign may_drop = !q_live;",
        test="tests/test_rings.py",
        case="test_drop_en",
    ),
    dict(
        name="cpl-phase-stuck",
        area="completion ring",
        file=CPL,
        why="The phase bit flips on every pass over the ring; software "
            "finds new entries by it.",
        find="  assign phase    = !wr_q[q][size_i[q]];",
        replace="  assign phase    = 1'b1;",
        test="tests/test_rings.py",
        case="test_tiny_rings",
    ),
    dict(
        name="desc-empty-ring-read",
        area="descriptor ring",
        file=DESC,
        why="head == tail means empty. Reading on anyway hands out stale "
            "descriptors.",
        find="      if ({1'b0, in_ring} < k)          k = {1'b0, in_ring};",
        replace="      if (1'b0)                         k = {1'b0, in_ring};",
        test="tests/test_rings.py",
        case="test_descriptors_run_out",
    ),
    dict(
        name="desc-read-crosses-4k",
        area="descriptor ring",
        file=DESC,
        why="A descriptor read burst stops at a 4 KB boundary like any "
            "other burst.",
        find="      if ((PTR_W + 1)'(to_4k) < k)      k = (PTR_W + 1)'(to_4k);",
        replace="      if (1'b0)                         k = (PTR_W + 1)'(to_4k);",
        test="tests/test_rings.py",
        case="test_desc_ring_crosses_page",
    ),
    dict(
        name="desc-fifo-overrun",
        area="descriptor ring",
        file=DESC,
        why="Descriptors are only read ahead when the FIFO has room for "
            "them.",
        find="      if ((PTR_W + 1)'(room) < k)       k = (PTR_W + 1)'(room);",
        replace="      if (1'b0)                         k = (PTR_W + 1)'(room);",
        test="tests/test_system.py",
        case="test_random_paced",
    ),
    dict(
        name="irq-count-off-by-one",
        area="interrupts",
        file=IRQ,
        why="The interrupt fires when the pending count reaches the "
            "threshold, not one later.",
        find="  assign cnt_hit   = (pending != '0) && (pending >= cnt_thresh_i);",
        replace="  assign cnt_hit   = (pending != '0) && (pending > cnt_thresh_i);",
        test="tests/test_unit_irq_coalesce.py",
        case="test_count_threshold",
    ),
    dict(
        name="irq-not-cleared",
        area="interrupts",
        file=IRQ,
        why="Writing the consumed index drops the line and restarts the timer.",
        find="    end else if (!en_i || tail_wr_i) begin",
        replace="    end else if (!en_i) begin",
        test="tests/test_unit_irq_coalesce.py",
        case="test_clear_and_rearm",
    ),
    dict(
        name="top-fcs-frame-kept",
        area="top",
        file=TOP,
        why="A frame with an FCS error is not delivered unless rx_all is set.",
        find="    .commit_i        (slow && !s_eof.oversize && (!s_beat.err || rx_all)),",
        replace="    .commit_i        (slow && !s_eof.oversize),",
        test="tests/test_errors.py",
        case="test_fcs_drop",
    ),
    dict(
        name="top-zero-csum-flagged-bad",
        area="top",
        file=TOP,
        why="A UDP checksum of zero means none was computed; the fast path "
            "must not flag such a packet.",
        find="                     (!s_steer.udp_csum_zero && !udp_csum_ok);",
        replace="                     !udp_csum_ok;",
        test="tests/test_errors.py",
        case="test_checksums_fast_path",
    ),
]
