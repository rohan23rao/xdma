// Completion writer: one 16-byte entry per packet into the queue's
// completion ring.
//
// Entry, little endian:
//   [15:0]    pkt_len     frame length in bytes (before any truncation)
//   [31:16]   status      nic_pkg::ST_* bits
//   [47:32]   flow_id
//   [55:48]   queue
//   [63:56]   0
//   [95:64]   timestamp   cycle the frame's first beat arrived
//   [111:96]  cookie      flags[15:0] of the descriptor that was used
//   [126:112] 0
//   [127]     phase
//
// The phase bit is the inverse of the wrap bit of the head pointer: 1 on the
// first pass over the ring, 0 on the second, and so on. Software that knows
// which pass it is on can tell a new entry from an old one without reading
// the head. It is in the second beat, so the entry is complete when it flips.
//
// The caller asks for a completion only after every write response for the
// packet's data has come back (see dma_top). The entry itself goes out
// through dma_wr, which owns the AXI write channels, and the head moves when
// its own write response arrives. That is the point where software may see
// it.
//
// Latency: memory write latency + 4 cycles, request to head update.
// Critical path: head -> ring index mask -> 64-bit address add.

module cpl_wr
  import nic_pkg::*;
#(
  parameter int unsigned NUM_Q = nic_pkg::DEF_NUM_Q
) (
  input  logic                          clk,
  input  logic                          rst_n,

  input  logic [NUM_Q-1:0]              q_en_i,
  input  logic [NUM_Q-1:0][ADDR_W-1:0]  base_i,
  input  logic [NUM_Q-1:0][3:0]         size_i,     // log2 of the ring size
  input  logic [NUM_Q-1:0][PTR_W-1:0]   tail_i,     // entries software has consumed
  output logic [NUM_Q-1:0][PTR_W-1:0]   head_o,
  output logic [NUM_Q-1:0]              space_o,

  input  logic                          req_valid_i,
  output logic                          req_done_o, // one cycle: entry is in memory
  input  logic [QID_W-1:0]              req_q_i,
  input  logic [LEN_W-1:0]              req_len_i,
  input  logic [STATUS_W-1:0]           req_status_i,
  input  logic [FLOW_ID_W-1:0]          req_flow_id_i,
  input  logic [TS_W-1:0]               req_ts_i,
  input  logic [15:0]                   req_cookie_i,

  // to dma_wr
  output logic                          cpl_valid_o,
  input  logic                          cpl_ready_i,
  output logic [ADDR_W-1:0]             cpl_addr_o,
  output logic [127:0]                  cpl_data_o,
  input  logic                          cpl_b_stb_i
);

  localparam int unsigned QI_W = (NUM_Q > 1) ? $clog2(NUM_Q) : 1;

  typedef enum logic [1:0] {S_IDLE, S_SEND, S_WAITB} state_e;

  state_e                       state_q;
  logic [NUM_Q-1:0][PTR_W-1:0]  head_q;

  logic [QID_W-1:0]  q;
  logic [PTR_W-1:0]  idx_mask;
  logic [PTR_W-1:0]  ring_idx;
  logic              phase;

  assign q        = (32'(req_q_i) < NUM_Q) ? req_q_i : '0;
  assign idx_mask = PTR_W'((32'd1 << size_i[q]) - 32'd1);
  assign ring_idx = head_q[q] & idx_mask;
  assign phase    = !head_q[q][size_i[q]];

  for (genvar gq = 0; gq < int'(NUM_Q); gq++) begin : gen_space
    logic [PTR_W-1:0] used;
    assign used        = head_q[gq] - tail_i[gq];
    assign space_o[gq] = q_en_i[gq] && (32'(used) < (32'd1 << size_i[gq]));
  end

  assign head_o      = head_q;
  assign cpl_valid_o = (state_q == S_SEND);
  assign cpl_addr_o  = {base_i[q][ADDR_W-1:4], 4'd0} + {44'd0, ring_idx, 4'd0};
  assign req_done_o  = (state_q == S_WAITB) && cpl_b_stb_i;

  always_comb begin
    cpl_data_o          = '0;
    cpl_data_o[15:0]    = 16'(req_len_i);
    cpl_data_o[31:16]   = 16'(req_status_i);
    cpl_data_o[47:32]   = req_flow_id_i;
    cpl_data_o[55:48]   = 8'(req_q_i);
    cpl_data_o[95:64]   = req_ts_i;
    cpl_data_o[111:96]  = req_cookie_i;
    cpl_data_o[127]     = phase;
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_q <= S_IDLE;
      head_q  <= '0;
    end else begin
      for (int unsigned i = 0; i < NUM_Q; i++) begin
        if (!q_en_i[i]) head_q[i] <= '0;
      end

      unique case (state_q)
        S_IDLE:  if (req_valid_i) state_q <= S_SEND;
        S_SEND:  if (cpl_ready_i) state_q <= S_WAITB;
        S_WAITB: begin
          if (cpl_b_stb_i) begin
            head_q[q] <= head_q[q] + PTR_W'(1);
            state_q   <= S_IDLE;
          end
        end
        default: state_q <= S_IDLE;
      endcase
    end
  end

`ifndef SYNTHESIS
  // The request holds still until the entry is in memory.
  a_req_held : assert property (@(posedge clk) disable iff (!rst_n)
    (state_q != S_IDLE && !req_done_o) |=> (req_valid_i && $stable(req_q_i)))
    else $error("cpl_wr: request withdrawn before its completion was written");

  a_space : assert property (@(posedge clk) disable iff (!rst_n)
    (state_q == S_SEND) |-> space_o[QI_W'(q)])
    else $error("cpl_wr: completion written into a full ring");
`endif

endmodule : cpl_wr
