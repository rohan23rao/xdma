// Flow table and steering decision.
//
// FLOWS entries, exact match on {dst_ip, dst_port} and, if the entry asks
// for it, src_ip. The lowest matching index wins. An entry's action is
// {to_accel, queue, flow_id}. A frame that matches nothing, or is not UDP,
// goes to the default queue.
//
// The table is flops and every entry compares in parallel when the parser
// raises hdr_stb_i. The frame stream is registered once on the way through,
// so the decision and the beat that completed the header leave together.
//
// Latency: 1 cycle for the stream and for the decision.
// Critical path: header fields -> 80-bit compare per entry -> priority
// select -> action mux -> steer register.

module flow_steer
  import nic_pkg::*;
#(
  parameter  int unsigned FLOWS = nic_pkg::DEF_FLOWS,
  localparam int unsigned IDX_W = (FLOWS > 1) ? $clog2(FLOWS) : 1
) (
  input  logic                clk,
  input  logic                rst_n,

  // table access from the CSR block: four 32-bit words per entry
  //   0 dst_ip   1 src_ip   2 dst_port[15:0]
  //   3 {flow_id[31:16], queue[5:4], to_accel[2], match_src[1], valid[0]}
  input  logic                tbl_we_i,
  input  logic [IDX_W-1:0]    tbl_idx_i,
  input  logic [1:0]          tbl_word_i,
  input  logic [31:0]         tbl_wdata_i,
  output logic [31:0]         tbl_rdata_o,

  input  logic [QID_W-1:0]    default_q_i,

  // from the parser
  input  logic                beat_valid_i,
  input  beat_t               beat_i,
  input  logic                hdr_valid_i,
  input  logic                hdr_stb_i,
  input  hdr_t                hdr_i,
  input  eof_t                eof_i,
  input  logic [TS_W-1:0]     ts_i,

  // one stage later
  output logic                beat_valid_o,
  output beat_t               beat_o,
  output logic                steer_valid_o,
  output steer_t              steer_o,
  output eof_t                eof_o,
  output logic [TS_W-1:0]     ts_o,

  output logic                hit_stb_o,    // a frame matched entry hit_idx_o
  output logic [IDX_W-1:0]    hit_idx_o
);

  logic [FLOWS-1:0]     valid_q;
  logic [FLOWS-1:0]     match_src_q;
  logic [FLOWS-1:0]     to_accel_q;
  logic [31:0]          dst_ip_q   [FLOWS];
  logic [31:0]          src_ip_q   [FLOWS];
  logic [15:0]          dst_port_q [FLOWS];
  logic [QID_W-1:0]     queue_q    [FLOWS];
  logic [FLOW_ID_W-1:0] flow_id_q  [FLOWS];

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      valid_q     <= '0;
      match_src_q <= '0;
      to_accel_q  <= '0;
      for (int unsigned e = 0; e < FLOWS; e++) begin
        dst_ip_q[e]   <= '0;
        src_ip_q[e]   <= '0;
        dst_port_q[e] <= '0;
        queue_q[e]    <= '0;
        flow_id_q[e]  <= '0;
      end
    end else if (tbl_we_i) begin
      unique case (tbl_word_i)
        2'd0: dst_ip_q[tbl_idx_i]   <= tbl_wdata_i;
        2'd1: src_ip_q[tbl_idx_i]   <= tbl_wdata_i;
        2'd2: dst_port_q[tbl_idx_i] <= tbl_wdata_i[15:0];
        default: begin
          valid_q[tbl_idx_i]     <= tbl_wdata_i[0];
          match_src_q[tbl_idx_i] <= tbl_wdata_i[1];
          to_accel_q[tbl_idx_i]  <= tbl_wdata_i[2];
          queue_q[tbl_idx_i]     <= tbl_wdata_i[4 +: QID_W];
          flow_id_q[tbl_idx_i]   <= tbl_wdata_i[31:16];
        end
      endcase
    end
  end

  always_comb begin
    unique case (tbl_word_i)
      2'd0:    tbl_rdata_o = dst_ip_q[tbl_idx_i];
      2'd1:    tbl_rdata_o = src_ip_q[tbl_idx_i];
      2'd2:    tbl_rdata_o = {16'd0, dst_port_q[tbl_idx_i]};
      default: begin
        tbl_rdata_o             = '0;
        tbl_rdata_o[0]          = valid_q[tbl_idx_i];
        tbl_rdata_o[1]          = match_src_q[tbl_idx_i];
        tbl_rdata_o[2]          = to_accel_q[tbl_idx_i];
        tbl_rdata_o[4 +: QID_W] = queue_q[tbl_idx_i];
        tbl_rdata_o[31:16]      = flow_id_q[tbl_idx_i];
      end
    endcase
  end

  // ---- match ----
  logic [FLOWS-1:0] match;
  logic             hit;
  logic [IDX_W-1:0] hit_idx;

  always_comb begin
    for (int unsigned e = 0; e < FLOWS; e++) begin
      match[e] = valid_q[e] && hdr_i.steer_ok &&
                 (hdr_i.dst_ip == dst_ip_q[e]) &&
                 (hdr_i.dst_port == dst_port_q[e]) &&
                 (!match_src_q[e] || (hdr_i.src_ip == src_ip_q[e]));
    end
    hit     = |match;
    hit_idx = '0;
    for (int e = int'(FLOWS) - 1; e >= 0; e--) begin
      if (match[e]) hit_idx = IDX_W'(e);
    end
  end

  steer_t steer_d;

  always_comb begin
    steer_d               = '0;
    steer_d.hit           = hit;
    steer_d.to_accel      = hit && to_accel_q[hit_idx];
    steer_d.qid         = hit ? queue_q[hit_idx] : default_q_i;
    steer_d.flow_id       = hit ? flow_id_q[hit_idx] : '0;
    steer_d.is_ipv4       = hdr_i.is_ipv4;
    steer_d.is_udp        = hdr_i.is_udp;
    steer_d.frag          = hdr_i.frag;
    steer_d.vlan          = hdr_i.vlan;
    steer_d.udp_csum_zero = hdr_i.udp_csum_zero;
    steer_d.pay_off       = hdr_i.l4_off + 7'd8;
    steer_d.pay_len       = hdr_i.udp_len - 16'd8;
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      beat_valid_o  <= 1'b0;
      beat_o        <= '0;
      steer_valid_o <= 1'b0;
      steer_o       <= '0;
      eof_o         <= '0;
      ts_o          <= '0;
      hit_stb_o     <= 1'b0;
      hit_idx_o     <= '0;
    end else begin
      beat_valid_o  <= beat_valid_i;
      steer_valid_o <= hdr_valid_i;
      hit_stb_o     <= hdr_stb_i && hit;
      if (beat_valid_i) begin
        beat_o <= beat_i;
        eof_o  <= eof_i;
        ts_o   <= ts_i;
      end
      if (hdr_stb_i) begin
        steer_o   <= steer_d;
        hit_idx_o <= hit_idx;
      end
    end
  end

`ifndef SYNTHESIS
  // The decision does not change while a frame is going through.
  a_steer_stable : assert property (@(posedge clk) disable iff (!rst_n)
    (steer_valid_o && $past(steer_valid_o) && !$past(beat_valid_o && beat_o.last))
      |-> $stable(steer_o))
    else $error("flow_steer: decision changed inside a frame");
`endif

endmodule : flow_steer
