// Descriptor fetch: reads one 16-byte descriptor from a queue's ring.
//
// A descriptor is two beats of one AXI read. The ring is
// base + 16 * (head mod size); pointers are free-running 16-bit counters, so
// head == tail means empty and no slot is wasted. The hardware head moves
// when the read is issued.
//
// One descriptor at a time, and only when a packet asks for it: every
// packet pays a full memory round trip before its first data beat.
//
// Latency: memory read latency + 4 cycles, request to descriptor.
// Critical path: head -> ring index mask -> 64-bit address add -> AR register.

module desc_fetch
  import nic_pkg::*;
#(
  parameter int unsigned NUM_Q = nic_pkg::DEF_NUM_Q
) (
  input  logic                          clk,
  input  logic                          rst_n,

  input  logic [NUM_Q-1:0]              q_en_i,
  input  logic [NUM_Q-1:0][ADDR_W-1:0]  base_i,
  input  logic [NUM_Q-1:0][3:0]         size_i,     // log2 of the ring size
  input  logic [NUM_Q-1:0][PTR_W-1:0]   tail_i,
  output logic [NUM_Q-1:0][PTR_W-1:0]   head_o,
  output logic [NUM_Q-1:0]              avail_o,

  input  logic                          req_valid_i,
  output logic                          req_ready_o,
  input  logic [QID_W-1:0]              req_q_i,

  output logic                          desc_valid_o,
  input  logic                          desc_ready_i,
  output desc_t                         desc_o,

  output logic                          arvalid_o,
  input  logic                          arready_i,
  output logic [ADDR_W-1:0]             araddr_o,
  output logic [7:0]                    arlen_o,
  input  logic                          rvalid_i,
  output logic                          rready_o,
  input  logic [DATA_W-1:0]             rdata_i,
  input  logic [1:0]                    rresp_i,
  input  logic                          rlast_i,

  output logic                          rd_beat_stb_o,
  output logic                          rd_err_stb_o
);

  localparam int unsigned QI_W = (NUM_Q > 1) ? $clog2(NUM_Q) : 1;

  typedef enum logic [2:0] {S_IDLE, S_AR, S_R0, S_R1, S_OUT} state_e;

  state_e                         state_q;
  logic [NUM_Q-1:0][PTR_W-1:0]    head_q;
  desc_t                          desc_q;
  logic [ADDR_W-1:0]              araddr_q;

  logic [QID_W-1:0]  q;
  logic [PTR_W-1:0]  idx_mask;
  logic [PTR_W-1:0]  ring_idx;
  logic [ADDR_W-1:0] entry_addr;

  // A queue index outside the build is treated as queue 0; the caller does
  // not ask for one.
  assign q          = (32'(req_q_i) < NUM_Q) ? req_q_i : '0;
  assign idx_mask   = PTR_W'((32'd1 << size_i[q]) - 32'd1);
  assign ring_idx   = head_q[q] & idx_mask;
  assign entry_addr = {base_i[q][ADDR_W-1:4], 4'd0} + {44'd0, ring_idx, 4'd0};

  for (genvar gq = 0; gq < int'(NUM_Q); gq++) begin : gen_avail
    assign avail_o[gq] = q_en_i[gq] && (tail_i[gq] != head_q[gq]);
  end

  assign head_o       = head_q;
  assign req_ready_o  = (state_q == S_IDLE) && avail_o[QI_W'(q)];
  assign desc_valid_o = (state_q == S_OUT);
  assign desc_o       = desc_q;

  assign arvalid_o = (state_q == S_AR);
  assign araddr_o  = araddr_q;
  assign arlen_o   = 8'd1;
  assign rready_o  = (state_q == S_R0) || (state_q == S_R1);

  assign rd_beat_stb_o = rvalid_i && rready_o;
  assign rd_err_stb_o  = rvalid_i && rready_o && (rresp_i != 2'b00);

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_q  <= S_IDLE;
      head_q   <= '0;
      desc_q   <= '0;
      araddr_q <= '0;
    end else begin
      // a disabled queue starts over from slot 0 when it is enabled again
      for (int unsigned i = 0; i < NUM_Q; i++) begin
        if (!q_en_i[i]) head_q[i] <= '0;
      end

      unique case (state_q)
        S_IDLE: begin
          if (req_valid_i && req_ready_o) begin
            araddr_q  <= entry_addr;
            head_q[q] <= head_q[q] + PTR_W'(1);
            state_q   <= S_AR;
          end
        end
        S_AR: begin
          if (arready_i) state_q <= S_R0;
        end
        S_R0: begin
          if (rvalid_i) begin
            desc_q.buf_addr <= rdata_i;
            state_q         <= S_R1;
          end
        end
        S_R1: begin
          if (rvalid_i) begin
            desc_q.buf_len <= rdata_i[31:0];
            desc_q.flags   <= rdata_i[63:32];
            state_q        <= S_OUT;
          end
        end
        S_OUT: begin
          if (desc_ready_i) state_q <= S_IDLE;
        end
        default: state_q <= S_IDLE;
      endcase
    end
  end

`ifndef SYNTHESIS
  a_rlast : assert property (@(posedge clk) disable iff (!rst_n)
    (rvalid_i && rready_o) |-> (rlast_i == (state_q == S_R1)))
    else $error("desc_fetch: RLAST not on the second beat");

  a_ar_stable : assert property (@(posedge clk) disable iff (!rst_n)
    (arvalid_o && !arready_i) |=> (arvalid_o && $stable(araddr_o)))
    else $error("desc_fetch: AR changed while waiting for ARREADY");

  a_no_4k : assert property (@(posedge clk) disable iff (!rst_n)
    arvalid_o |-> (araddr_o[11:0] <= 12'hFF0))
    else $error("desc_fetch: descriptor read crosses 4 KB");
`endif

endmodule : desc_fetch
