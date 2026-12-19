// Descriptor fetch: reads descriptors ahead of the packets that need them.
//
// Each queue has a small FIFO of descriptors. Whenever a queue's ring holds
// descriptors the hardware has not read and its FIFO has room, one AXI read
// burst brings in as many as fit: up to MAX_FETCH, not past the end of the
// ring, not across a 4 KB boundary. One burst is in flight at a time; the
// queues take turns.
//
// A descriptor ring entry is at base + 16 * (head mod size). Pointers are
// free-running 16-bit counters, so head == tail means empty and no slot is
// wasted. The hardware head moves when the read is issued, so it counts
// descriptors read, not descriptors used.
//
// The buffer length is kept as LEN_W + 1 bits, saturating. No frame is
// longer than 2**LEN_W - 1 bytes, so a larger buffer never truncates and
// its exact size does not matter.
//
// Disabling a queue empties its FIFO, resets its head and throws away the
// rest of a burst that is in flight for it.
//
// The burst a queue would issue next (address and length) is worked out
// one cycle and registered; the queue is picked from those registers in the
// next. A plan is only used if the cycle it was made in was idle, so it has
// seen every descriptor of the burst before. What can change after that
// only makes the plan too small: software posts more, or a packet takes a
// descriptor out of the FIFO.
//
// Latency: memory read latency + 3 cycles + 2 per descriptor, off the packet
// path as long as the FIFO is not empty.
// Critical path: head -> ring index mask -> min of four -> plan register.

module desc_fetch
  import nic_pkg::*;
#(
  parameter int unsigned NUM_Q      = nic_pkg::DEF_NUM_Q,
  parameter int unsigned FIFO_DEPTH = nic_pkg::DEF_DESC_FIFO_DEPTH,
  parameter int unsigned MAX_FETCH  = 8
) (
  input  logic                          clk,
  input  logic                          rst_n,

  input  logic [NUM_Q-1:0]              q_en_i,
  input  logic [NUM_Q-1:0][ADDR_W-1:0]  base_i,
  input  logic [NUM_Q-1:0][3:0]         size_i,     // log2 of the ring size
  input  logic [NUM_Q-1:0][PTR_W-1:0]   tail_i,     // descriptors software has posted
  output logic [NUM_Q-1:0][PTR_W-1:0]   head_o,     // descriptors read from the ring

  // one descriptor per queue, first word fall through
  output logic [NUM_Q-1:0]              valid_o,
  output logic [NUM_Q-1:0]              none_o,     // nothing here, in the ring or on the way
  output dq_t  [NUM_Q-1:0]              desc_o,
  input  logic [NUM_Q-1:0]              pop_i,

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

  localparam int unsigned QI_W  = (NUM_Q > 1) ? $clog2(NUM_Q) : 1;
  localparam int unsigned FP_W  = $clog2(FIFO_DEPTH);
  localparam int unsigned FC_W  = $clog2(FIFO_DEPTH + 1);
  localparam int unsigned K_W   = $clog2(MAX_FETCH + 1);

  typedef enum logic [1:0] {S_IDLE, S_AR, S_R} state_e;

  state_e                         state_q;
  logic [NUM_Q-1:0][PTR_W-1:0]    head_q;
  logic [QI_W-1:0]                rr_q;        // queue looked at first
  logic [QI_W-1:0]                fq_q;        // queue of the burst in flight
  logic [K_W:0]                   beats_q;     // beats of it still to come
  logic                           kill_q;      // its queue was disabled meanwhile
  logic [ADDR_W-1:0]              araddr_q;
  logic [7:0]                     arlen_q;
  logic [DATA_W-1:0]              addr_beat_q; // first beat of a descriptor

  // ---- per-queue FIFOs, one storage array ----
  logic [$bits(dq_t)-1:0]         mem_q [NUM_Q * FIFO_DEPTH];
  logic [NUM_Q-1:0][FP_W-1:0]     wr_ptr_q;
  logic [NUM_Q-1:0][FP_W-1:0]     rd_ptr_q;
  logic [NUM_Q-1:0][FC_W-1:0]     count_q;

  // ---- pick a queue and a burst length ----
  logic [NUM_Q-1:0][K_W-1:0]      k_c;
  logic [NUM_Q-1:0][ADDR_W-1:0]   addr_c;
  logic [NUM_Q-1:0]               want;
  logic [NUM_Q-1:0][K_W-1:0]      plan_k_q;
  logic [NUM_Q-1:0][ADDR_W-1:0]   plan_addr_q;
  logic [NUM_Q-1:0]               plan_ok_q;    // made in an idle cycle, queue enabled

  for (genvar gq = 0; gq < int'(NUM_Q); gq++) begin : gen_q
    logic [PTR_W-1:0] idx_mask;
    logic [PTR_W-1:0] ring_idx;
    logic [PTR_W-1:0] in_ring;
    logic [PTR_W:0]   to_end;
    logic [8:0]       to_4k;
    logic [FC_W-1:0]  room;
    logic [PTR_W:0]   k;

    assign idx_mask   = PTR_W'((32'd1 << size_i[gq]) - 32'd1);
    assign ring_idx   = head_q[gq] & idx_mask;
    assign in_ring    = tail_i[gq] - head_q[gq];
    assign to_end     = {1'b0, idx_mask} + (PTR_W + 1)'(1) - {1'b0, ring_idx};
    assign addr_c[gq] = {base_i[gq][ADDR_W-1:4], 4'd0} + {44'd0, ring_idx, 4'd0};
    assign to_4k      = 9'd256 - {1'b0, addr_c[gq][11:4]};
    assign room       = FC_W'(FIFO_DEPTH) - count_q[gq];

    always_comb begin
      k = (PTR_W + 1)'(MAX_FETCH);
      if ({1'b0, in_ring} < k)          k = {1'b0, in_ring};
      if (to_end < k)                   k = to_end;
      if ((PTR_W + 1)'(to_4k) < k)      k = (PTR_W + 1)'(to_4k);
      if ((PTR_W + 1)'(room) < k)       k = (PTR_W + 1)'(room);
    end

    assign k_c[gq]  = k[K_W-1:0];
    assign want[gq] = q_en_i[gq] && plan_ok_q[gq] && (plan_k_q[gq] != '0);

    assign valid_o[gq] = (count_q[gq] != '0);
    assign desc_o[gq]  = dq_t'(mem_q[gq * FIFO_DEPTH + 32'(rd_ptr_q[gq])]);
    assign none_o[gq]  = !valid_o[gq] && (in_ring == '0) &&
                         !((state_q != S_IDLE) && (32'(fq_q) == gq) && !kill_q);
  end

  logic             pick_valid;
  logic [QI_W-1:0]  pick;

  always_comb begin
    pick_valid = 1'b0;
    pick       = rr_q;
    for (int unsigned i = 0; i < NUM_Q; i++) begin
      logic [QI_W:0] c;
      c = (QI_W + 1)'(rr_q) + (QI_W + 1)'(i);
      if (32'(c) >= NUM_Q) c = c - (QI_W + 1)'(NUM_Q);
      if (!pick_valid && want[c[QI_W-1:0]]) begin
        pick_valid = 1'b1;
        pick       = c[QI_W-1:0];
      end
    end
  end

  // ---- AXI read ----
  logic r_fire;
  logic push;
  dq_t  push_data;

  assign head_o    = head_q;
  assign arvalid_o = (state_q == S_AR);
  assign araddr_o  = araddr_q;
  assign arlen_o   = arlen_q;
  assign rready_o  = (state_q == S_R);
  assign r_fire    = rvalid_i && rready_o;

  assign rd_beat_stb_o = r_fire;
  assign rd_err_stb_o  = r_fire && (rresp_i != 2'b00);

  // a descriptor is two beats: address, then length and flags
  assign push               = r_fire && beats_q[0] && !kill_q && q_en_i[fq_q];
  assign push_data.buf_addr = addr_beat_q;
  assign push_data.buf_len  = (rdata_i[31:LEN_W+1] != '0) ? {1'b1, {LEN_W{1'b0}}}
                                                         : rdata_i[LEN_W:0];
  assign push_data.cookie   = rdata_i[47:32];

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_q     <= S_IDLE;
      head_q      <= '0;
      rr_q        <= '0;
      fq_q        <= '0;
      beats_q     <= '0;
      kill_q      <= 1'b0;
      araddr_q    <= '0;
      arlen_q     <= '0;
      addr_beat_q <= '0;
      wr_ptr_q    <= '0;
      rd_ptr_q    <= '0;
      count_q     <= '0;
      plan_k_q    <= '0;
      plan_addr_q <= '0;
      plan_ok_q   <= '0;
    end else begin
      unique case (state_q)
        S_IDLE: begin
          kill_q <= 1'b0;
          if (pick_valid) begin
            fq_q         <= pick;
            araddr_q     <= plan_addr_q[pick];
            arlen_q      <= 8'({plan_k_q[pick], 1'b0}) - 8'd1;
            beats_q      <= {plan_k_q[pick], 1'b0};
            head_q[pick] <= head_q[pick] + PTR_W'(plan_k_q[pick]);
            rr_q         <= (32'(pick) == NUM_Q - 1) ? '0 : QI_W'(32'(pick) + 1);
            state_q      <= S_AR;
          end
        end
        S_AR: begin
          if (arready_i) state_q <= S_R;
        end
        S_R: begin
          if (r_fire) begin
            addr_beat_q <= rdata_i;
            beats_q     <= beats_q - (K_W + 1)'(1);
            if (beats_q == (K_W + 1)'(1)) state_q <= S_IDLE;
          end
        end
        default: state_q <= S_IDLE;
      endcase

      if ((state_q != S_IDLE) && !q_en_i[fq_q]) kill_q <= 1'b1;

      for (int unsigned i = 0; i < NUM_Q; i++) begin
        plan_k_q[i]    <= k_c[i];
        plan_addr_q[i] <= addr_c[i];
        plan_ok_q[i]   <= q_en_i[i] && (state_q == S_IDLE) && !pick_valid;
        if (push && (32'(fq_q) == i)) wr_ptr_q[i] <= wr_ptr_q[i] + FP_W'(1);
        if (pop_i[i] && valid_o[i]) rd_ptr_q[i] <= rd_ptr_q[i] + FP_W'(1);
        unique case ({push && (32'(fq_q) == i), pop_i[i] && valid_o[i]})
          2'b10:   count_q[i] <= count_q[i] + FC_W'(1);
          2'b01:   count_q[i] <= count_q[i] - FC_W'(1);
          default: count_q[i] <= count_q[i];
        endcase
        // a disabled queue starts over from slot 0 when it is enabled again
        if (!q_en_i[i]) begin
          head_q[i]   <= '0;
          wr_ptr_q[i] <= '0;
          rd_ptr_q[i] <= '0;
          count_q[i]  <= '0;
        end
      end
    end
  end

  // The storage has no reset, and so it is not in the block above: an
  // array written in a block with an asynchronous reset gets the reset net
  // as a data input to every write enable.
  always_ff @(posedge clk) begin // no-reset: entries are only read after they are written
    for (int unsigned i = 0; i < NUM_Q; i++) begin
      if (push && (32'(fq_q) == i)) mem_q[i * FIFO_DEPTH + 32'(wr_ptr_q[i])] <= push_data;
    end
  end

`ifndef SYNTHESIS
  a_rlast : assert property (@(posedge clk) disable iff (!rst_n)
    r_fire |-> (rlast_i == (beats_q == (K_W + 1)'(1))))
    else $error("desc_fetch: RLAST not on the last beat of the burst");

  a_ar_stable : assert property (@(posedge clk) disable iff (!rst_n)
    (arvalid_o && !arready_i) |=> (arvalid_o && $stable(araddr_o) && $stable(arlen_o)))
    else $error("desc_fetch: AR changed while waiting for ARREADY");

  a_no_4k : assert property (@(posedge clk) disable iff (!rst_n)
    arvalid_o |-> ((13'(araddr_o[11:0]) + {2'd0, arlen_o, 3'd0}) < 13'd4096))
    else $error("desc_fetch: read burst crosses a 4 KB boundary");

  for (genvar gq = 0; gq < int'(NUM_Q); gq++) begin : gen_sva
    a_no_overflow : assert property (@(posedge clk) disable iff (!rst_n)
      (push && (32'(fq_q) == gq)) |-> (count_q[gq] != FC_W'(FIFO_DEPTH)))
      else $error("desc_fetch: descriptor FIFO overflow");

    // never read past what software posted
    a_head_le_tail : assert property (@(posedge clk) disable iff (!rst_n)
      q_en_i[gq] |-> (32'(PTR_W'(tail_i[gq] - head_q[gq])) <= (32'd1 << size_i[gq])))
      else $error("desc_fetch: head passed the tail");
  end
`endif

endmodule : desc_fetch
