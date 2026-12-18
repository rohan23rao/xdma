// nic_dma top level: Ethernet/UDP receive path.
//
//   s_axis_rx -> rx_parser -> flow_steer -+-> accel_port -> m_axis_accel
//                    |  rx_csum           |
//                    +--------------------+-> pkt_buffer -> dma_top -> AXI4
//
// Steered UDP flows leave on m_axis_accel as a realigned payload stream.
// Everything else is stored whole in the packet buffer and written to host
// memory through descriptor and completion rings.
//
// The frame's status and the discard verdict are put together here, from
// what the parser, the checksum and the steering stage know when the last
// beat goes by.
//
// Reset: arst_n is asynchronous and synchronized here.
// Critical path: see the blocks; this level only adds the status logic
// between flow_steer's registers and the packet buffer's metadata FIFO.

module nic_top
  import nic_pkg::*;
#(
  parameter int unsigned NUM_Q         = nic_pkg::DEF_NUM_Q,
  parameter int unsigned FLOWS         = nic_pkg::DEF_FLOWS,
  parameter int unsigned PKT_BUF_WORDS = nic_pkg::DEF_PKT_BUF_WORDS
) (
  input  logic                    clk,
  input  logic                    arst_n,

  // receive stream from the MAC, FCS stripped
  input  logic                    s_axis_rx_tvalid,
  output logic                    s_axis_rx_tready,
  input  logic [DATA_W-1:0]       s_axis_rx_tdata,
  input  logic [KEEP_W-1:0]       s_axis_rx_tkeep,
  input  logic                    s_axis_rx_tlast,
  input  logic                    s_axis_rx_tuser,

  // payload stream to the accelerator
  output logic                    m_axis_accel_tvalid,
  input  logic                    m_axis_accel_tready,
  output logic [DATA_W-1:0]       m_axis_accel_tdata,
  output logic [KEEP_W-1:0]       m_axis_accel_tkeep,
  output logic                    m_axis_accel_tlast,
  output logic                    m_axis_accel_tuser,
  output logic [FLOW_ID_W-1:0]    m_axis_accel_tflow,

  // AXI4 master to host memory
  output logic                    m_axi_awvalid,
  input  logic                    m_axi_awready,
  output logic [ADDR_W-1:0]       m_axi_awaddr,
  output logic [7:0]              m_axi_awlen,
  output logic [2:0]              m_axi_awsize,
  output logic [1:0]              m_axi_awburst,
  output logic [AXI_ID_W-1:0]     m_axi_awid,
  output logic                    m_axi_wvalid,
  input  logic                    m_axi_wready,
  output logic [DATA_W-1:0]       m_axi_wdata,
  output logic [KEEP_W-1:0]       m_axi_wstrb,
  output logic                    m_axi_wlast,
  input  logic                    m_axi_bvalid,
  output logic                    m_axi_bready,
  input  logic [AXI_ID_W-1:0]     m_axi_bid,
  input  logic [1:0]              m_axi_bresp,
  output logic                    m_axi_arvalid,
  input  logic                    m_axi_arready,
  output logic [ADDR_W-1:0]       m_axi_araddr,
  output logic [7:0]              m_axi_arlen,
  output logic [2:0]              m_axi_arsize,
  output logic [1:0]              m_axi_arburst,
  output logic [AXI_ID_W-1:0]     m_axi_arid,
  input  logic                    m_axi_rvalid,
  output logic                    m_axi_rready,
  input  logic [DATA_W-1:0]       m_axi_rdata,
  input  logic [1:0]              m_axi_rresp,
  input  logic                    m_axi_rlast,

  // AXI4-Lite slave for the registers
  input  logic                    s_axil_awvalid,
  output logic                    s_axil_awready,
  input  logic [CSR_ADDR_W-1:0]   s_axil_awaddr,
  input  logic                    s_axil_wvalid,
  output logic                    s_axil_wready,
  input  logic [31:0]             s_axil_wdata,
  output logic                    s_axil_bvalid,
  input  logic                    s_axil_bready,
  output logic [1:0]              s_axil_bresp,
  input  logic                    s_axil_arvalid,
  output logic                    s_axil_arready,
  input  logic [CSR_ADDR_W-1:0]   s_axil_araddr,
  output logic                    s_axil_rvalid,
  input  logic                    s_axil_rready,
  output logic [31:0]             s_axil_rdata,
  output logic [1:0]              s_axil_rresp,

  output logic [NUM_Q-1:0]        irq
);

  localparam int unsigned IDX_W = (FLOWS > 1) ? $clog2(FLOWS) : 1;
  localparam int unsigned PB_AW = $clog2(PKT_BUF_WORDS);

  logic rst_n;

  reset_sync u_reset_sync (
    .clk    (clk),
    .arst_n (arst_n),
    .rst_n  (rst_n)
  );

  // free-running cycle counter: packet timestamps and the histograms
  logic [TS_W-1:0] cyc_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) cyc_q <= '0;
    else        cyc_q <= cyc_q + TS_W'(1);
  end

  // ---- configuration ----
  logic                          rx_en;
  logic                          rx_all;
  logic [QID_W-1:0]              default_q;
  logic [LEN_W-1:0]              max_len;
  logic [3:0]                    max_outstanding;
  logic [NUM_Q-1:0]              q_en;
  logic [NUM_Q-1:0]              drop_en;
  logic [NUM_Q-1:0][ADDR_W-1:0]  desc_base;
  logic [NUM_Q-1:0][3:0]         desc_size;
  logic [NUM_Q-1:0][PTR_W-1:0]   desc_tail;
  logic [NUM_Q-1:0][PTR_W-1:0]   desc_head;
  logic [NUM_Q-1:0][ADDR_W-1:0]  cpl_base;
  logic [NUM_Q-1:0][3:0]         cpl_size;
  logic [NUM_Q-1:0][PTR_W-1:0]   cpl_tail;
  logic [NUM_Q-1:0][PTR_W-1:0]   cpl_head;
  logic                          tbl_we;
  logic [IDX_W-1:0]              tbl_idx;
  logic [1:0]                    tbl_word;
  logic [31:0]                   tbl_wdata;
  logic [31:0]                   tbl_rdata;

  // ---- parser stage ----
  logic             p_valid;
  beat_t            p_beat;
  logic [7:0]       p_idx;
  logic             p_hdr_valid;
  logic             p_hdr_stb;
  hdr_t             p_hdr;
  logic             p_l4_valid;
  logic             p_ulen_valid;
  eof_t             p_eof;
  logic [TS_W-1:0]  p_ts;
  logic             frame_stb;

  rx_parser u_rx_parser (
    .clk          (clk),
    .rst_n        (rst_n),
    .en_i         (rx_en),
    .max_len_i    (max_len),
    .cyc_i        (cyc_q),
    .s_tvalid_i   (s_axis_rx_tvalid),
    .s_tready_o   (s_axis_rx_tready),
    .s_tdata_i    (s_axis_rx_tdata),
    .s_tkeep_i    (s_axis_rx_tkeep),
    .s_tlast_i    (s_axis_rx_tlast),
    .s_tuser_i    (s_axis_rx_tuser),
    .beat_valid_o (p_valid),
    .beat_o       (p_beat),
    .beat_idx_o   (p_idx),
    .hdr_valid_o  (p_hdr_valid),
    .hdr_stb_o    (p_hdr_stb),
    .hdr_o        (p_hdr),
    .l4_valid_o   (p_l4_valid),
    .ulen_valid_o (p_ulen_valid),
    .eof_o        (p_eof),
    .ts_o         (p_ts),
    .frame_stb_o  (frame_stb)
  );

  logic csum_valid;
  logic udp_csum_ok;

  rx_csum u_rx_csum (
    .clk           (clk),
    .rst_n         (rst_n),
    .beat_valid_i  (p_valid),
    .beat_i        (p_beat),
    .beat_idx_i    (p_idx),
    .hdr_i         (p_hdr),
    .l4_valid_i    (p_l4_valid),
    .ulen_valid_i  (p_ulen_valid),
    .csum_valid_o  (csum_valid),
    .udp_csum_ok_o (udp_csum_ok)
  );

  // ---- steering stage ----
  logic             s_valid;
  beat_t            s_beat;
  logic             s_steer_valid;
  steer_t           s_steer;
  eof_t             s_eof;
  logic [TS_W-1:0]  s_ts;
  logic             hit_stb;
  logic [IDX_W-1:0] hit_idx;

  flow_steer #(
    .FLOWS (FLOWS)
  ) u_flow_steer (
    .clk           (clk),
    .rst_n         (rst_n),
    .tbl_we_i      (tbl_we),
    .tbl_idx_i     (tbl_idx),
    .tbl_word_i    (tbl_word),
    .tbl_wdata_i   (tbl_wdata),
    .tbl_rdata_o   (tbl_rdata),
    .default_q_i   (default_q),
    .beat_valid_i  (p_valid),
    .beat_i        (p_beat),
    .hdr_valid_i   (p_hdr_valid),
    .hdr_stb_i     (p_hdr_stb),
    .hdr_i         (p_hdr),
    .eof_i         (p_eof),
    .ts_i          (p_ts),
    .beat_valid_o  (s_valid),
    .beat_o        (s_beat),
    .steer_valid_o (s_steer_valid),
    .steer_o       (s_steer),
    .eof_o         (s_eof),
    .ts_o          (s_ts),
    .hit_stb_o     (hit_stb),
    .hit_idx_o     (hit_idx)
  );

  // ---- end of frame: status, verdict, where it goes ----
  logic                s_last;
  logic                udp_ok;
  logic [STATUS_W-1:0] status;
  logic                accel_bad;
  logic                slow;          // the frame is for the slow path
  logic                drop_fcs;
  logic                drop_oversize;
  pkt_meta_t           meta_wr;

  assign s_last = s_valid && s_beat.last;
  assign udp_ok = s_steer.is_udp && !s_steer.udp_csum_zero && udp_csum_ok && !s_eof.len_err;

  always_comb begin
    status                   = '0;
    status[ST_IP_CSUM_OK]    = s_steer.is_ipv4 && s_eof.ip_csum_ok;
    status[ST_UDP_CSUM_OK]   = udp_ok;
    status[ST_NOT_IP]        = !s_steer.is_ipv4;
    status[ST_NOT_UDP]       = !s_steer.is_udp;
    status[ST_FCS_ERR]       = s_beat.err;
    status[ST_FRAG]          = s_steer.is_ipv4 && s_steer.frag;
    status[ST_UDP_CSUM_NONE] = s_steer.is_udp && s_steer.udp_csum_zero;
    status[ST_LEN_ERR]       = s_eof.len_err;
    status[ST_VLAN]          = s_steer.vlan;
    status[ST_FLOW_HIT]      = s_steer.hit;
  end

  // The accelerator is told to discard on anything that makes the payload
  // untrustworthy. A zero UDP checksum is not an error.
  assign accel_bad = s_beat.err || s_eof.oversize || s_eof.len_err || !s_eof.ip_csum_ok ||
                     (!s_steer.udp_csum_zero && !udp_csum_ok);

  assign slow          = !s_steer.to_accel;
  assign drop_oversize = s_last && slow && s_eof.oversize;
  assign drop_fcs      = s_last && slow && !s_eof.oversize && s_beat.err && !rx_all;

  always_comb begin
    meta_wr.len     = s_eof.len;
    meta_wr.qid   = s_steer.qid;
    meta_wr.flow_id = s_steer.flow_id;
    meta_wr.status  = status;
    meta_wr.ts      = s_ts;
  end

  // ---- fast path ----
  logic        accel_pkt_stb;
  logic        accel_drop_stb;
  logic        fast_lat_stb;
  logic [11:0] fast_lat;

  accel_port u_accel_port (
    .clk           (clk),
    .rst_n         (rst_n),
    .beat_valid_i  (s_valid),
    .beat_i        (s_beat),
    .steer_valid_i (s_steer_valid),
    .steer_i       (s_steer),
    .bad_i         (accel_bad),
    .ts_i          (s_ts),
    .cyc_i         (cyc_q),
    .m_tvalid_o    (m_axis_accel_tvalid),
    .m_tready_i    (m_axis_accel_tready),
    .m_tdata_o     (m_axis_accel_tdata),
    .m_tkeep_o     (m_axis_accel_tkeep),
    .m_tlast_o     (m_axis_accel_tlast),
    .m_tuser_o     (m_axis_accel_tuser),
    .m_tflow_o     (m_axis_accel_tflow),
    .pkt_stb_o     (accel_pkt_stb),
    .drop_stb_o    (accel_drop_stb),
    .lat_stb_o     (fast_lat_stb),
    .lat_o         (fast_lat)
  );

  // ---- slow path ----
  logic              pb_drop_full;
  logic              meta_valid;
  logic              meta_ready;
  pkt_meta_t         meta_rd;
  logic              pb_valid;
  logic              pb_ready;
  logic [DATA_W-1:0] pb_data;
  logic              pb_last;
  logic [PB_AW:0]    pb_level;

  pkt_buffer #(
    .WORDS (PKT_BUF_WORDS)
  ) u_pkt_buffer (
    .clk             (clk),
    .rst_n           (rst_n),
    .beat_valid_i    (s_valid),
    .beat_i          (s_beat),
    .commit_i        (slow && !s_eof.oversize && (!s_beat.err || rx_all)),
    .meta_i          (meta_wr),
    .drop_full_stb_o (pb_drop_full),
    .meta_valid_o    (meta_valid),
    .meta_ready_i    (meta_ready),
    .meta_o          (meta_rd),
    .rd_valid_o      (pb_valid),
    .rd_ready_i      (pb_ready),
    .rd_data_o       (pb_data),
    .rd_last_o       (pb_last),
    .level_o         (pb_level)
  );

  logic [NUM_Q-1:0] q_pkt_stb;
  logic [LEN_W-1:0] q_pkt_len;
  logic             drop_no_desc;
  logic             stall_stb;
  logic             trunc_stb;
  logic             slow_lat_stb;
  logic [15:0]      slow_lat;
  logic             wr_beat_stb;
  logic             rd_beat_stb;
  logic             wr_err_stb;
  logic             rd_err_stb;

  dma_top #(
    .NUM_Q (NUM_Q)
  ) u_dma_top (
    .clk                (clk),
    .rst_n              (rst_n),
    .q_en_i             (q_en),
    .drop_en_i          (drop_en),
    .desc_base_i        (desc_base),
    .desc_size_i        (desc_size),
    .desc_tail_i        (desc_tail),
    .desc_head_o        (desc_head),
    .cpl_base_i         (cpl_base),
    .cpl_size_i         (cpl_size),
    .cpl_tail_i         (cpl_tail),
    .cpl_head_o         (cpl_head),
    .max_outstanding_i  (max_outstanding),
    .cyc_i              (cyc_q),
    .meta_valid_i       (meta_valid),
    .meta_ready_o       (meta_ready),
    .meta_i             (meta_rd),
    .pb_valid_i         (pb_valid),
    .pb_ready_o         (pb_ready),
    .pb_data_i          (pb_data),
    .pb_last_i          (pb_last),
    .m_awvalid_o        (m_axi_awvalid),
    .m_awready_i        (m_axi_awready),
    .m_awaddr_o         (m_axi_awaddr),
    .m_awlen_o          (m_axi_awlen),
    .m_awid_o           (m_axi_awid),
    .m_wvalid_o         (m_axi_wvalid),
    .m_wready_i         (m_axi_wready),
    .m_wdata_o          (m_axi_wdata),
    .m_wstrb_o          (m_axi_wstrb),
    .m_wlast_o          (m_axi_wlast),
    .m_bvalid_i         (m_axi_bvalid),
    .m_bready_o         (m_axi_bready),
    .m_bid_i            (m_axi_bid),
    .m_bresp_i          (m_axi_bresp),
    .m_arvalid_o        (m_axi_arvalid),
    .m_arready_i        (m_axi_arready),
    .m_araddr_o         (m_axi_araddr),
    .m_arlen_o          (m_axi_arlen),
    .m_rvalid_i         (m_axi_rvalid),
    .m_rready_o         (m_axi_rready),
    .m_rdata_i          (m_axi_rdata),
    .m_rresp_i          (m_axi_rresp),
    .m_rlast_i          (m_axi_rlast),
    .q_pkt_stb_o        (q_pkt_stb),
    .q_pkt_len_o        (q_pkt_len),
    .drop_no_desc_stb_o (drop_no_desc),
    .stall_stb_o        (stall_stb),
    .trunc_stb_o        (trunc_stb),
    .lat_stb_o          (slow_lat_stb),
    .lat_o              (slow_lat),
    .wr_beat_stb_o      (wr_beat_stb),
    .rd_beat_stb_o      (rd_beat_stb),
    .wr_err_stb_o       (wr_err_stb),
    .rd_err_stb_o       (rd_err_stb)
  );

  // every transfer is a full-width INCR burst
  assign m_axi_awsize  = 3'd3;
  assign m_axi_awburst = 2'b01;
  assign m_axi_arsize  = 3'd3;
  assign m_axi_arburst = 2'b01;
  assign m_axi_arid    = AXI_ID_DATA;

  // ---- registers ----
  logic [NUM_EV-1:0] ev;

  always_comb begin
    ev                   = '0;
    ev[EV_RX_FRAME]      = frame_stb;
    ev[EV_ACCEL_PKT]     = accel_pkt_stb;
    ev[EV_DROP_BUF]      = pb_drop_full;
    ev[EV_DROP_NO_DESC]  = drop_no_desc;
    ev[EV_DROP_ACCEL]    = accel_drop_stb;
    ev[EV_DROP_FCS]      = drop_fcs;
    ev[EV_DROP_OVERSIZE] = drop_oversize;
    ev[EV_WR_BEAT]       = wr_beat_stb;
    ev[EV_RD_BEAT]       = rd_beat_stb;
    ev[EV_TRUNC]         = trunc_stb;
    ev[EV_STALL]         = stall_stb;
  end

  csr #(
    .NUM_Q (NUM_Q),
    .FLOWS (FLOWS)
  ) u_csr (
    .clk               (clk),
    .rst_n             (rst_n),
    .s_awvalid_i       (s_axil_awvalid),
    .s_awready_o       (s_axil_awready),
    .s_awaddr_i        (s_axil_awaddr),
    .s_wvalid_i        (s_axil_wvalid),
    .s_wready_o        (s_axil_wready),
    .s_wdata_i         (s_axil_wdata),
    .s_bvalid_o        (s_axil_bvalid),
    .s_bready_i        (s_axil_bready),
    .s_arvalid_i       (s_axil_arvalid),
    .s_arready_o       (s_axil_arready),
    .s_araddr_i        (s_axil_araddr),
    .s_rvalid_o        (s_axil_rvalid),
    .s_rready_i        (s_axil_rready),
    .s_rdata_o         (s_axil_rdata),
    .rx_en_o           (rx_en),
    .rx_all_o          (rx_all),
    .default_q_o       (default_q),
    .max_len_o         (max_len),
    .max_outstanding_o (max_outstanding),
    .q_en_o            (q_en),
    .drop_en_o         (drop_en),
    .desc_base_o       (desc_base),
    .desc_size_o       (desc_size),
    .desc_tail_o       (desc_tail),
    .desc_head_i       (desc_head),
    .cpl_base_o        (cpl_base),
    .cpl_size_o        (cpl_size),
    .cpl_tail_o        (cpl_tail),
    .cpl_head_i        (cpl_head),
    .tbl_we_o          (tbl_we),
    .tbl_idx_o         (tbl_idx),
    .tbl_word_o        (tbl_word),
    .tbl_wdata_o       (tbl_wdata),
    .tbl_rdata_i       (tbl_rdata),
    .ev_i              (ev),
    .wr_err_i          (wr_err_stb),
    .rd_err_i          (rd_err_stb),
    .q_pkt_stb_i       (q_pkt_stb),
    .q_pkt_len_i       (q_pkt_len),
    .fast_lat_stb_i    (fast_lat_stb),
    .fast_lat_i        (fast_lat),
    .slow_lat_stb_i    (slow_lat_stb),
    .slow_lat_i        (slow_lat),
    .cyc_i             (cyc_q),
    .irq_o             (irq)
  );

  assign s_axil_bresp = 2'b00;
  assign s_axil_rresp = 2'b00;

`ifndef SYNTHESIS
  // The checksum verdict and the last beat arrive in the same cycle.
  a_csum_aligned : assert property (@(posedge clk) disable iff (!rst_n)
    csum_valid == s_last)
    else $error("nic_top: checksum verdict not aligned with the last beat");

  a_rx_always_ready : assert property (@(posedge clk) disable iff (!rst_n)
    s_axis_rx_tready)
    else $error("nic_top: s_axis_rx_tready dropped");

  // every frame has a steering decision by its last beat
  a_steer_by_last : assert property (@(posedge clk) disable iff (!rst_n)
    s_last |-> s_steer_valid)
    else $error("nic_top: frame ended without a steering decision");
`endif

endmodule : nic_top
