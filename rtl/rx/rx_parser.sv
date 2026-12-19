// Header parser: Ethernet II, one optional 802.1Q tag, IPv4 with any IHL, UDP.
//
// The frame streams through one register. Fields are picked out of each beat
// by byte position: every lane compares its byte index with the offset of
// each field. The offsets move with the VLAN tag (L3 at 14 or 18) and with
// the IHL (L4 at L3 + 4*IHL), so nothing is aligned to a beat.
//
// The IPv4 header checksum is summed here as the header goes by, in
// carry-save form (see nic_pkg): three compressors per beat and no adder. The UDP
// checksum is rx_csum's job; this module tells it where L4 starts.
//
// The MAC cannot be stalled, so s_tready_o is constant 1 and nothing here
// can refuse a beat. A frame that starts while en_i is low is ignored whole.
//
// Latency: 1 cycle, beat in to beat out. hdr_valid_o rises with the output
// beat that completed the header and holds to the frame's last beat.
// Throughput: one beat per cycle.
// Critical path: s_tdata -> ethertype compare -> L3 offset -> per-lane
// index compares -> field muxes, and byte count -> length compares.

module rx_parser
  import nic_pkg::*;
(
  input  logic                clk,
  input  logic                rst_n,

  input  logic                en_i,
  input  logic [LEN_W-1:0]    max_len_i,
  input  logic [TS_W-1:0]     cyc_i,

  input  logic                s_tvalid_i,
  output logic                s_tready_o,
  input  logic [DATA_W-1:0]   s_tdata_i,
  input  logic [KEEP_W-1:0]   s_tkeep_i,
  input  logic                s_tlast_i,
  input  logic                s_tuser_i,

  output logic                beat_valid_o,
  output beat_t               beat_o,
  output logic [7:0]          beat_idx_o,   // index of beat_o in its frame, saturating

  output logic                hdr_valid_o,
  output logic                hdr_stb_o,    // first cycle of hdr_valid_o
  output hdr_t                hdr_o,
  output logic                l4_valid_o,   // hdr_o.l4_off is final
  output logic                ulen_valid_o, // hdr_o.udp_len is final

  output eof_t                eof_o,        // valid with beat_o.last
  output logic [TS_W-1:0]     ts_o,         // cycle the frame's first beat arrived
  output logic                frame_stb_o   // an accepted frame ended
);

  // Everything the parser has learned about the frame so far.
  typedef struct packed {
    logic        vlan;
    logic        et_ip;
    logic        ihl_seen;
    logic [3:0]  ver;
    logic [3:0]  ihl;
    logic [15:0] ip_len;
    logic        frag;
    logic [7:0]  proto;
    logic [31:0] src_ip;
    logic [31:0] dst_ip;
    logic [15:0] sport;
    logic [15:0] dport;
    logic [15:0] ulen;
    logic [15:0] ucsum;
    oc_cs_t      ipsum;      // header checksum so far, carry-save
  } pst_t;

  logic              in_frame_q;
  logic              active_q;
  logic [7:0]        cnt_q;
  logic [LEN_W-1:0]  nbytes_q;
  pst_t              st_q;
  pst_t              st_d;

  logic              sof;
  logic              fresh;
  logic              take;
  logic [7:0]        n;
  pst_t              base;
  logic [LEN_W-1:0]  nbytes_base;

  assign s_tready_o = 1'b1;

  assign sof         = s_tvalid_i && !in_frame_q;
  assign take        = s_tvalid_i && (sof ? en_i : active_q);
  // Between frames the state reads as empty. This is "sof" without
  // s_tvalid_i in it: when the input is not valid nothing is registered, so
  // the valid bit does not have to reach the field logic.
  assign fresh       = !in_frame_q;
  assign n           = fresh ? 8'd0 : cnt_q;
  assign base        = fresh ? '0 : st_q;
  assign nbytes_base = fresh ? '0 : nbytes_q;

  logic [7:0] b [KEEP_W];
  for (genvar gi = 0; gi < int'(KEEP_W); gi++) begin : gen_lane
    assign b[gi] = s_tdata_i[gi * 8 +: 8];
  end

  function automatic logic at(input logic [10:0] idx, input logic [6:0] off,
                              input logic [4:0] k);
    return idx == (11'(off) + 11'(k));
  endfunction

  logic [6:0]  l3_c;
  logic [6:0]  l4_base;
  logic [10:0] idx;
  logic [15:0] w [4];
  logic        in_hdr;

  always_comb begin
    st_d = base;

    // Ethertype, and the tag if there is one. Bytes 12-13 are lanes 4-5 of
    // beat 1; behind a tag the real ethertype is bytes 16-17.
    if (n == 8'd1) begin
      st_d.vlan  = ({b[4], b[5]} == ETYPE_VLAN) && s_tkeep_i[5];
      st_d.et_ip = ({b[4], b[5]} == ETYPE_IPV4) && s_tkeep_i[5];
    end
    if (n == 8'd2 && base.vlan) begin
      st_d.et_ip = ({b[0], b[1]} == ETYPE_IPV4) && s_tkeep_i[1];
    end

    l3_c    = st_d.vlan ? 7'(L3_OFF_VLAN) : 7'(L3_OFF_PLAIN);
    // The IHL byte is at least two beats ahead of the first L4 byte, so the
    // registered copy is enough here.
    l4_base = l3_c + {1'b0, base.ihl, 2'b00};

    for (int unsigned i = 0; i < KEEP_W; i++) begin
      idx = {n, 3'(i)};
      if (s_tkeep_i[i]) begin
        if (at(idx, l3_c, 5'd0)) begin
          st_d.ver      = b[i][7:4];
          st_d.ihl      = b[i][3:0];
          st_d.ihl_seen = 1'b1;
        end
        if (at(idx, l3_c, 5'd2))  st_d.ip_len[15:8] = b[i];
        if (at(idx, l3_c, 5'd3))  st_d.ip_len[7:0]  = b[i];
        // more-fragments flag or a non-zero fragment offset
        if (at(idx, l3_c, 5'd6))  st_d.frag = b[i][5] || (b[i][4:0] != 5'd0);
        if (at(idx, l3_c, 5'd7))  st_d.frag = st_d.frag || (b[i] != 8'd0);
        if (at(idx, l3_c, 5'd9))  st_d.proto = b[i];
        if (at(idx, l3_c, 5'd12)) st_d.src_ip[31:24] = b[i];
        if (at(idx, l3_c, 5'd13)) st_d.src_ip[23:16] = b[i];
        if (at(idx, l3_c, 5'd14)) st_d.src_ip[15:8]  = b[i];
        if (at(idx, l3_c, 5'd15)) st_d.src_ip[7:0]   = b[i];
        if (at(idx, l3_c, 5'd16)) st_d.dst_ip[31:24] = b[i];
        if (at(idx, l3_c, 5'd17)) st_d.dst_ip[23:16] = b[i];
        if (at(idx, l3_c, 5'd18)) st_d.dst_ip[15:8]  = b[i];
        if (at(idx, l3_c, 5'd19)) st_d.dst_ip[7:0]   = b[i];
        if (base.ihl_seen) begin
          if (at(idx, l4_base, 5'd0)) st_d.sport[15:8] = b[i];
          if (at(idx, l4_base, 5'd1)) st_d.sport[7:0]  = b[i];
          if (at(idx, l4_base, 5'd2)) st_d.dport[15:8] = b[i];
          if (at(idx, l4_base, 5'd3)) st_d.dport[7:0]  = b[i];
          if (at(idx, l4_base, 5'd4)) st_d.ulen[15:8]  = b[i];
          if (at(idx, l4_base, 5'd5)) st_d.ulen[7:0]   = b[i];
          if (at(idx, l4_base, 5'd6)) st_d.ucsum[15:8] = b[i];
          if (at(idx, l4_base, 5'd7)) st_d.ucsum[7:0]  = b[i];
        end
      end
    end

    // IPv4 header checksum. L3 and L4 offsets are even, so the 16-bit words
    // of the header are lane pairs. In the beat that carries the IHL every
    // byte from L3 on is inside the header (it is at least 20 bytes), so the
    // end of the header only has to be known from the next beat.
    for (int unsigned j = 0; j < 4; j++) begin
      idx    = {n, 3'(2 * j)};
      in_hdr = (idx >= 11'(l3_c)) && (!base.ihl_seen || (idx < 11'(l4_base)));
      w[j]   = {(in_hdr && s_tkeep_i[2 * j])     ? b[2 * j]     : 8'd0,
                (in_hdr && s_tkeep_i[2 * j + 1]) ? b[2 * j + 1] : 8'd0};
    end
    st_d.ipsum = oc_csa6(base.ipsum.s, base.ipsum.c, w[0], w[1], w[2], w[3]);
  end

  // ---- what this beat settles ----
  logic [LEN_W:0]   nbytes_sum;
  logic [LEN_W-1:0] nbytes_d;
  logic [6:0]       l3_d;
  logic [6:0]       l4_d;
  logic             et_known;
  logic             ip_hdr;
  logic             ip_possible;
  logic             is_ipv4_d;
  logic             udp_cand;
  logic             is_udp_d;
  logic             ip_ok_d;
  logic             done_d;
  logic             done_base;

  assign nbytes_sum = {1'b0, nbytes_base} + (LEN_W + 1)'(keep_count(s_tkeep_i));
  assign nbytes_d   = nbytes_sum[LEN_W] ? '1 : nbytes_sum[LEN_W-1:0];

  assign l3_d = st_d.vlan ? 7'(L3_OFF_VLAN) : 7'(L3_OFF_PLAIN);
  assign l4_d = l3_d + {1'b0, st_d.ihl, 2'b00};

  assign et_known    = nbytes_d >= LEN_W'(l3_d);
  assign ip_hdr      = st_d.et_ip && st_d.ihl_seen && (st_d.ver == 4'd4) && (st_d.ihl >= 4'd5);
  assign ip_possible = st_d.et_ip && (!st_d.ihl_seen || ((st_d.ver == 4'd4) && (st_d.ihl >= 4'd5)));
  assign is_ipv4_d   = ip_hdr && (nbytes_d >= LEN_W'(l3_d) + LEN_W'(20));
  assign udp_cand    = is_ipv4_d && (st_d.proto == PROTO_UDP) && !st_d.frag;
  assign is_udp_d    = udp_cand && (nbytes_d >= LEN_W'(l4_d) + LEN_W'(8));
  assign ip_ok_d     = is_ipv4_d && (nbytes_d >= LEN_W'(l4_d)) && oc_cs_ok(st_d.ipsum);

  // The header is settled when the frame turns out not to be IPv4, or IPv4
  // but not UDP, or when the last byte of the UDP header has gone by. A
  // frame that ends first is classified by what was seen.
  assign done_d    = s_tlast_i || (et_known && !ip_possible) ||
                     (is_ipv4_d && !udp_cand) || is_udp_d;
  assign done_base = fresh ? 1'b0 : hdr_valid_o;

  // ---- registers ----
  beat_t            beat_q;
  logic             beat_valid_q;
  logic [7:0]       beat_idx_q;
  logic             hdr_valid_q;
  logic             hdr_stb_q;
  logic             is_ipv4_q;
  logic             is_udp_q;
  logic             ip_ok_q;
  logic             l4_valid_q;
  logic             ulen_valid_q;
  logic [6:0]       l4_q;
  logic [TS_W-1:0]  ts_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      in_frame_q   <= 1'b0;
      active_q     <= 1'b0;
      cnt_q        <= '0;
      nbytes_q     <= '0;
      st_q         <= '0;
      beat_q       <= '0;
      beat_valid_q <= 1'b0;
      beat_idx_q   <= '0;
      hdr_valid_q  <= 1'b0;
      hdr_stb_q    <= 1'b0;
      is_ipv4_q    <= 1'b0;
      is_udp_q     <= 1'b0;
      ip_ok_q      <= 1'b0;
      l4_valid_q   <= 1'b0;
      ulen_valid_q <= 1'b0;
      l4_q         <= '0;
      ts_q         <= '0;
    end else begin
      beat_valid_q <= take;
      hdr_stb_q    <= 1'b0;

      if (s_tvalid_i) begin
        in_frame_q <= !s_tlast_i;
        if (sof) active_q <= en_i;
      end

      // the frame is over once its last beat has been shown
      if (beat_valid_q && beat_q.last) hdr_valid_q <= 1'b0;

      if (take) begin
        cnt_q        <= (n == 8'hFF) ? 8'hFF : (n + 8'd1);
        nbytes_q     <= nbytes_d;
        st_q         <= st_d;
        beat_q.data  <= s_tdata_i;
        beat_q.keep  <= s_tkeep_i;
        beat_q.last  <= s_tlast_i;
        beat_q.err   <= s_tuser_i;
        beat_q.sof   <= sof;
        beat_idx_q   <= n;
        hdr_valid_q  <= done_d;
        hdr_stb_q    <= done_d && !done_base;
        is_ipv4_q    <= is_ipv4_d;
        is_udp_q     <= is_udp_d;
        ip_ok_q      <= ip_ok_d;
        l4_valid_q   <= ip_hdr;
        ulen_valid_q <= ip_hdr && (nbytes_d >= LEN_W'(l4_d) + LEN_W'(6));
        l4_q         <= l4_d;
        if (sof) ts_q <= cyc_i;
      end
    end
  end

  // ---- outputs ----
  logic [6:0]  l3_q;
  logic [16:0] ip_end;
  logic [16:0] udp_end;
  logic [5:0]  ihl_bytes;

  assign l3_q      = st_q.vlan ? 7'(L3_OFF_VLAN) : 7'(L3_OFF_PLAIN);
  assign ihl_bytes = {st_q.ihl, 2'b00};
  assign ip_end    = 17'(l3_q) + 17'(st_q.ip_len);
  assign udp_end   = 17'(ihl_bytes) + 17'(st_q.ulen);

  assign beat_valid_o = beat_valid_q;
  assign beat_o       = beat_q;
  assign beat_idx_o   = beat_idx_q;
  assign hdr_valid_o  = hdr_valid_q;
  assign hdr_stb_o    = hdr_stb_q;
  assign l4_valid_o   = l4_valid_q;
  assign ulen_valid_o = ulen_valid_q;
  assign ts_o         = ts_q;
  assign frame_stb_o  = beat_valid_q && beat_q.last;

  always_comb begin
    hdr_o               = '0;
    hdr_o.is_ipv4       = is_ipv4_q;
    hdr_o.is_udp        = is_udp_q;
    hdr_o.frag          = st_q.frag;
    hdr_o.vlan          = st_q.vlan;
    hdr_o.udp_csum_zero = (st_q.ucsum == 16'd0);
    hdr_o.l4_off        = l4_q;
    hdr_o.src_ip        = st_q.src_ip;
    hdr_o.dst_ip        = st_q.dst_ip;
    hdr_o.src_port      = st_q.sport;
    hdr_o.dst_port      = st_q.dport;
    hdr_o.udp_len       = st_q.ulen;
    // A flow can only be steered if the lengths agree and there is payload.
    hdr_o.steer_ok      = is_udp_q && (st_q.ulen > 16'd8) && (udp_end <= 17'(st_q.ip_len));
  end

  always_comb begin
    eof_o.len        = nbytes_q;
    eof_o.ip_csum_ok = ip_ok_q;
    eof_o.oversize   = nbytes_q > max_len_i;
    eof_o.len_err    = is_ipv4_q &&
                       ((ip_end > 17'(nbytes_q)) ||
                        (st_q.ip_len < 16'(ihl_bytes)) ||
                        (is_udp_q && ((st_q.ulen < 16'd8) || (udp_end > 17'(st_q.ip_len)))));
  end

`ifndef SYNTHESIS
  // Input contract: only the last beat of a frame may be partial, and no
  // beat is empty.
  a_keep_full : assert property (@(posedge clk) disable iff (!rst_n)
    (s_tvalid_i && !s_tlast_i) |-> (s_tkeep_i == '1))
    else $error("rx_parser: partial tkeep before tlast");

  a_keep_contig : assert property (@(posedge clk) disable iff (!rst_n)
    s_tvalid_i |-> (s_tkeep_i[0] && ((s_tkeep_i & (s_tkeep_i + 8'd1)) == 8'd0)))
    else $error("rx_parser: tkeep not contiguous from lane 0");

  a_always_ready : assert property (@(posedge clk) disable iff (!rst_n)
    s_tready_o)
    else $error("rx_parser: tready dropped");

  a_stb_once : assert property (@(posedge clk) disable iff (!rst_n)
    hdr_stb_o |-> hdr_valid_o)
    else $error("rx_parser: hdr_stb without hdr_valid");
`endif

endmodule : rx_parser
