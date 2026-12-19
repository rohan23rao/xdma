// UDP checksum over the pseudo-header, the UDP header and the payload.
//
// Sits beside the parser's output stream. Every beat adds its four 16-bit
// words to a running ones' complement sum; bytes before the UDP header and
// after the UDP length (Ethernet padding) are masked out. The pseudo-header
// is added when the frame ends, and the sum of everything must be 0xFFFF.
//
// A UDP checksum field of zero means the sender did not compute one. That
// is the parser's udp_csum_zero; this module still reports the sum, and the
// top level ignores it.
//
// The sum is kept in carry-save form with the carry wrapped around (see
// nic_pkg), so a beat goes through three compressors and no adder, and the
// final test is a bitwise compare.
//
// Latency: the verdict is registered and lines up with the frame's last
// beat one stage after the parser (the stage flow_steer drives).
// Critical path: byte counts -> byte mask -> seven compressors (the beat,
// then the pseudo-header) -> compare.

module rx_csum
  import nic_pkg::*;
(
  input  logic        clk,
  input  logic        rst_n,

  input  logic        beat_valid_i,
  input  beat_t       beat_i,
  input  logic [7:0]  beat_idx_i,
  input  hdr_t        hdr_i,
  input  logic        l4_valid_i,
  input  logic        ulen_valid_i,

  output logic        csum_valid_o,   // one cycle, with the last beat a stage later
  output logic        udp_csum_ok_o
);

  oc_cs_t      acc_q;          // running sum, carry-save
  logic        in_udp_q;       // the first UDP beat has gone by
  logic        rem_valid_q;
  logic [15:0] rem_q;          // UDP bytes still to come
  logic [3:0]  early_q;        // bytes summed before the length was known

  logic        first;
  logic        active;
  logic [2:0]  lo;
  logic [15:0] rem_c;
  logic        rem_known;
  logic [3:0]  nkeep;
  logic [3:0]  cand;
  logic [3:0]  used;
  logic [7:0]  mask;

  assign first  = l4_valid_i && !in_udp_q && !beat_i.sof &&
                  (beat_idx_i == {4'd0, hdr_i.l4_off[6:3]});
  assign active = !beat_i.sof && (in_udp_q || first);
  assign lo     = first ? hdr_i.l4_off[2:0] : 3'd0;
  assign nkeep  = keep_count(beat_i.keep);

  // Remaining UDP bytes before this beat. Up to the beat that carries the
  // length field every byte from L4 on is part of the 8-byte UDP header, so
  // nothing has to be cut off before the length is known.
  assign rem_known = rem_valid_q || ulen_valid_i;
  assign rem_c     = rem_valid_q ? rem_q : (hdr_i.udp_len - 16'(early_q));

  // bytes of this beat that belong to the datagram: lanes lo .. lo+used-1
  assign cand = (nkeep > {1'b0, lo}) ? (nkeep - {1'b0, lo}) : 4'd0;
  assign used = !active                              ? 4'd0 :
                (rem_known && (rem_c < 16'(cand)))   ? rem_c[3:0] : cand;

  always_comb begin
    for (int unsigned i = 0; i < KEEP_W; i++) begin
      mask[i] = (4'(i) >= {1'b0, lo}) && (4'(i) < ({1'b0, lo} + used));
    end
  end

  logic [15:0] w [4];
  oc_cs_t      acc_base;
  oc_cs_t      acc_d;
  oc_cs_t      total;
  logic        complete;

  always_comb begin
    for (int unsigned j = 0; j < 4; j++) begin
      w[j] = {mask[2 * j]     ? beat_i.data[16 * j +: 8]     : 8'd0,
              mask[2 * j + 1] ? beat_i.data[16 * j + 8 +: 8] : 8'd0};
    end
  end

  assign acc_base = beat_i.sof ? '0 : acc_q;
  assign acc_d    = oc_csa6(acc_base.s, acc_base.c, w[0], w[1], w[2], w[3]);

  // pseudo-header: source and destination address, protocol, UDP length
  assign total = oc_csa8(acc_d.s, acc_d.c,
                         hdr_i.src_ip[31:16], hdr_i.src_ip[15:0],
                         hdr_i.dst_ip[31:16], hdr_i.dst_ip[15:0],
                         16'(PROTO_UDP), hdr_i.udp_len);

  // every byte the length field promised has been summed
  assign complete = rem_known && (rem_c == 16'(used));

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      acc_q         <= '0;
      in_udp_q      <= 1'b0;
      rem_valid_q   <= 1'b0;
      rem_q         <= '0;
      early_q       <= '0;
      csum_valid_o  <= 1'b0;
      udp_csum_ok_o <= 1'b0;
    end else begin
      csum_valid_o <= beat_valid_i && beat_i.last;
      if (beat_valid_i) begin
        acc_q         <= acc_d;
        udp_csum_ok_o <= complete && oc_cs_ok(total);
        if (beat_i.last) begin
          in_udp_q    <= 1'b0;
          rem_valid_q <= 1'b0;
          early_q     <= '0;
        end else begin
          in_udp_q <= active;
          if (rem_known) begin
            rem_valid_q <= active;
            rem_q       <= rem_c - 16'(used);
          end else begin
            early_q <= (beat_i.sof ? 4'd0 : early_q) + used;
          end
        end
      end
    end
  end

`ifndef SYNTHESIS
  // Bytes summed before the length arrives are all inside the UDP header.
  a_early_in_header : assert property (@(posedge clk) disable iff (!rst_n)
    (beat_valid_i && active && !rem_known) |-> ((early_q + used) <= 4'd6))
    else $error("rx_csum: summed past the length field before it was known");
`endif

endmodule : rx_csum
