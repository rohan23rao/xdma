// Synthesis stand-in for rtl/common/sram_1r1w.sv: same name, parameters and
// ports, no body, so every array stays a black box in the netlist.
//
// As flops the packet buffer (2048 x 65 bits) would swamp the logic in the
// area report. Array area and access time belong to a memory compiler; the
// flow gives the black box an assumed clock-to-output and setup time (see
// syn/blackbox_lib.py). The flow has an option to synthesize the arrays as
// flops instead.
//
// Not read by the simulation flow, which uses rtl/common/sram_1r1w.sv.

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
  // empty: black box
endmodule : sram_1r1w
