// Slow path: packets from the packet buffer into host memory.
//
// Three things run side by side, each with its own AXI traffic:
//
//   desc_fetch  reads descriptors ahead into a small FIFO per queue
//   dma_wr      cuts packets into data bursts and queues them
//   cpl_wr      writes a packet's completion entry once its data is in
//               memory, and moves the completion head when the entry is
//
// A packet starts when its queue has a descriptor in the FIFO, a free
// completion slot and room for one more packet record. It is finished here
// as soon as its last beat has left the packet buffer; the next packet
// starts on the next cycle. Its data responses and its completion are
// followed by cpl_wr, several packets behind.
//
// The ordering rule has not changed: a completion entry is issued only
// after the write response of the packet's last data burst. Software reads
// the buffer as soon as it sees the entry, and on AXI the only proof that a
// write has landed is its B response. Completions are handed to the write
// engine in packet order; it may write neighbours of one queue in one burst.
//
// A queue with no descriptor in the FIFO stalls the path until one arrives.
// The stall counter counts packets that waited for software: nothing in the
// descriptor ring to read, or a full completion ring.
// With drop_en_i set for the queue, the packet is dropped and counted when
// there is no descriptor anywhere (FIFO empty, ring empty, no read in
// flight) or no completion slot. A descriptor that is merely on its way is
// waited for.
//
// Latency: 2 cycles from the head of the packet buffer to the first beat
// collected; then see dma_wr and cpl_wr.
// Critical path: see dma_wr and desc_fetch.

module dma_top
  import nic_pkg::*;
#(
  parameter int unsigned NUM_Q = nic_pkg::DEF_NUM_Q
) (
  input  logic                          clk,
  input  logic                          rst_n,

  // ring configuration, from the CSR block
  input  logic [NUM_Q-1:0]              q_en_i,
  input  logic [NUM_Q-1:0]              drop_en_i,
  input  logic [NUM_Q-1:0][ADDR_W-1:0]  desc_base_i,
  input  logic [NUM_Q-1:0][3:0]         desc_size_i,
  input  logic [NUM_Q-1:0][PTR_W-1:0]   desc_tail_i,
  output logic [NUM_Q-1:0][PTR_W-1:0]   desc_head_o,
  input  logic [NUM_Q-1:0][ADDR_W-1:0]  cpl_base_i,
  input  logic [NUM_Q-1:0][3:0]         cpl_size_i,
  input  logic [NUM_Q-1:0][PTR_W-1:0]   cpl_tail_i,
  output logic [NUM_Q-1:0][PTR_W-1:0]   cpl_head_o,
  input  logic [3:0]                    max_outstanding_i,
  input  logic [TS_W-1:0]               cyc_i,

  // packet buffer
  input  logic                          meta_valid_i,
  output logic                          meta_ready_o,
  input  pkt_meta_t                     meta_i,
  input  logic                          pb_valid_i,
  output logic                          pb_ready_o,
  input  logic [DATA_W-1:0]             pb_data_i,
  input  logic                          pb_last_i,

  // AXI4 master
  output logic                          m_awvalid_o,
  input  logic                          m_awready_i,
  output logic [ADDR_W-1:0]             m_awaddr_o,
  output logic [7:0]                    m_awlen_o,
  output logic [AXI_ID_W-1:0]           m_awid_o,
  output logic                          m_wvalid_o,
  input  logic                          m_wready_i,
  output logic [DATA_W-1:0]             m_wdata_o,
  output logic [KEEP_W-1:0]             m_wstrb_o,
  output logic                          m_wlast_o,
  input  logic                          m_bvalid_i,
  output logic                          m_bready_o,
  input  logic [AXI_ID_W-1:0]           m_bid_i,
  input  logic [1:0]                    m_bresp_i,
  output logic                          m_arvalid_o,
  input  logic                          m_arready_i,
  output logic [ADDR_W-1:0]             m_araddr_o,
  output logic [7:0]                    m_arlen_o,
  input  logic                          m_rvalid_i,
  output logic                          m_rready_o,
  input  logic [DATA_W-1:0]             m_rdata_i,
  input  logic [1:0]                    m_rresp_i,
  input  logic                          m_rlast_i,

  // events for the counters
  output logic [NUM_Q-1:0]              q_pkt_stb_o,     // a completion became visible
  output logic [LEN_W-1:0]              q_pkt_len_o,
  output logic                          drop_no_desc_stb_o,
  output logic                          stall_stb_o,     // started waiting for a descriptor
  output logic                          trunc_stb_o,
  output logic                          lat_stb_o,
  output logic [15:0]                   lat_o,           // cycles, frame arrival to completion
  output logic                          wr_beat_stb_o,
  output logic                          rd_beat_stb_o,
  output logic                          wr_err_stb_o,
  output logic                          rd_err_stb_o
);

  typedef enum logic [0:0] {S_IDLE, S_RUN} state_e;

  localparam int unsigned QI_W = (NUM_Q > 1) ? $clog2(NUM_Q) : 1;

  state_e      state_q;
  rec_t        rec_q;       // the packet in the collector
  logic        drop_q;      // it is being thrown away
  logic        stalled_q;

  logic [NUM_Q-1:0] desc_valid;
  logic [NUM_Q-1:0] desc_none;
  dq_t  [NUM_Q-1:0] desc;
  logic [NUM_Q-1:0] desc_pop;
  logic [NUM_Q-1:0] cpl_space;
  logic             rec_room;

  logic [QID_W-1:0] q_in;
  logic [QI_W-1:0]  qi;
  logic             q_legal;
  logic             q_live;
  logic             can_go;
  logic             may_drop;
  logic             go;
  logic             drop;

  assign q_in     = meta_i.qid;
  assign qi       = QI_W'(q_in);
  assign q_legal  = 32'(q_in) < NUM_Q;
  assign q_live   = q_legal && q_en_i[qi];
  assign can_go   = q_live && desc_valid[qi] && cpl_space[qi] && rec_room;
  assign may_drop = !q_live || (drop_en_i[qi] && (desc_none[qi] || !cpl_space[qi]));

  logic        start_ready;
  logic        pkt_end;
  logic [SEQ_W-1:0] issued;
  logic [SEQ_W-1:0] acked;
  logic        cpl_valid;
  logic        cpl_ready;
  logic [ADDR_W-1:0] cpl_addr;
  logic [127:0]      cpl_data;
  logic        cpl_b_stb;
  logic [3:0]  cpl_b_cnt;
  logic [QI_W-1:0] cpl_q;
  logic [QI_W-1:0] cpl_b_q;
  logic        done;
  logic        rec_ready;

  dq_t              dq;
  logic [LEN_W-1:0] wr_bytes;
  logic             too_long;

  assign dq       = desc[qi];
  assign too_long = {1'b0, meta_i.len} > dq.buf_len;
  assign wr_bytes = too_long ? dq.buf_len[LEN_W-1:0] : meta_i.len;

  assign go   = (state_q == S_IDLE) && meta_valid_i && start_ready && can_go;
  assign drop = (state_q == S_IDLE) && meta_valid_i && start_ready && !can_go && may_drop;

  assign meta_ready_o = go || drop;

  // The packet at the head is waiting for software: its ring has no
  // descriptor to read, or its completion ring is full. Waiting for a
  // descriptor read that is in flight does not count.
  logic host_wait;
  assign host_wait = (state_q == S_IDLE) && meta_valid_i && start_ready && q_live &&
                     !may_drop && (desc_none[qi] || !cpl_space[qi]);

  always_comb begin
    for (int unsigned i = 0; i < NUM_Q; i++) begin
      desc_pop[i] = go && (32'(qi) == i);
    end
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_q   <= S_IDLE;
      rec_q     <= '0;
      drop_q    <= 1'b0;
      stalled_q <= 1'b0;
    end else begin
      unique case (state_q)
        S_IDLE: begin
          if (go || drop) begin
            state_q       <= S_RUN;
            drop_q        <= drop;
            stalled_q     <= 1'b0;
            rec_q.seq_end <= '0;
            rec_q.trunc   <= too_long;
            rec_q.cookie  <= dq.cookie;
            rec_q.len     <= meta_i.len;
            rec_q.qid     <= meta_i.qid;
            rec_q.flow_id <= meta_i.flow_id;
            rec_q.status  <= meta_i.status;
            rec_q.ts      <= meta_i.ts;
          end else if (host_wait) begin
            stalled_q <= 1'b1;
          end
        end
        S_RUN: begin
          if (pkt_end) state_q <= S_IDLE;
        end
        default: state_q <= S_IDLE;
      endcase
    end
  end

  desc_fetch #(
    .NUM_Q (NUM_Q)
  ) u_desc_fetch (
    .clk           (clk),
    .rst_n         (rst_n),
    .q_en_i        (q_en_i),
    .base_i        (desc_base_i),
    .size_i        (desc_size_i),
    .tail_i        (desc_tail_i),
    .head_o        (desc_head_o),
    .valid_o       (desc_valid),
    .none_o        (desc_none),
    .desc_o        (desc),
    .pop_i         (desc_pop),
    .arvalid_o     (m_arvalid_o),
    .arready_i     (m_arready_i),
    .araddr_o      (m_araddr_o),
    .arlen_o       (m_arlen_o),
    .rvalid_i      (m_rvalid_i),
    .rready_o      (m_rready_o),
    .rdata_i       (m_rdata_i),
    .rresp_i       (m_rresp_i),
    .rlast_i       (m_rlast_i),
    .rd_beat_stb_o (rd_beat_stb_o),
    .rd_err_stb_o  (rd_err_stb_o)
  );

  dma_wr #(
    .NUM_Q (NUM_Q)
  ) u_dma_wr (
    .clk               (clk),
    .rst_n             (rst_n),
    .max_outstanding_i (max_outstanding_i),
    .start_valid_i     (go || drop),
    .start_ready_o     (start_ready),
    .start_addr_i      (dq.buf_addr),
    .start_bytes_i     (drop ? '0 : wr_bytes),
    .pkt_end_stb_o     (pkt_end),
    .issued_o          (issued),
    .acked_o           (acked),
    .pb_valid_i        (pb_valid_i),
    .pb_ready_o        (pb_ready_o),
    .pb_data_i         (pb_data_i),
    .pb_last_i         (pb_last_i),
    .cpl_valid_i       (cpl_valid),
    .cpl_ready_o       (cpl_ready),
    .cpl_addr_i        (cpl_addr),
    .cpl_data_i        (cpl_data),
    .cpl_q_i           (cpl_q),
    .cpl_b_stb_o       (cpl_b_stb),
    .cpl_b_q_o         (cpl_b_q),
    .cpl_b_cnt_o       (cpl_b_cnt),
    .awvalid_o         (m_awvalid_o),
    .awready_i         (m_awready_i),
    .awaddr_o          (m_awaddr_o),
    .awlen_o           (m_awlen_o),
    .awid_o            (m_awid_o),
    .wvalid_o          (m_wvalid_o),
    .wready_i          (m_wready_i),
    .wdata_o           (m_wdata_o),
    .wstrb_o           (m_wstrb_o),
    .wlast_o           (m_wlast_o),
    .bvalid_i          (m_bvalid_i),
    .bready_o          (m_bready_o),
    .bid_i             (m_bid_i),
    .bresp_i           (m_bresp_i),
    .wr_beat_stb_o     (wr_beat_stb_o),
    .wr_err_stb_o      (wr_err_stb_o)
  );

  // the record goes out with the packet's last beat and carries the count
  // of data bursts queued so far, this cycle's included
  rec_t rec_push;

  always_comb begin
    rec_push         = rec_q;
    rec_push.seq_end = issued;
  end

  logic [NUM_Q-1:0]  done_stb;
  logic [TS_W-1:0]   done_ts;
  logic              done_trunc;

  cpl_wr #(
    .NUM_Q (NUM_Q)
  ) u_cpl_wr (
    .clk          (clk),
    .rst_n        (rst_n),
    .q_en_i       (q_en_i),
    .base_i       (cpl_base_i),
    .size_i       (cpl_size_i),
    .tail_i       (cpl_tail_i),
    .head_o       (cpl_head_o),
    .space_o      (cpl_space),
    .alloc_stb_i  (go),
    .alloc_q_i    (meta_i.qid),
    .rec_valid_i  ((state_q == S_RUN) && pkt_end && !drop_q),
    .rec_ready_o  (rec_ready),
    .rec_i        (rec_push),
    .rec_room_o   (rec_room),
    .acked_i      (acked),
    .cpl_valid_o  (cpl_valid),
    .cpl_ready_i  (cpl_ready),
    .cpl_addr_o   (cpl_addr),
    .cpl_data_o   (cpl_data),
    .cpl_q_o      (cpl_q),
    .cpl_b_stb_i  (cpl_b_stb),
    .cpl_b_q_i    (cpl_b_q),
    .cpl_b_cnt_i  (cpl_b_cnt),
    .done_stb_o   (done_stb),
    .done_o       (done),
    .done_len_o   (q_pkt_len_o),
    .done_ts_o    (done_ts),
    .done_trunc_o (done_trunc)
  );

  // ---- events ----
  logic [TS_W-1:0] age;
  assign age = cyc_i - done_ts;

  assign q_pkt_stb_o        = done_stb;
  assign drop_no_desc_stb_o = drop;
  assign stall_stb_o        = host_wait && !stalled_q;
  assign trunc_stb_o        = done && done_trunc;

  // registered: the latency only feeds a histogram, and without the register
  // the cycle counter input would run straight through to an output
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      lat_stb_o <= 1'b0;
      lat_o     <= '0;
    end else begin
      lat_stb_o <= done;
      lat_o     <= (age[TS_W-1:16] != '0) ? 16'hFFFF : age[15:0];
    end
  end

`ifndef SYNTHESIS
  // one packet in the collector at a time, and a record slot was reserved
  // for it when it started
  a_rec_room : assert property (@(posedge clk) disable iff (!rst_n)
    ((state_q == S_RUN) && pkt_end && !drop_q) |-> rec_ready)
    else $error("dma_top: no room for the packet record");

  a_end_in_run : assert property (@(posedge clk) disable iff (!rst_n)
    pkt_end |-> (state_q == S_RUN))
    else $error("dma_top: packet end with no packet started");

  a_start_has_desc : assert property (@(posedge clk) disable iff (!rst_n)
    go |-> (desc_valid[qi] && cpl_space[qi]))
    else $error("dma_top: packet started without a descriptor or a completion slot");

  // The ordering rule, counted independently of cpl_wr: data bursts queued
  // up to the end of each packet, in packet order, against data responses
  // seen on the bus when that packet's completion entry is handed over.
  int unsigned sva_issued;
  int unsigned sva_acked;
  int unsigned sva_need [$];
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      sva_issued <= 0;
      sva_acked  <= 0;
      sva_need.delete();
    end else begin
      if (u_dma_wr.aw_wr_valid && u_dma_wr.aw_wr_ready) sva_issued <= sva_issued + 1;
      if (m_bvalid_i && m_bready_o && (m_bid_i == AXI_ID_DATA)) sva_acked <= sva_acked + 1;
      if ((state_q == S_RUN) && pkt_end && !drop_q)
        sva_need.push_back(sva_issued + ((u_dma_wr.aw_wr_valid && u_dma_wr.aw_wr_ready) ? 1 : 0));
      if (cpl_valid && cpl_ready) begin
        a_cpl_after_data : assert (sva_need.size() > 0 && sva_acked >= sva_need[0])
          else $error("dma_top: completion issued before the data's last B");
        void'(sva_need.pop_front());
      end
    end
  end
`endif

endmodule : dma_top
