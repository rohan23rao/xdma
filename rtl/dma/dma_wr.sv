// DMA write engine: owns the AXI write channels.
//
// Two sources feed it.
//
// Packet data. One packet at a time is read from the packet buffer and its
// first start_bytes_i bytes are cut into INCR bursts of at most 16 beats
// that never cross a 4 KB boundary. Bytes past start_bytes_i (a packet
// longer than its buffer) are read and thrown away. The engine does not
// wait for write responses before it takes the next packet: it counts the
// data bursts it has queued (issued_o) and the data responses that have come
// back (acked_o), and the completion logic compares the two.
//
// Completion entries. Each is its own two-beat burst with a different AXI
// ID. They have their own staging queues, so a completion does not wait for
// the packet being collected and the other way round.
//
// AW after data. A burst's beats are collected first and its address is
// queued only when the last of them is there. A burst is then launched as a
// unit: AW is raised and its W beats are released in the same cycle. So the
// engine never holds AW waiting for data it does not have, and W never waits
// for AWREADY (a slave may hold AWREADY until it sees WVALID). W beats go
// out in the order the addresses were launched; a small queue remembers
// which source each launched burst came from.
//
// At most max_outstanding_i bursts are in flight, launched and not yet
// answered on B. Completions are launched ahead of data.
//
// Latency: a beat reaches W 2 cycles after the burst's last beat was read
// from the packet buffer, if the outstanding limit allows.
// Throughput: 1 beat per cycle; one extra cycle per burst for the split and
// one per packet for the start.
// Critical path: address -> beats to the 4 KB boundary -> min of three ->
// burst length register.

module dma_wr
  import nic_pkg::*;
(
  input  logic                    clk,
  input  logic                    rst_n,

  input  logic [3:0]              max_outstanding_i,

  // packet command
  input  logic                    start_valid_i,
  output logic                    start_ready_o,
  input  logic [ADDR_W-1:0]       start_addr_i,
  input  logic [LEN_W-1:0]        start_bytes_i,
  output logic                    pkt_end_stb_o,  // the packet's last beat was taken
  output logic [SEQ_W-1:0]        issued_o,       // data bursts queued, this cycle's included
  output logic [SEQ_W-1:0]        acked_o,        // data bursts answered

  // packet data
  input  logic                    pb_valid_i,
  output logic                    pb_ready_o,
  input  logic [DATA_W-1:0]       pb_data_i,
  input  logic                    pb_last_i,

  // completion entries
  input  logic                    cpl_valid_i,
  output logic                    cpl_ready_o,
  input  logic [ADDR_W-1:0]       cpl_addr_i,
  input  logic [127:0]            cpl_data_i,
  output logic                    cpl_b_stb_o,

  // AXI4 write channels
  output logic                    awvalid_o,
  input  logic                    awready_i,
  output logic [ADDR_W-1:0]       awaddr_o,
  output logic [7:0]              awlen_o,
  output logic [AXI_ID_W-1:0]     awid_o,
  output logic                    wvalid_o,
  input  logic                    wready_i,
  output logic [DATA_W-1:0]       wdata_o,
  output logic [KEEP_W-1:0]       wstrb_o,
  output logic                    wlast_o,
  input  logic                    bvalid_i,
  output logic                    bready_o,
  input  logic [AXI_ID_W-1:0]     bid_i,
  input  logic [1:0]              bresp_i,

  output logic                    wr_beat_stb_o,
  output logic                    wr_err_stb_o
);

  localparam int unsigned W_DEPTH   = 2 * BURST_BEATS;
  localparam int unsigned AW_DEPTH  = 4;
  localparam int unsigned CW_DEPTH  = 4;    // completion beats: two entries
  localparam int unsigned ORD_DEPTH = 16;   // launched bursts with W beats still to go
  localparam int unsigned BL_W      = $clog2(BURST_BEATS + 1);

  typedef enum logic [1:0] {S_IDLE, S_CALC, S_BURST, S_DRAIN} state_e;

  typedef struct packed {
    logic [DATA_W-1:0] data;
    logic [KEEP_W-1:0] strb;
    logic              last;
  } w_t;

  typedef struct packed {
    logic [ADDR_W-1:0]   addr;
    logic [BL_W-1:0]     beats;
  } aw_t;

  typedef struct packed {
    logic                is_cpl;
    logic [BL_W-1:0]     beats;
  } ord_t;

  state_e             state_q;
  logic [ADDR_W-1:0]  addr_q;        // address of the next beat
  logic [ADDR_W-1:0]  burst_addr_q;  // address of the burst being collected
  logic [LEN_W-1:0]   bytes_q;       // bytes still to write
  logic [BL_W-1:0]    blen_q;        // beats in the burst being collected
  logic [BL_W-1:0]    bcnt_q;        // beats of it still to collect
  logic [SEQ_W-1:0]   issued_q;
  logic [SEQ_W-1:0]   acked_q;

  // ---- burst split ----
  logic [LEN_W-1:0]   beats_left;
  logic [9:0]         to_4k;
  logic [BL_W-1:0]    blen_c;

  assign beats_left = (bytes_q + LEN_W'(7)) >> 3;
  assign to_4k      = 10'd512 - {1'b0, addr_q[11:3]};

  always_comb begin
    blen_c = BL_W'(BURST_BEATS);
    if (beats_left < LEN_W'(blen_c)) blen_c = beats_left[BL_W-1:0];
    if (to_4k < 10'(blen_c))         blen_c = to_4k[BL_W-1:0];
  end

  // ---- staging queues ----
  logic  w_wr_valid;
  logic  w_wr_ready;
  w_t    w_wr;
  logic  w_rd_valid;
  logic  w_rd_ready;
  w_t    w_rd;
  logic  aw_wr_valid;
  logic  aw_wr_ready;
  aw_t   aw_wr;
  logic  aw_rd_valid;
  logic  aw_rd_ready;
  aw_t   aw_rd;

  fifo #(
    .WIDTH ($bits(w_t)),
    .DEPTH (W_DEPTH)
  ) u_w_fifo (
    .clk        (clk),
    .rst_n      (rst_n),
    .wr_valid_i (w_wr_valid),
    .wr_ready_o (w_wr_ready),
    .wr_data_i  (w_wr),
    .rd_valid_o (w_rd_valid),
    .rd_ready_i (w_rd_ready),
    .rd_data_o  (w_rd),
    .count_o    (),
    .empty_o    (),
    .full_o     ()
  );

  fifo #(
    .WIDTH ($bits(aw_t)),
    .DEPTH (AW_DEPTH)
  ) u_aw_fifo (
    .clk        (clk),
    .rst_n      (rst_n),
    .wr_valid_i (aw_wr_valid),
    .wr_ready_o (aw_wr_ready),
    .wr_data_i  (aw_wr),
    .rd_valid_o (aw_rd_valid),
    .rd_ready_i (aw_rd_ready),
    .rd_data_o  (aw_rd),
    .count_o    (),
    .empty_o    (),
    .full_o     ()
  );

  // completion entries: one beat per cycle into their own W queue, the
  // address with the second beat
  logic               cbeat_q;       // 0: low half next, 1: high half next
  logic               cw_wr_valid;
  logic               cw_wr_ready;
  logic               cw_rd_valid;
  logic               cw_rd_ready;
  logic [DATA_W-1:0]  cw_rd;
  logic               caw_wr_ready;
  logic               caw_rd_valid;
  logic               caw_rd_ready;
  logic [ADDR_W-1:0]  caw_rd;
  logic               c_take;

  assign c_take      = cpl_valid_i && cw_wr_ready && caw_wr_ready;
  assign cw_wr_valid = c_take;
  assign cpl_ready_o = c_take && cbeat_q;

  fifo #(
    .WIDTH (DATA_W),
    .DEPTH (CW_DEPTH)
  ) u_cw_fifo (
    .clk        (clk),
    .rst_n      (rst_n),
    .wr_valid_i (cw_wr_valid),
    .wr_ready_o (cw_wr_ready),
    .wr_data_i  (cbeat_q ? cpl_data_i[127:64] : cpl_data_i[63:0]),
    .rd_valid_o (cw_rd_valid),
    .rd_ready_i (cw_rd_ready),
    .rd_data_o  (cw_rd),
    .count_o    (),
    .empty_o    (),
    .full_o     ()
  );

  fifo #(
    .WIDTH (ADDR_W),
    .DEPTH (CW_DEPTH / 2)
  ) u_caw_fifo (
    .clk        (clk),
    .rst_n      (rst_n),
    .wr_valid_i (c_take && cbeat_q),
    .wr_ready_o (caw_wr_ready),
    .wr_data_i  (cpl_addr_i),
    .rd_valid_o (caw_rd_valid),
    .rd_ready_i (caw_rd_ready),
    .rd_data_o  (caw_rd),
    .count_o    (),
    .empty_o    (),
    .full_o     ()
  );

  // ---- collect ----
  logic              burst_beat;   // a packet beat goes into the W FIFO
  logic              burst_end;    // and it is the last of its burst
  logic [LEN_W-1:0]  bytes_after;
  logic              take_ok;

  function automatic logic [KEEP_W-1:0] strb_of(input logic [LEN_W-1:0] nbytes);
    logic [KEEP_W-1:0] s;
    for (int unsigned i = 0; i < KEEP_W; i++) s[i] = (LEN_W'(i) < nbytes);
    return s;
  endfunction

  // the burst's address is queued with its last beat, so both FIFOs need room
  assign take_ok     = w_wr_ready && aw_wr_ready;
  assign burst_beat  = (state_q == S_BURST) && pb_valid_i && take_ok;
  assign burst_end   = burst_beat && (bcnt_q == BL_W'(1));
  assign bytes_after = (bytes_q > LEN_W'(8)) ? (bytes_q - LEN_W'(8)) : '0;

  assign pb_ready_o    = ((state_q == S_BURST) && take_ok) || (state_q == S_DRAIN);
  assign start_ready_o = (state_q == S_IDLE);

  assign w_wr_valid  = burst_beat;
  assign w_wr.data   = pb_data_i;
  assign w_wr.strb   = strb_of(bytes_q);
  assign w_wr.last   = (bcnt_q == BL_W'(1));
  assign aw_wr_valid = burst_end;
  assign aw_wr.addr  = burst_addr_q;
  assign aw_wr.beats = blen_q;

  // the packet is done when its last word has left the packet buffer
  assign pkt_end_stb_o = pb_valid_i && pb_ready_o && pb_last_i;
  assign issued_o      = issued_q + SEQ_W'(burst_end);
  assign acked_o       = acked_q;

  // ---- launch, W, B ----
  logic [3:0]        limit;
  logic [4:0]        outstanding_q;   // launched, no B yet
  logic              aw_valid_q;
  logic [ADDR_W-1:0] aw_addr_q;
  logic [BL_W-1:0]   aw_beats_q;
  logic              aw_cpl_q;
  logic              may_launch;
  logic              launch;
  logic              launch_cpl;
  logic              w_fire;
  logic              b_fire;
  logic              ord_wr_ready;
  logic              ord_rd_valid;
  ord_t              ord_wr;
  ord_t              ord_rd;
  logic [BL_W-1:0]   wcnt_q;          // beats sent of the burst at the head
  logic              w_last_beat;

  assign limit      = (max_outstanding_i == 4'd0) ? 4'd1 : max_outstanding_i;
  assign may_launch = (!aw_valid_q || awready_i) && (outstanding_q < {1'b0, limit}) &&
                      ord_wr_ready;
  assign launch_cpl = may_launch && caw_rd_valid;
  assign launch     = may_launch && (caw_rd_valid || aw_rd_valid);
  assign caw_rd_ready = launch_cpl;
  assign aw_rd_ready  = launch && !launch_cpl;

  assign ord_wr.is_cpl = launch_cpl;
  assign ord_wr.beats  = launch_cpl ? BL_W'(2) : aw_rd.beats;

  fifo #(
    .WIDTH ($bits(ord_t)),
    .DEPTH (ORD_DEPTH)
  ) u_ord_fifo (
    .clk        (clk),
    .rst_n      (rst_n),
    .wr_valid_i (launch),
    .wr_ready_o (ord_wr_ready),
    .wr_data_i  (ord_wr),
    .rd_valid_o (ord_rd_valid),
    .rd_ready_i (w_fire && w_last_beat),
    .rd_data_o  (ord_rd),
    .count_o    (),
    .empty_o    (),
    .full_o     ()
  );

  assign awvalid_o = aw_valid_q;
  assign awaddr_o  = aw_addr_q;
  assign awlen_o   = 8'(aw_beats_q) - 8'd1;
  assign awid_o    = aw_cpl_q ? AXI_ID_CPL : AXI_ID_DATA;

  // W follows the launch order
  assign w_last_beat = (wcnt_q + BL_W'(1)) == ord_rd.beats;
  assign wvalid_o    = ord_rd_valid && (ord_rd.is_cpl ? cw_rd_valid : w_rd_valid);
  assign wdata_o     = ord_rd.is_cpl ? cw_rd : w_rd.data;
  assign wstrb_o     = ord_rd.is_cpl ? '1 : w_rd.strb;
  assign wlast_o     = ord_rd.is_cpl ? w_last_beat : w_rd.last;
  assign w_fire      = wvalid_o && wready_i;
  assign w_rd_ready  = wready_i && ord_rd_valid && !ord_rd.is_cpl;
  assign cw_rd_ready = wready_i && ord_rd_valid && ord_rd.is_cpl;

  assign bready_o    = 1'b1;
  assign b_fire      = bvalid_i;
  assign cpl_b_stb_o = b_fire && (bid_i == AXI_ID_CPL);

  assign wr_beat_stb_o = w_fire;
  assign wr_err_stb_o  = b_fire && (bresp_i != 2'b00);

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_q       <= S_IDLE;
      addr_q        <= '0;
      burst_addr_q  <= '0;
      bytes_q       <= '0;
      blen_q        <= '0;
      bcnt_q        <= '0;
      issued_q      <= '0;
      acked_q       <= '0;
      cbeat_q       <= 1'b0;
      outstanding_q <= '0;
      aw_valid_q    <= 1'b0;
      aw_addr_q     <= '0;
      aw_beats_q    <= '0;
      aw_cpl_q      <= 1'b0;
      wcnt_q        <= '0;
    end else begin
      // ---- packet state ----
      unique case (state_q)
        S_IDLE: begin
          if (start_valid_i) begin
            addr_q  <= {start_addr_i[ADDR_W-1:3], 3'd0};
            bytes_q <= start_bytes_i;
            state_q <= (start_bytes_i == '0) ? S_DRAIN : S_CALC;
          end
        end
        S_CALC: begin
          blen_q       <= blen_c;
          bcnt_q       <= blen_c;
          burst_addr_q <= addr_q;
          state_q      <= S_BURST;
        end
        S_BURST: begin
          if (burst_beat) begin
            addr_q  <= addr_q + ADDR_W'(8);
            bytes_q <= bytes_after;
            bcnt_q  <= bcnt_q - BL_W'(1);
            if (burst_end) begin
              if (bytes_after != '0) state_q <= S_CALC;
              else                   state_q <= pb_last_i ? S_IDLE : S_DRAIN;
            end
          end
        end
        S_DRAIN: begin
          if (pb_valid_i && pb_last_i) state_q <= S_IDLE;
        end
        default: state_q <= S_IDLE;
      endcase

      issued_q <= issued_o;
      if (b_fire && (bid_i == AXI_ID_DATA)) acked_q <= acked_q + SEQ_W'(1);

      if (c_take) cbeat_q <= !cbeat_q;

      // ---- AW register ----
      if (awready_i) aw_valid_q <= 1'b0;
      if (launch) begin
        aw_valid_q <= 1'b1;
        aw_addr_q  <= launch_cpl ? caw_rd : aw_rd.addr;
        aw_beats_q <= ord_wr.beats;
        aw_cpl_q   <= launch_cpl;
      end

      // ---- counters ----
      if (w_fire) wcnt_q <= w_last_beat ? '0 : (wcnt_q + BL_W'(1));

      unique case ({launch, b_fire})
        2'b10:   outstanding_q <= outstanding_q + 5'd1;
        2'b01:   outstanding_q <= outstanding_q - 5'd1;
        default: outstanding_q <= outstanding_q;
      endcase
    end
  end

`ifndef SYNTHESIS
  a_aw_stable : assert property (@(posedge clk) disable iff (!rst_n)
    (awvalid_o && !awready_i) |=> (awvalid_o && $stable(awaddr_o) &&
                                   $stable(awlen_o) && $stable(awid_o)))
    else $error("dma_wr: AW changed while waiting for AWREADY");

  a_w_stable : assert property (@(posedge clk) disable iff (!rst_n)
    (wvalid_o && !wready_i) |=> (wvalid_o && $stable(wdata_o) &&
                                 $stable(wstrb_o) && $stable(wlast_o)))
    else $error("dma_wr: W changed while waiting for WREADY");

  a_no_4k : assert property (@(posedge clk) disable iff (!rst_n)
    awvalid_o |-> ((13'(awaddr_o[11:0]) + {2'd0, awlen_o, 3'd0}) < 13'd4096))
    else $error("dma_wr: burst crosses a 4 KB boundary");

  a_burst_len : assert property (@(posedge clk) disable iff (!rst_n)
    awvalid_o |-> (awlen_o < 8'(BURST_BEATS)))
    else $error("dma_wr: burst longer than BURST_BEATS");

  // WLAST of a data burst comes from the collector, its length from the
  // address queue: the two have to agree.
  a_wlast : assert property (@(posedge clk) disable iff (!rst_n)
    w_fire |-> (wlast_o == w_last_beat))
    else $error("dma_wr: WLAST not on the last beat of the burst");

  a_outstanding : assert property (@(posedge clk) disable iff (!rst_n)
    outstanding_q <= {1'b0, limit})
    else $error("dma_wr: more bursts outstanding than the limit");

  a_b_expected : assert property (@(posedge clk) disable iff (!rst_n)
    b_fire |-> (outstanding_q != '0))
    else $error("dma_wr: write response with nothing outstanding");

  // A burst's beats are all in the staging queue before it is launched, so
  // W never waits for data in the middle of a burst.
  a_w_no_gap : assert property (@(posedge clk) disable iff (!rst_n)
    ord_rd_valid |-> wvalid_o)
    else $error("dma_wr: launched burst has no W beat ready");

  a_acked_le_issued : assert property (@(posedge clk) disable iff (!rst_n)
    SEQ_W'(issued_q - acked_q) < SEQ_W'(1 << (SEQ_W - 1)))
    else $error("dma_wr: more data responses than data bursts");
`endif

endmodule : dma_wr
