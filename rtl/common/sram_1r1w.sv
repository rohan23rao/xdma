// Behavioral two-port (1R1W) SRAM. Used for the packet buffer.
//
// Port contract:
//   - one write port and one read port on the same clock
//   - read latency is one cycle: rdata_o is valid the cycle after re_i
//   - rdata_o holds its previous value while re_i is low
//   - reading the address that is being written in the same cycle returns
//     an undefined word; the controller never does it, and the model
//     returns X so a simulation that does it fails
//
// Two ports because the packet buffer's write side cannot wait and its read
// side should not have to. A two-port macro costs more area per bit than a
// single-port one.

module sram_1r1w #(
  parameter  int unsigned WIDTH = 32,
  parameter  int unsigned DEPTH = 64,
  localparam int unsigned ADDR_BITS = (DEPTH > 1) ? $clog2(DEPTH) : 1
) (
  input  logic                    clk,
  input  logic                    we_i,
  input  logic [ADDR_BITS-1:0]    waddr_i,
  input  logic [WIDTH-1:0]        wdata_i,
  input  logic                    re_i,
  input  logic [ADDR_BITS-1:0]    raddr_i,
  output logic [WIDTH-1:0]        rdata_o
);

  logic [WIDTH-1:0] mem_q [DEPTH];
  logic [WIDTH-1:0] rdata_q;

  always_ff @(posedge clk) begin // no-reset: SRAM contents are undefined until written; a real macro has no reset port
    if (we_i) mem_q[waddr_i] <= wdata_i;
    if (re_i) begin
`ifndef SYNTHESIS
      rdata_q <= (we_i && (waddr_i == raddr_i)) ? 'x : mem_q[raddr_i];
`else
      rdata_q <= mem_q[raddr_i];
`endif
    end
  end

  assign rdata_o = rdata_q;

endmodule : sram_1r1w
