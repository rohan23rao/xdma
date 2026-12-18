// Testbench top: rx_parser and rx_csum with every header field on its own
// port, so a test can compare them one by one.

module parse_tb
  import nic_pkg::*;
(
  input  logic              clk,
  input  logic              rst_n,
  input  logic              en_i,
  input  logic [LEN_W-1:0]  max_len_i,

  input  logic              s_tvalid,
  output logic              s_tready,
  input  logic [DATA_W-1:0] s_tdata,
  input  logic [KEEP_W-1:0] s_tkeep,
  input  logic              s_tlast,
  input  logic              s_tuser,

  output logic              beat_valid,
  output logic [DATA_W-1:0] beat_data,
  output logic [KEEP_W-1:0] beat_keep,
  output logic              beat_last,
  output logic              beat_err,
  output logic              beat_sof,

  output logic              hdr_valid,
  output logic              hdr_stb,
  output logic              is_ipv4,
  output logic              is_udp,
  output logic              frag,
  output logic              vlan,
  output logic              steer_ok,
  output logic              udp_csum_zero,
  output logic [6:0]        l4_off,
  output logic [31:0]       src_ip,
  output logic [31:0]       dst_ip,
  output logic [15:0]       src_port,
  output logic [15:0]       dst_port,
  output logic [15:0]       udp_len,

  output logic [LEN_W-1:0]  eof_len,
  output logic              eof_ip_csum_ok,
  output logic              eof_len_err,
  output logic              eof_oversize,
  output logic [TS_W-1:0]   ts,
  output logic              frame_stb,

  output logic              csum_valid,
  output logic              udp_csum_ok
);

  logic [TS_W-1:0] cyc_q;
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) cyc_q <= '0;
    else        cyc_q <= cyc_q + TS_W'(1);
  end

  beat_t      beat;
  hdr_t       hdr;
  eof_t       eof;
  logic [7:0] beat_idx;
  logic       l4_valid;
  logic       ulen_valid;

  rx_parser u_rx_parser (
    .clk          (clk),
    .rst_n        (rst_n),
    .en_i         (en_i),
    .max_len_i    (max_len_i),
    .cyc_i        (cyc_q),
    .s_tvalid_i   (s_tvalid),
    .s_tready_o   (s_tready),
    .s_tdata_i    (s_tdata),
    .s_tkeep_i    (s_tkeep),
    .s_tlast_i    (s_tlast),
    .s_tuser_i    (s_tuser),
    .beat_valid_o (beat_valid),
    .beat_o       (beat),
    .beat_idx_o   (beat_idx),
    .hdr_valid_o  (hdr_valid),
    .hdr_stb_o    (hdr_stb),
    .hdr_o        (hdr),
    .l4_valid_o   (l4_valid),
    .ulen_valid_o (ulen_valid),
    .eof_o        (eof),
    .ts_o         (ts),
    .frame_stb_o  (frame_stb)
  );

  rx_csum u_rx_csum (
    .clk           (clk),
    .rst_n         (rst_n),
    .beat_valid_i  (beat_valid),
    .beat_i        (beat),
    .beat_idx_i    (beat_idx),
    .hdr_i         (hdr),
    .l4_valid_i    (l4_valid),
    .ulen_valid_i  (ulen_valid),
    .csum_valid_o  (csum_valid),
    .udp_csum_ok_o (udp_csum_ok)
  );

  assign beat_data = beat.data;
  assign beat_keep = beat.keep;
  assign beat_last = beat.last;
  assign beat_err  = beat.err;
  assign beat_sof  = beat.sof;

  assign is_ipv4       = hdr.is_ipv4;
  assign is_udp        = hdr.is_udp;
  assign frag          = hdr.frag;
  assign vlan          = hdr.vlan;
  assign steer_ok      = hdr.steer_ok;
  assign udp_csum_zero = hdr.udp_csum_zero;
  assign l4_off        = hdr.l4_off;
  assign src_ip        = hdr.src_ip;
  assign dst_ip        = hdr.dst_ip;
  assign src_port      = hdr.src_port;
  assign dst_port      = hdr.dst_port;
  assign udp_len       = hdr.udp_len;

  assign eof_len        = eof.len;
  assign eof_ip_csum_ok = eof.ip_csum_ok;
  assign eof_len_err    = eof.len_err;
  assign eof_oversize   = eof.oversize;

endmodule : parse_tb
