// Completion ring writer.
//
// A 16-byte entry at base + 16 * (head mod size):
//
//   [15:0]    pkt_len     frame length in bytes (before any truncation)
//   [31:16]   status      nic_pkg ST_* bits
//   [47:32]   flow_id
//   [55:48]   queue
//   [63:56]   0
//   [95:64]   timestamp   cycle counter at the frame's first beat
//   [111:96]  cookie      flags[15:0] of the descriptor that was used
//   [126:112] 0
//   [127]     phase
//
// The phase bit is the inverse of the wrap bit of the head pointer: 1 on the
// first pass over the ring, 0 on the second, and so on. Software looks at
// the entry after the last one it consumed and takes it when the phase bit
// has the value expected for that pass. It never needs to read the hardware
// head.
//
// Packets arrive here as records, in order, when their last data beat has
// been taken from the packet buffer. A record waits at the head of the
// queue until the write engine has seen the response for the packet's last
// data burst. Only then is its completion entry issued: software reads the
// buffer as soon as it sees the entry, and on AXI the only proof that a
// write has landed is its B response. Data bursts share one AXI ID, so their
// responses come back in order and "the last one is back" covers all of
// them.
//
// Three pointers per queue:
//
//   alloc  slots promised to packets that have started
//   wr     entries handed to the write engine
//   head   entries whose own write response is back; what software and the
//          interrupt logic see
//
// The record at the head of the queue is moved into a register together
// with the address of its slot before it is offered to the write engine.
// The slot address of each queue is kept in a register and stepped by 16,
// or back to the base at the end of the ring, so no address is computed on
// the way out.
//
// The write engine may put several entries of a queue into one burst. Its
// response then names the queue and the number of entries, and they are
// retired here one per cycle. Entries of different queues can be answered
// in any order, so each queue has its own list of entries in flight.
//
// Latency: memory write latency + 5 cycles from the last data response to
// the head update, one more cycle per further entry in the same burst.
// Critical path: record FIFO read -> queue select -> slot address mux ->
// entry register.

module cpl_wr
  import nic_pkg::*;
#(
  parameter int unsigned NUM_Q = nic_pkg::DEF_NUM_Q,
  localparam int unsigned QI_W = (NUM_Q > 1) ? $clog2(NUM_Q) : 1
) (
  input  logic                          clk,
  input  logic                          rst_n,

  input  logic [NUM_Q-1:0]              q_en_i,
  input  logic [NUM_Q-1:0][ADDR_W-1:0]  base_i,
  input  logic [NUM_Q-1:0][3:0]         size_i,     // log2 of the ring size
  input  logic [NUM_Q-1:0][PTR_W-1:0]   tail_i,     // entries software has consumed
  output logic [NUM_Q-1:0][PTR_W-1:0]   head_o,
  output logic [NUM_Q-1:0]              space_o,    // a slot can be promised

  // a packet starts: promise it a slot
  input  logic                          alloc_stb_i,
  input  logic [QID_W-1:0]              alloc_q_i,

  // a packet's data has all been queued
  input  logic                          rec_valid_i,
  output logic                          rec_ready_o,
  input  rec_t                          rec_i,
  output logic                          rec_room_o, // room for one more record

  input  logic [SEQ_W-1:0]              acked_i,    // data bursts answered

  // to dma_wr
  output logic                          cpl_valid_o,
  input  logic                          cpl_ready_i,
  output logic [ADDR_W-1:0]             cpl_addr_o,
  output logic [QI_W-1:0]               cpl_q_o,
  output logic [127:0]                  cpl_data_o,
  input  logic                          cpl_b_stb_i,
  input  logic [QI_W-1:0]               cpl_b_q_i,    // queue of the answered burst
  input  logic [3:0]                    cpl_b_cnt_i,  // entries it covers

  // the entry is in memory
  output logic [NUM_Q-1:0]              done_stb_o,
  output logic                          done_o,       // any queue
  output logic [LEN_W-1:0]              done_len_o,
  output logic [TS_W-1:0]               done_ts_o,
  output logic                          done_trunc_o
);

  typedef struct packed {
    logic                 trunc;
    logic [LEN_W-1:0]     len;
    logic [TS_W-1:0]      ts;
  } ret_t;

  logic [NUM_Q-1:0][PTR_W-1:0]  alloc_q;
  logic [NUM_Q-1:0][PTR_W-1:0]  wr_q;
  logic [NUM_Q-1:0][PTR_W-1:0]  head_q;

  // ---- records waiting for their data ----
  logic  rec_rd_valid;
  logic  rec_rd_ready;
  rec_t  rec;
  logic  rec_full;

  fifo #(
    .WIDTH ($bits(rec_t)),
    .DEPTH (DMA_REC_DEPTH)
  ) u_rec_fifo (
    .clk        (clk),
    .rst_n      (rst_n),
    .wr_valid_i (rec_valid_i),
    .wr_ready_o (rec_ready_o),
    .wr_data_i  (rec_i),
    .rd_valid_o (rec_rd_valid),
    .rd_ready_i (rec_rd_ready),
    .rd_data_o  (rec),
    .count_o    (),
    .empty_o    (),
    .full_o     (rec_full)
  );

  assign rec_room_o = !rec_full;

  // ---- entries issued, waiting for their own response ----
  // One FIFO per queue: completion bursts of different queues are launched
  // in whatever order suits the write engine, so only the order within a
  // queue is known.
  logic [NUM_Q-1:0]  ret_wr_ready;
  logic [NUM_Q-1:0]  ret_rd_valid;
  logic [NUM_Q-1:0]  ret_pop;
  ret_t              ret_wr;
  ret_t [NUM_Q-1:0]  ret_all;
  ret_t              ret;
  logic              retire;
  logic [QI_W-1:0]   rq;
  logic [QI_W-1:0]   q;            // queue of the record at the head

  for (genvar gq = 0; gq < int'(NUM_Q); gq++) begin : gen_ret
    fifo #(
      .WIDTH ($bits(ret_t)),
      .DEPTH (DMA_REC_DEPTH)
    ) u_ret_fifo (
      .clk        (clk),
      .rst_n      (rst_n),
      .wr_valid_i (rec_rd_ready && (32'(q) == gq)),
      .wr_ready_o (ret_wr_ready[gq]),
      .wr_data_i  (ret_wr),
      .rd_valid_o (ret_rd_valid[gq]),
      .rd_ready_i (ret_pop[gq]),
      .rd_data_o  (ret_all[gq]),
      .count_o    (),
      .empty_o    (),
      .full_o     ()
    );
    assign ret_pop[gq] = retire && (32'(rq) == gq);
  end
  assign ret = ret_all[rq];

  assign ret_wr.trunc = rec.trunc;
  assign ret_wr.len   = rec.len;
  assign ret_wr.ts    = rec.ts;

  // ---- prepare: record and slot address into the entry register ----
  logic [PTR_W-1:0]  idx_mask;
  logic              at_end;
  logic              phase;
  logic              data_landed;
  logic              load;

  logic [NUM_Q-1:0][ADDR_W-1:0] slot_addr_q;   // address of entry wr_q
  logic                         ent_valid_q;
  rec_t                         ent_q;
  logic [ADDR_W-1:0]            ent_addr_q;
  logic                         ent_phase_q;
  logic [QI_W-1:0]              ent_qi_q;

  // responses of one ID are in order: once as many data bursts have been
  // answered as were queued up to the end of this packet, all of its data
  // is in memory
  assign data_landed = SEQ_W'(acked_i - ent_q.seq_end) < SEQ_W'(1 << (SEQ_W - 1));

  assign q        = (32'(rec.qid) < NUM_Q) ? QI_W'(rec.qid) : '0;
  assign idx_mask = PTR_W'((32'd1 << size_i[q]) - 32'd1);
  assign at_end   = (wr_q[q] & idx_mask) == idx_mask;
  assign phase    = !wr_q[q][size_i[q]];

  // the entry register is free, or is being handed over this cycle
  assign load         = rec_rd_valid && ret_wr_ready[q] && (!ent_valid_q || cpl_ready_i);
  assign rec_rd_ready = load;

  assign cpl_valid_o = ent_valid_q && data_landed;
  assign cpl_addr_o  = ent_addr_q;
  assign cpl_q_o     = ent_qi_q;

  always_comb begin
    cpl_data_o               = '0;
    cpl_data_o[15:0]         = 16'(ent_q.len);
    cpl_data_o[31:16]        = 16'(ent_q.status);
    cpl_data_o[16+ST_TRUNC]  = ent_q.trunc;
    cpl_data_o[47:32]        = ent_q.flow_id;
    cpl_data_o[55:48]        = 8'(ent_q.qid);
    cpl_data_o[95:64]        = ent_q.ts;
    cpl_data_o[111:96]       = ent_q.cookie;
    cpl_data_o[127]          = ent_phase_q;
  end

  // ---- retire ----
  // One write response can cover several entries. Each queue counts the
  // entries it is owed and they are retired one per cycle, lowest queue
  // first.
  logic [NUM_Q-1:0][4:0] owed_q;

  always_comb begin
    rq     = '0;
    retire = 1'b0;
    for (int i = int'(NUM_Q) - 1; i >= 0; i--) begin
      if (owed_q[i] != '0) begin
        rq     = QI_W'(i);
        retire = 1'b1;
      end
    end
  end
  assign done_o = retire;

  always_comb begin
    for (int unsigned i = 0; i < NUM_Q; i++) begin
      done_stb_o[i] = retire && (32'(rq) == i);
    end
  end
  assign done_len_o   = ret.len;
  assign done_ts_o    = ret.ts;
  assign done_trunc_o = ret.trunc;
  assign head_o       = head_q;

  for (genvar gq = 0; gq < int'(NUM_Q); gq++) begin : gen_space
    logic [PTR_W-1:0] used;
    assign used        = alloc_q[gq] - tail_i[gq];
    assign space_o[gq] = q_en_i[gq] && (32'(used) < (32'd1 << size_i[gq]));
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      alloc_q     <= '0;
      wr_q        <= '0;
      head_q      <= '0;
      slot_addr_q <= '0;
      ent_valid_q <= 1'b0;
      ent_q       <= '0;
      ent_addr_q  <= '0;
      ent_phase_q <= 1'b0;
      ent_qi_q    <= '0;
      owed_q      <= '0;
    end else begin
      for (int unsigned i = 0; i < NUM_Q; i++) begin
        owed_q[i] <= owed_q[i]
                     + ((cpl_b_stb_i && (32'(cpl_b_q_i) == i)) ? 5'(cpl_b_cnt_i) : 5'd0)
                     - 5'(done_stb_o[i]);
      end

      if (cpl_valid_o && cpl_ready_i) ent_valid_q <= 1'b0;
      if (load) begin
        ent_valid_q <= 1'b1;
        ent_q       <= rec;
        ent_addr_q  <= slot_addr_q[q];
        ent_qi_q    <= q;
        ent_phase_q <= phase;
      end

      for (int unsigned i = 0; i < NUM_Q; i++) begin
        if (alloc_stb_i && (32'(alloc_q_i) == i)) alloc_q[i] <= alloc_q[i] + PTR_W'(1);
        if (load && (32'(q) == i)) begin
          wr_q[i]        <= wr_q[i] + PTR_W'(1);
          slot_addr_q[i] <= at_end ? {base_i[i][ADDR_W-1:4], 4'd0}
                                   : (slot_addr_q[i] + ADDR_W'(16));
        end
        if (done_stb_o[i])                        head_q[i]  <= head_q[i] + PTR_W'(1);
        // a disabled queue starts over from slot 0 when it is enabled again
        if (!q_en_i[i]) begin
          alloc_q[i]     <= '0;
          wr_q[i]        <= '0;
          head_q[i]      <= '0;
          slot_addr_q[i] <= {base_i[i][ADDR_W-1:4], 4'd0};
        end
      end
    end
  end

`ifndef SYNTHESIS
  a_b_expected : assert property (@(posedge clk) disable iff (!rst_n)
    retire |-> ret_rd_valid[rq])
    else $error("cpl_wr: completion response with no entry outstanding");

  a_entry_stable : assert property (@(posedge clk) disable iff (!rst_n)
    (cpl_valid_o && !cpl_ready_i) |=> (cpl_valid_o && $stable(cpl_data_o) &&
                                       $stable(cpl_addr_o)))
    else $error("cpl_wr: entry changed while being handed over");

  for (genvar gq = 0; gq < int'(NUM_Q); gq++) begin : gen_sva
    // the stepped slot address is the one the ring formula gives
    a_slot_addr : assert property (@(posedge clk) disable iff (!rst_n)
      q_en_i[gq] |-> (slot_addr_q[gq] ==
                      {base_i[gq][ADDR_W-1:4], 4'd0} +
                      {44'd0, wr_q[gq] & PTR_W'((32'd1 << size_i[gq]) - 32'd1), 4'd0}))
      else $error("cpl_wr: slot address out of step with the write pointer");

    // head <= wr <= alloc, and alloc never laps what software has consumed
    a_order : assert property (@(posedge clk) disable iff (!rst_n)
      q_en_i[gq] |-> ((PTR_W'(wr_q[gq] - head_q[gq]) <= PTR_W'(2 * DMA_REC_DEPTH)) &&
                      (PTR_W'(alloc_q[gq] - wr_q[gq]) <= PTR_W'(2 * DMA_REC_DEPTH))))
      else $error("cpl_wr: pointers out of order");

    a_no_overrun : assert property (@(posedge clk) disable iff (!rst_n)
      q_en_i[gq] |-> (32'(PTR_W'(alloc_q[gq] - tail_i[gq])) <= (32'd1 << size_i[gq])))
      else $error("cpl_wr: completion ring overrun");
  end
`endif

endmodule : cpl_wr
