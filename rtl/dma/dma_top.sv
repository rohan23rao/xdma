// Slow path: packets from the packet buffer into host memory.
//
// One packet at a time, start to finish:
//
//   1. look at the head packet's queue: it needs a descriptor and a free
//      completion slot
//   2. fetch the descriptor                       (desc_fetch, AXI read)
//   3. write min(pkt_len, buf_len) bytes          (dma_wr, AXI write, ID 0)
//   4. wait for every write response of step 3
//   5. write the completion entry                 (cpl_wr via dma_wr, ID 1)
//   6. wait for its write response, move the completion head
//
// Step 4 is the ordering rule. Software reads the buffer as soon as it sees
// the completion, so the data has to be in memory first. On AXI the only
// proof that a write has landed is its B response: W beats accepted by an
// interconnect may still be queued in it, and writes with different IDs or
// to different slaves can be reordered on the way. So the completion is not
// even issued until the last data B is back.
//
// A queue with no descriptor (or no completion slot, or disabled) either
// stalls the path until software posts one, or, with drop_en_i set for that
// queue, drops the packet and counts it.
//
// Latency: three memory round trips per packet (descriptor, data,
// completion), back to back.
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

  typedef enum logic [2:0] {S_IDLE, S_FETCH, S_START, S_DATA, S_CPL, S_DROP, S_DROPWAIT} state_e;

  state_e      state_q;
  pkt_meta_t   meta_q;
  desc_t       desc_q;
  logic        trunc_q;
  logic        stalled_q;

  logic [NUM_Q-1:0] desc_avail;
  logic [NUM_Q-1:0] cpl_space;

  localparam int unsigned QI_W = (NUM_Q > 1) ? $clog2(NUM_Q) : 1;

  logic [QID_W-1:0] q_in;
  logic [QI_W-1:0]  qi;
  logic             q_legal;
  logic             can_go;
  logic             may_drop;

  assign q_in     = meta_i.qid;
  assign qi       = QI_W'(q_in);
  assign q_legal  = 32'(q_in) < NUM_Q;
  assign can_go   = q_legal && q_en_i[qi] && desc_avail[qi] && cpl_space[qi];
  assign may_drop = !q_legal || !q_en_i[qi] || drop_en_i[qi];

  logic        fetch_ready;
  logic        desc_valid;
  desc_t       desc;
  logic        start_ready;
  logic        data_done;
  logic        cpl_valid;
  logic        cpl_ready;
  logic [ADDR_W-1:0] cpl_addr;
  logic [127:0]      cpl_data;
  logic        cpl_b_stb;
  logic        cpl_done;

  logic [LEN_W-1:0] wr_bytes;
  logic             too_long;

  assign too_long = 32'(meta_q.len) > desc_q.buf_len;
  assign wr_bytes = too_long ? desc_q.buf_len[LEN_W-1:0] : meta_q.len;

  assign meta_ready_o = (state_q == S_IDLE) && meta_valid_i && (can_go || may_drop);

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_q   <= S_IDLE;
      meta_q    <= '0;
      desc_q    <= '0;
      trunc_q   <= 1'b0;
      stalled_q <= 1'b0;
    end else begin
      unique case (state_q)
        S_IDLE: begin
          if (meta_valid_i) begin
            meta_q <= meta_i;
            if (can_go) begin
              state_q   <= S_FETCH;
              stalled_q <= 1'b0;
            end else if (may_drop) begin
              state_q   <= S_DROP;
              stalled_q <= 1'b0;
            end else begin
              stalled_q <= 1'b1;
            end
          end
        end
        S_FETCH: begin
          if (desc_valid) begin
            desc_q  <= desc;
            state_q <= S_START;
          end
        end
        S_START: begin
          trunc_q <= too_long;
          if (start_ready) state_q <= S_DATA;
        end
        S_DATA: begin
          if (data_done) state_q <= S_CPL;
        end
        S_CPL: begin
          if (cpl_done) state_q <= S_IDLE;
        end
        S_DROP: begin
          if (start_ready) state_q <= S_DROPWAIT;
        end
        S_DROPWAIT: begin
          if (data_done) state_q <= S_IDLE;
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
    .avail_o       (desc_avail),
    .req_valid_i   (state_q == S_FETCH),
    .req_ready_o   (fetch_ready),
    .req_q_i       (meta_q.qid),
    .desc_valid_o  (desc_valid),
    .desc_ready_i  (state_q == S_FETCH),
    .desc_o        (desc),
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

  dma_wr u_dma_wr (
    .clk               (clk),
    .rst_n             (rst_n),
    .max_outstanding_i (max_outstanding_i),
    .start_valid_i     ((state_q == S_START) || (state_q == S_DROP)),
    .start_ready_o     (start_ready),
    .start_addr_i      (desc_q.buf_addr),
    .start_bytes_i     ((state_q == S_DROP) ? '0 : wr_bytes),
    .data_done_o       (data_done),
    .pb_valid_i        (pb_valid_i),
    .pb_ready_o        (pb_ready_o),
    .pb_data_i         (pb_data_i),
    .pb_last_i         (pb_last_i),
    .cpl_valid_i       (cpl_valid),
    .cpl_ready_o       (cpl_ready),
    .cpl_addr_i        (cpl_addr),
    .cpl_data_i        (cpl_data),
    .cpl_b_stb_o       (cpl_b_stb),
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

  logic [STATUS_W-1:0] cpl_status;

  always_comb begin
    cpl_status           = meta_q.status;
    cpl_status[ST_TRUNC] = trunc_q;
  end

  cpl_wr #(
    .NUM_Q (NUM_Q)
  ) u_cpl_wr (
    .clk           (clk),
    .rst_n         (rst_n),
    .q_en_i        (q_en_i),
    .base_i        (cpl_base_i),
    .size_i        (cpl_size_i),
    .tail_i        (cpl_tail_i),
    .head_o        (cpl_head_o),
    .space_o       (cpl_space),
    .req_valid_i   (state_q == S_CPL),
    .req_done_o    (cpl_done),
    .req_q_i       (meta_q.qid),
    .req_len_i     (meta_q.len),
    .req_status_i  (cpl_status),
    .req_flow_id_i (meta_q.flow_id),
    .req_ts_i      (meta_q.ts),
    .req_cookie_i  (desc_q.flags[15:0]),
    .cpl_valid_o   (cpl_valid),
    .cpl_ready_i   (cpl_ready),
    .cpl_addr_o    (cpl_addr),
    .cpl_data_o    (cpl_data),
    .cpl_b_stb_i   (cpl_b_stb)
  );

  // ---- events ----
  logic [TS_W-1:0] age;
  assign age = cyc_i - meta_q.ts;

  always_comb begin
    for (int unsigned i = 0; i < NUM_Q; i++) begin
      q_pkt_stb_o[i] = cpl_done && (32'(meta_q.qid) == i);
    end
  end

  assign q_pkt_len_o        = meta_q.len;
  assign drop_no_desc_stb_o = (state_q == S_DROP) && start_ready;
  assign stall_stb_o        = (state_q == S_IDLE) && meta_valid_i && !can_go && !may_drop && !stalled_q;
  assign trunc_stb_o        = cpl_done && trunc_q;
  assign lat_stb_o          = cpl_done;
  assign lat_o              = (age[TS_W-1:16] != '0) ? 16'hFFFF : age[15:0];

`ifndef SYNTHESIS
  // The ordering rule: no completion is offered to the write engine while
  // a data burst of the same packet has no response.
  a_cpl_after_data : assert property (@(posedge clk) disable iff (!rst_n)
    cpl_valid |-> (u_dma_wr.data_pend_q == '0))
    else $error("dma_top: completion issued before the data's last B");

  a_fetch_has_desc : assert property (@(posedge clk) disable iff (!rst_n)
    ((state_q == S_FETCH) && !desc_valid) |-> (fetch_ready || (u_desc_fetch.state_q != 3'd0)))
    else $error("dma_top: fetch requested from an empty ring");
`endif

endmodule : dma_top
