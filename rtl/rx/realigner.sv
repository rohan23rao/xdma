// Byte realigner: packs a run of bytes that starts at any lane of its first
// beat into a stream that starts at lane 0.
//
// The UDP payload starts wherever the headers end. The first beat is
// shifted down by its start lane; what does not fill an output beat waits in
// a residue register of up to seven bytes and is joined with the front of
// the next beat. A second shifter places the incoming bytes behind the
// residue.
//
// Input contract: in_cnt_i valid bytes per beat, starting at lane in_off_i
// on the first beat and at lane 0 after it. Only the last beat may carry
// fewer bytes than it has lanes for. When the last beat leaves bytes in the
// residue they go out one cycle later, so the cycle after such a beat has
// no input.
//
// Latency: 1 cycle; the flush beat, if any, 1 more.
// Throughput: one beat per cycle. There is no backpressure.
// Critical path: in_off_i -> first-beat shifter -> residue shifter -> output
// register.

module realigner (
  input  logic         clk,
  input  logic         rst_n,

  input  logic         in_valid_i,
  input  logic [63:0]  in_data_i,
  input  logic         in_first_i,
  input  logic         in_last_i,
  input  logic [2:0]   in_off_i,
  input  logic [3:0]   in_cnt_i,

  output logic         out_valid_o,
  output logic [63:0]  out_data_o,
  output logic [7:0]   out_keep_o,
  output logic         out_first_o,
  output logic         out_last_o
);

  logic [55:0] res_q;
  logic [2:0]  rc_q;
  logic        flush_q;
  logic        started_q;   // an output beat of this packet has been produced

  function automatic logic [7:0] keep_of(input logic [3:0] nbytes);
    logic [7:0] k;
    for (int unsigned i = 0; i < 8; i++) k[i] = (4'(i) < nbytes);
    return k;
  endfunction

  logic [63:0]  shifted;
  logic [63:0]  bytes;
  logic [2:0]   rc;
  logic [119:0] joined;
  logic [4:0]   tot;
  logic [63:0]  byte_mask;

  always_comb begin
    shifted = in_first_i ? (in_data_i >> {in_off_i, 3'b000}) : in_data_i;
    for (int unsigned i = 0; i < 8; i++) begin
      byte_mask[i * 8 +: 8] = {8{4'(i) < in_cnt_i}};
    end
    bytes  = shifted & byte_mask;
    rc     = in_first_i ? 3'd0 : rc_q;
    joined = {64'd0, (in_first_i ? 56'd0 : res_q)} | ({56'd0, bytes} << {rc, 3'b000});
    tot    = {2'b00, rc} + {1'b0, in_cnt_i};
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      res_q       <= '0;
      rc_q        <= '0;
      flush_q     <= 1'b0;
      started_q   <= 1'b0;
      out_valid_o <= 1'b0;
      out_data_o  <= '0;
      out_keep_o  <= '0;
      out_first_o <= 1'b0;
      out_last_o  <= 1'b0;
    end else begin
      out_valid_o <= 1'b0;
      out_first_o <= 1'b0;
      out_last_o  <= 1'b0;

      if (flush_q) begin
        out_valid_o <= 1'b1;
        out_data_o  <= {8'd0, res_q};
        out_keep_o  <= keep_of({1'b0, rc_q});
        out_first_o <= !started_q;
        out_last_o  <= 1'b1;
        flush_q     <= 1'b0;
        started_q   <= 1'b0;
        res_q       <= '0;
        rc_q        <= '0;
      end else if (in_valid_i) begin
        if (tot >= 5'd8) begin
          out_valid_o <= 1'b1;
          out_data_o  <= joined[63:0];
          out_keep_o  <= 8'hFF;
          out_first_o <= in_first_i || !started_q;
          out_last_o  <= in_last_i && (tot == 5'd8);
          res_q       <= joined[119:64];
          rc_q        <= 3'(tot - 5'd8);
          flush_q     <= in_last_i && (tot != 5'd8);
          started_q   <= !(in_last_i && (tot == 5'd8));
        end else if (in_last_i) begin
          out_valid_o <= 1'b1;
          out_data_o  <= joined[63:0];
          out_keep_o  <= keep_of(tot[3:0]);
          out_first_o <= in_first_i || !started_q;
          out_last_o  <= 1'b1;
          started_q   <= 1'b0;
          res_q       <= '0;
          rc_q        <= '0;
        end else begin
          if (in_first_i) started_q <= 1'b0;
          res_q <= joined[55:0];
          rc_q  <= tot[2:0];
        end
      end
    end
  end

`ifndef SYNTHESIS
  // Byte conservation: what goes in between a first and a last comes out.
  int unsigned in_bytes_q;
  int unsigned out_bytes_q;
  logic [3:0]  out_cnt;

  always_comb begin
    out_cnt = 4'd0;
    for (int unsigned i = 0; i < 8; i++) out_cnt = out_cnt + {3'd0, out_keep_o[i]};
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      in_bytes_q  <= 0;
      out_bytes_q <= 0;
    end else begin
      if (in_valid_i) begin
        in_bytes_q <= (in_first_i ? 0 : in_bytes_q) + 32'(in_cnt_i);
      end
      if (out_valid_o) begin
        out_bytes_q <= out_last_o ? 0 : (out_bytes_q + 32'(out_cnt));
      end
    end
  end

  a_conserve : assert property (@(posedge clk) disable iff (!rst_n)
    (out_valid_o && out_last_o) |-> ((out_bytes_q + 32'(out_cnt)) == in_bytes_q))
    else $error("realigner: %0d bytes in, %0d out", in_bytes_q, out_bytes_q + 32'(out_cnt));

  a_no_input_in_flush : assert property (@(posedge clk) disable iff (!rst_n)
    !(flush_q && in_valid_i))
    else $error("realigner: input during the flush cycle");

  a_cnt_range : assert property (@(posedge clk) disable iff (!rst_n)
    in_valid_i |-> ((in_cnt_i != 4'd0) &&
                    (in_cnt_i <= (in_first_i ? (4'd8 - {1'b0, in_off_i}) : 4'd8))))
    else $error("realigner: in_cnt_i out of range");

  a_partial_only_last : assert property (@(posedge clk) disable iff (!rst_n)
    (in_valid_i && !in_last_i) |->
      (in_cnt_i == (in_first_i ? (4'd8 - {1'b0, in_off_i}) : 4'd8)))
    else $error("realigner: partial beat before the last");
`endif

endmodule : realigner
