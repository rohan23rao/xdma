// Latency histogram: eight bins, each twice as wide as the one before.
//
//   bin 0      value <  2**BASE
//   bin k      2**(BASE+k-1) <= value < 2**(BASE+k)
//   bin 7      everything from 2**(BASE+6) up
//
// Counters wrap; software reads them as differences.
//
// Critical path: value -> leading-one position -> counter enable.

module lat_hist #(
  parameter int unsigned BASE  = 4,
  parameter int unsigned VAL_W = 16,
  parameter int unsigned CNT_W = 32
) (
  input  logic                   clk,
  input  logic                   rst_n,
  input  logic                   stb_i,
  input  logic [VAL_W-1:0]       val_i,
  output logic [7:0][CNT_W-1:0]  bins_o
);

  logic [2:0]            bin;
  logic [7:0][CNT_W-1:0] bins_q;

  always_comb begin
    bin = 3'd0;
    for (int unsigned k = 1; k < 8; k++) begin
      if ((val_i >> (BASE + k - 1)) != '0) bin = 3'(k);
    end
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      bins_q <= '0;
    end else if (stb_i) begin
      bins_q[bin] <= bins_q[bin] + CNT_W'(1);
    end
  end

  assign bins_o = bins_q;

endmodule : lat_hist
