// Control and status registers behind an AXI4-Lite slave, the event
// counters, the latency histograms and the per-queue interrupt logic.
//
// Map (32-bit registers, byte addresses; docs/interface.md has the fields):
//
//   0x000  ID            0x004  CTRL         0x008  MAX_LEN
//   0x00C  AXI_LIMIT     0x010  STATUS       0x014  CYCLES
//   0x040 + 4*n          event counter n (nic_pkg::EV_*)
//   0x100 + 0x40*q       queue q: ring bases, sizes, pointers, interrupt
//                        thresholds, control, packet and byte counters
//   0x400 + 0x10*e       flow table entry e, four words (held in flow_steer)
//   0x800 + 4*b          fast-path latency histogram, bin b
//   0x820 + 4*b          slow-path latency histogram, bin b
//
// One write or one read at a time. A write needs AW and W valid together.
// Unmapped addresses read as zero and ignore writes. WSTRB is ignored: all
// registers are written whole.
//
// Latency: read data and write response 1 cycle after the request.
// Critical path: araddr -> region decode -> queue / counter read mux ->
// rdata register.

module csr
  import nic_pkg::*;
#(
  parameter  int unsigned NUM_Q   = nic_pkg::DEF_NUM_Q,
  parameter  int unsigned FLOWS   = nic_pkg::DEF_FLOWS,
  localparam int unsigned IDX_W   = (FLOWS > 1) ? $clog2(FLOWS) : 1
) (
  input  logic                          clk,
  input  logic                          rst_n,

  // AXI4-Lite slave
  input  logic                          s_awvalid_i,
  output logic                          s_awready_o,
  input  logic [CSR_ADDR_W-1:0]         s_awaddr_i,
  input  logic                          s_wvalid_i,
  output logic                          s_wready_o,
  input  logic [31:0]                   s_wdata_i,
  output logic                          s_bvalid_o,
  input  logic                          s_bready_i,
  input  logic                          s_arvalid_i,
  output logic                          s_arready_o,
  input  logic [CSR_ADDR_W-1:0]         s_araddr_i,
  output logic                          s_rvalid_o,
  input  logic                          s_rready_i,
  output logic [31:0]                   s_rdata_o,

  // configuration
  output logic                          rx_en_o,
  output logic                          rx_all_o,
  output logic [QID_W-1:0]              default_q_o,
  output logic [LEN_W-1:0]              max_len_o,
  output logic [3:0]                    max_outstanding_o,
  output logic [NUM_Q-1:0]              q_en_o,
  output logic [NUM_Q-1:0]              drop_en_o,
  output logic [NUM_Q-1:0][ADDR_W-1:0]  desc_base_o,
  output logic [NUM_Q-1:0][3:0]         desc_size_o,
  output logic [NUM_Q-1:0][PTR_W-1:0]   desc_tail_o,
  input  logic [NUM_Q-1:0][PTR_W-1:0]   desc_head_i,
  output logic [NUM_Q-1:0][ADDR_W-1:0]  cpl_base_o,
  output logic [NUM_Q-1:0][3:0]         cpl_size_o,
  output logic [NUM_Q-1:0][PTR_W-1:0]   cpl_tail_o,
  input  logic [NUM_Q-1:0][PTR_W-1:0]   cpl_head_i,

  // flow table, stored in flow_steer
  output logic                          tbl_we_o,
  output logic [IDX_W-1:0]              tbl_idx_o,
  output logic [1:0]                    tbl_word_o,
  output logic [31:0]                   tbl_wdata_o,
  input  logic [31:0]                   tbl_rdata_i,

  // events
  input  logic [NUM_EV-1:0]             ev_i,
  input  logic                          wr_err_i,
  input  logic                          rd_err_i,
  input  logic [NUM_Q-1:0]              q_pkt_stb_i,
  input  logic [LEN_W-1:0]              q_pkt_len_i,
  input  logic                          fast_lat_stb_i,
  input  logic [11:0]                   fast_lat_i,
  input  logic                          slow_lat_stb_i,
  input  logic [15:0]                   slow_lat_i,
  input  logic [TS_W-1:0]               cyc_i,

  output logic [NUM_Q-1:0]              irq_o
);

  localparam logic [31:0] ID_VALUE = 32'h4E49_4301;  // "NIC", revision 1

  // ---- AXI4-Lite ----
  logic                  wr_fire;
  logic                  rd_fire;
  logic [CSR_ADDR_W-1:0] waddr;
  logic [CSR_ADDR_W-1:0] raddr;
  logic                  bvalid_q;
  logic                  rvalid_q;
  logic [31:0]           rdata_q;
  logic [31:0]           rdata_d;

  assign wr_fire     = s_awvalid_i && s_wvalid_i && !bvalid_q;
  assign s_awready_o = wr_fire;
  assign s_wready_o  = wr_fire;
  assign s_bvalid_o  = bvalid_q;
  assign rd_fire     = s_arvalid_i && !rvalid_q;
  assign s_arready_o = !rvalid_q;
  assign s_rvalid_o  = rvalid_q;
  assign s_rdata_o   = rdata_q;
  assign waddr       = s_awaddr_i;
  assign raddr       = s_araddr_i;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      bvalid_q <= 1'b0;
      rvalid_q <= 1'b0;
      rdata_q  <= '0;
    end else begin
      if (wr_fire)         bvalid_q <= 1'b1;
      else if (s_bready_i) bvalid_q <= 1'b0;
      if (rd_fire) begin
        rvalid_q <= 1'b1;
        rdata_q  <= rdata_d;
      end else if (s_rready_i) begin
        rvalid_q <= 1'b0;
      end
    end
  end

  // ---- region decode ----
  logic       w_glob;
  logic       w_queue;
  logic       w_flow;
  logic [1:0] w_q;
  logic [3:0] w_reg;

  assign w_glob  = wr_fire && (waddr[11:8] == 4'h0);
  assign w_queue = wr_fire && (waddr[11:8] == 4'h1);
  assign w_flow  = wr_fire && (waddr[11:10] == 2'b01);
  assign w_q     = waddr[7:6];
  assign w_reg   = waddr[5:2];

  // The flow table has one index port; a write owns it for its cycle.
  assign tbl_we_o    = w_flow && (32'(waddr[9:4]) < FLOWS);
  assign tbl_idx_o   = wr_fire ? waddr[4 +: IDX_W] : raddr[4 +: IDX_W];
  assign tbl_word_o  = wr_fire ? waddr[3:2] : raddr[3:2];
  assign tbl_wdata_o = s_wdata_i;

  // ---- global registers ----
  logic             rx_en_q;
  logic             rx_all_q;
  logic [QID_W-1:0] default_q_q;
  logic [LEN_W-1:0] max_len_q;
  logic [3:0]       max_out_q;
  logic             wr_err_q;
  logic             rd_err_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      rx_en_q     <= 1'b0;
      rx_all_q    <= 1'b0;
      default_q_q <= '0;
      max_len_q   <= LEN_W'(MAX_LEN_RESET);
      max_out_q   <= 4'd4;
      wr_err_q    <= 1'b0;
      rd_err_q    <= 1'b0;
    end else begin
      if (wr_err_i) wr_err_q <= 1'b1;
      if (rd_err_i) rd_err_q <= 1'b1;
      if (w_glob) begin
        unique case (waddr[7:2])
          6'h01: begin
            rx_en_q     <= s_wdata_i[0];
            rx_all_q    <= s_wdata_i[1];
            default_q_q <= s_wdata_i[4 +: QID_W];
          end
          6'h02: max_len_q <= s_wdata_i[LEN_W-1:0];
          6'h03: max_out_q <= s_wdata_i[3:0];
          6'h04: begin
            // write 1 to clear
            if (s_wdata_i[0]) wr_err_q <= 1'b0;
            if (s_wdata_i[1]) rd_err_q <= 1'b0;
          end
          default: ;
        endcase
      end
    end
  end

  assign rx_en_o           = rx_en_q;
  assign rx_all_o          = rx_all_q;
  assign default_q_o       = default_q_q;
  assign max_len_o         = max_len_q;
  assign max_outstanding_o = max_out_q;

  // ---- event counters ----
  logic [NUM_EV-1:0][31:0] ev_cnt_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      ev_cnt_q <= '0;
    end else begin
      for (int unsigned i = 0; i < NUM_EV; i++) begin
        if (ev_i[i]) ev_cnt_q[i] <= ev_cnt_q[i] + 32'd1;
      end
    end
  end

  // ---- per-queue registers ----
  logic [NUM_Q-1:0]              q_en_q;
  logic [NUM_Q-1:0]              drop_en_q;
  logic [NUM_Q-1:0]              irq_en_q;
  logic [NUM_Q-1:0][ADDR_W-1:0]  desc_base_q;
  logic [NUM_Q-1:0][3:0]         desc_size_q;
  logic [NUM_Q-1:0][PTR_W-1:0]   desc_tail_q;
  logic [NUM_Q-1:0][ADDR_W-1:0]  cpl_base_q;
  logic [NUM_Q-1:0][3:0]         cpl_size_q;
  logic [NUM_Q-1:0][PTR_W-1:0]   cpl_tail_q;
  logic [NUM_Q-1:0][15:0]        irq_cnt_q;
  logic [NUM_Q-1:0][15:0]        irq_timer_q;
  logic [NUM_Q-1:0][31:0]        q_pkts_q;
  logic [NUM_Q-1:0][31:0]        q_bytes_q;
  logic [NUM_Q-1:0]              cpl_tail_wr;

  always_comb begin
    for (int unsigned i = 0; i < NUM_Q; i++) begin
      cpl_tail_wr[i] = w_queue && (32'(w_q) == i) && (w_reg == 4'd9);
    end
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      q_en_q      <= '0;
      drop_en_q   <= '0;
      irq_en_q    <= '0;
      desc_base_q <= '0;
      desc_tail_q <= '0;
      cpl_base_q  <= '0;
      cpl_tail_q  <= '0;
      irq_timer_q <= '0;
      q_pkts_q    <= '0;
      q_bytes_q   <= '0;
      for (int unsigned i = 0; i < NUM_Q; i++) begin
        desc_size_q[i] <= 4'd1;
        cpl_size_q[i]  <= 4'd1;
        irq_cnt_q[i]   <= 16'd1;
      end
    end else begin
      for (int unsigned i = 0; i < NUM_Q; i++) begin
        if (q_pkt_stb_i[i]) begin
          q_pkts_q[i]  <= q_pkts_q[i] + 32'd1;
          q_bytes_q[i] <= q_bytes_q[i] + 32'(q_pkt_len_i);
        end
        if (w_queue && (32'(w_q) == i)) begin
          unique case (w_reg)
            4'd0:  desc_base_q[i][31:0]  <= s_wdata_i;
            4'd1:  desc_base_q[i][63:32] <= s_wdata_i;
            4'd2:  desc_size_q[i]        <= s_wdata_i[3:0];
            4'd3:  desc_tail_q[i]        <= s_wdata_i[PTR_W-1:0];
            4'd5:  cpl_base_q[i][31:0]   <= s_wdata_i;
            4'd6:  cpl_base_q[i][63:32]  <= s_wdata_i;
            4'd7:  cpl_size_q[i]         <= s_wdata_i[3:0];
            4'd9:  cpl_tail_q[i]         <= s_wdata_i[PTR_W-1:0];
            4'd10: irq_cnt_q[i]          <= s_wdata_i[15:0];
            4'd11: irq_timer_q[i]        <= s_wdata_i[15:0];
            4'd12: begin
              q_en_q[i]    <= s_wdata_i[0];
              drop_en_q[i] <= s_wdata_i[1];
              irq_en_q[i]  <= s_wdata_i[2];
            end
            default: ;
          endcase
        end
        // A disabled queue has no ring: both software pointers go back to
        // zero with the hardware ones (see desc_fetch and cpl_wr).
        if (!q_en_q[i]) begin
          desc_tail_q[i] <= '0;
          cpl_tail_q[i]  <= '0;
        end
      end
    end
  end

  for (genvar gq = 0; gq < int'(NUM_Q); gq++) begin : gen_irq
    irq_coalesce u_irq (
      .clk            (clk),
      .rst_n          (rst_n),
      .en_i           (q_en_q[gq] && irq_en_q[gq]),
      .head_i         (cpl_head_i[gq]),
      .tail_i         (cpl_tail_q[gq]),
      .tail_wr_i      (cpl_tail_wr[gq]),
      .cnt_thresh_i   (irq_cnt_q[gq]),
      .timer_thresh_i (irq_timer_q[gq]),
      .irq_o          (irq_o[gq])
    );
  end

  assign q_en_o      = q_en_q;
  assign drop_en_o   = drop_en_q;
  assign desc_base_o = desc_base_q;
  assign desc_size_o = desc_size_q;
  assign desc_tail_o = desc_tail_q;
  assign cpl_base_o  = cpl_base_q;
  assign cpl_size_o  = cpl_size_q;
  assign cpl_tail_o  = cpl_tail_q;

  // ---- histograms ----
  logic [7:0][31:0] fast_bins;
  logic [7:0][31:0] slow_bins;

  lat_hist #(
    .BASE  (2),
    .VAL_W (12)
  ) u_fast_hist (
    .clk    (clk),
    .rst_n  (rst_n),
    .stb_i  (fast_lat_stb_i),
    .val_i  (fast_lat_i),
    .bins_o (fast_bins)
  );

  lat_hist #(
    .BASE  (5),
    .VAL_W (16)
  ) u_slow_hist (
    .clk    (clk),
    .rst_n  (rst_n),
    .stb_i  (slow_lat_stb_i),
    .val_i  (slow_lat_i),
    .bins_o (slow_bins)
  );

  // ---- read mux ----
  logic [1:0]  r_q;
  logic [3:0]  r_reg;
  logic [31:0] r_queue;

  assign r_q   = raddr[7:6];
  assign r_reg = raddr[5:2];

  always_comb begin
    r_queue = '0;
    for (int unsigned i = 0; i < NUM_Q; i++) begin
      if (32'(r_q) == i) begin
        unique case (r_reg)
          4'd0:    r_queue = desc_base_q[i][31:0];
          4'd1:    r_queue = desc_base_q[i][63:32];
          4'd2:    r_queue = 32'(desc_size_q[i]);
          4'd3:    r_queue = 32'(desc_tail_q[i]);
          4'd4:    r_queue = 32'(desc_head_i[i]);
          4'd5:    r_queue = cpl_base_q[i][31:0];
          4'd6:    r_queue = cpl_base_q[i][63:32];
          4'd7:    r_queue = 32'(cpl_size_q[i]);
          4'd8:    r_queue = 32'(cpl_head_i[i]);
          4'd9:    r_queue = 32'(cpl_tail_q[i]);
          4'd10:   r_queue = 32'(irq_cnt_q[i]);
          4'd11:   r_queue = 32'(irq_timer_q[i]);
          4'd12:   r_queue = {29'd0, irq_en_q[i], drop_en_q[i], q_en_q[i]};
          4'd13:   r_queue = q_pkts_q[i];
          4'd14:   r_queue = q_bytes_q[i];
          default: r_queue = '0;
        endcase
      end
    end
  end

  always_comb begin
    rdata_d = '0;
    if (raddr[11:8] == 4'h0) begin
      if (raddr[7:6] == 2'b00) begin
        unique case (raddr[5:2])
          4'h0:    rdata_d = ID_VALUE;
          4'h1:    begin
            rdata_d[0]          = rx_en_q;
            rdata_d[1]          = rx_all_q;
            rdata_d[4 +: QID_W] = default_q_q;
          end
          4'h2:    rdata_d = 32'(max_len_q);
          4'h3:    rdata_d = 32'(max_out_q);
          4'h4:    rdata_d = {30'd0, rd_err_q, wr_err_q};
          4'h5:    rdata_d = cyc_i;
          default: rdata_d = '0;
        endcase
      end else if (32'(raddr[7:2]) - 32'd16 < NUM_EV) begin
        rdata_d = ev_cnt_q[4'(raddr[7:2] - 6'd16)];
      end
    end else if (raddr[11:8] == 4'h1) begin
      rdata_d = r_queue;
    end else if (raddr[11:10] == 2'b01) begin
      rdata_d = (32'(raddr[9:4]) < FLOWS) ? tbl_rdata_i : '0;
    end else if (raddr[11:6] == 6'b1000_00) begin
      rdata_d = raddr[5] ? slow_bins[raddr[4:2]] : fast_bins[raddr[4:2]];
    end
  end

endmodule : csr
