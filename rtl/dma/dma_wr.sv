// DMA write engine: owns the AXI write channels.
//
// Takes one packet at a time from the packet buffer and writes its first
// start_bytes_i bytes to start_addr_i as INCR bursts of at most 16 beats
// that never cross a 4 KB boundary. Bytes past start_bytes_i (a packet
// longer than its buffer) are read and thrown away. Completion entries come
// in on a second port and go out as their own two-beat burst with a
// different AXI ID.
//
// AW after data. A burst's beats are collected in the W FIFO first and its
// address is queued only when the last of them is there. A burst is then
// launched as a unit: AW is raised and its W beats are released in the same
// cycle. So the engine never holds AW waiting for data it does not have, and
// W never waits for AWREADY (a slave may hold AWREADY until it sees WVALID).
//
// At most max_outstanding_i bursts are in flight, launched and not yet
// answered on B.
//
// Latency: a beat reaches W 2 cycles after the burst's last beat was read
// from the packet buffer, if the outstanding limit allows.
// Throughput: 1 beat per cycle; one extra cycle per burst for the split.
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
  output logic                    data_done_o,    // one cycle: packet consumed, every data B is back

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

  localparam int unsigned W_DEPTH  = 2 * BURST_BEATS;
  localparam int unsigned AW_DEPTH = 4;
  localparam int unsigned BL_W     = $clog2(BURST_BEATS + 1);

  typedef enum logic [2:0] {S_IDLE, S_CALC, S_BURST, S_DRAIN, S_CPL0, S_CPL1} state_e;

  typedef struct packed {
    logic [DATA_W-1:0] data;
    logic [KEEP_W-1:0] strb;
    logic              last;
  } w_t;

  typedef struct packed {
    logic [ADDR_W-1:0]   addr;
    logic [BL_W-1:0]     beats;
    logic [AXI_ID_W-1:0] id;
  } aw_t;

  state_e             state_q;
  logic [ADDR_W-1:0]  addr_q;        // address of the next beat
  logic [ADDR_W-1:0]  burst_addr_q;  // address of the burst being collected
  logic [LEN_W-1:0]   bytes_q;       // bytes still to write
  logic [BL_W-1:0]    blen_q;        // beats in the burst being collected
  logic [BL_W-1:0]    bcnt_q;        // beats of it still to collect
  logic               busy_q;        // a packet has been started and not reported done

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

  // ---- FIFOs ----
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
  assign start_ready_o = (state_q == S_IDLE) && !busy_q;
  assign cpl_ready_o   = (state_q == S_CPL1) && take_ok;

  always_comb begin
    w_wr_valid  = 1'b0;
    w_wr        = '0;
    aw_wr_valid = 1'b0;
    aw_wr       = '0;
    unique case (state_q)
      S_BURST: begin
        w_wr_valid  = burst_beat;
        w_wr.data   = pb_data_i;
        w_wr.strb   = strb_of(bytes_q);
        w_wr.last   = (bcnt_q == BL_W'(1));
        aw_wr_valid = burst_end;
        aw_wr.addr  = burst_addr_q;
        aw_wr.beats = blen_q;
        aw_wr.id    = AXI_ID_DATA;
      end
      S_CPL0: begin
        w_wr_valid = take_ok;
        w_wr.data  = cpl_data_i[63:0];
        w_wr.strb  = '1;
      end
      S_CPL1: begin
        w_wr_valid  = take_ok;
        w_wr.data   = cpl_data_i[127:64];
        w_wr.strb   = '1;
        w_wr.last   = 1'b1;
        aw_wr_valid = take_ok;
        aw_wr.addr  = cpl_addr_i;
        aw_wr.beats = BL_W'(2);
        aw_wr.id    = AXI_ID_CPL;
      end
      default: ;
    endcase
  end

  // ---- launch, W, B ----
  logic [3:0]        limit;
  logic [3:0]        outstanding_q;   // launched, no B yet
  logic [5:0]        data_pend_q;     // data bursts queued or launched, no B yet
  logic [BL_W+1:0]   rel_q;           // W beats released to the bus
  logic              aw_valid_q;
  aw_t               aw_q;
  logic              launch;
  logic              w_fire;
  logic              b_fire;

  assign limit  = (max_outstanding_i == 4'd0) ? 4'd1 : max_outstanding_i;
  assign launch = aw_rd_valid && (!aw_valid_q || awready_i) && (outstanding_q < limit);
  assign aw_rd_ready = launch;

  assign awvalid_o = aw_valid_q;
  assign awaddr_o  = aw_q.addr;
  assign awlen_o   = 8'(aw_q.beats) - 8'd1;
  assign awid_o    = aw_q.id;

  assign wvalid_o   = w_rd_valid && (rel_q != '0);
  assign wdata_o    = w_rd.data;
  assign wstrb_o    = w_rd.strb;
  assign wlast_o    = w_rd.last;
  assign w_fire     = wvalid_o && wready_i;
  assign w_rd_ready = wready_i && (rel_q != '0);

  assign bready_o    = 1'b1;
  assign b_fire      = bvalid_i;
  assign cpl_b_stb_o = b_fire && (bid_i == AXI_ID_CPL);

  assign wr_beat_stb_o = w_fire;
  assign wr_err_stb_o  = b_fire && (bresp_i != 2'b00);

  assign data_done_o = busy_q && (state_q == S_IDLE) && (data_pend_q == 6'd0);

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      state_q       <= S_IDLE;
      addr_q        <= '0;
      burst_addr_q  <= '0;
      bytes_q       <= '0;
      blen_q        <= '0;
      bcnt_q        <= '0;
      outstanding_q <= '0;
      data_pend_q   <= '0;
      rel_q         <= '0;
      aw_valid_q    <= 1'b0;
      aw_q          <= '0;
      busy_q        <= 1'b0;
    end else begin
      // ---- packet state ----
      unique case (state_q)
        S_IDLE: begin
          if (data_done_o) begin
            busy_q <= 1'b0;
          end else if (start_valid_i && start_ready_o) begin
            addr_q  <= {start_addr_i[ADDR_W-1:3], 3'd0};
            bytes_q <= start_bytes_i;
            busy_q  <= 1'b1;
            state_q <= (start_bytes_i == '0) ? S_DRAIN : S_CALC;
          end else if (cpl_valid_i) begin
            state_q <= S_CPL0;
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
        S_CPL0: begin
          if (take_ok) state_q <= S_CPL1;
        end
        S_CPL1: begin
          if (take_ok) state_q <= S_IDLE;
        end
        default: state_q <= S_IDLE;
      endcase

      // ---- AW register ----
      if (awready_i) aw_valid_q <= 1'b0;
      if (launch) begin
        aw_valid_q <= 1'b1;
        aw_q       <= aw_rd;
      end

      // ---- counters ----
      unique case ({launch, w_fire})
        2'b10:   rel_q <= rel_q + (BL_W + 2)'(aw_rd.beats);
        2'b01:   rel_q <= rel_q - (BL_W + 2)'(1);
        2'b11:   rel_q <= rel_q + (BL_W + 2)'(aw_rd.beats) - (BL_W + 2)'(1);
        default: rel_q <= rel_q;
      endcase

      unique case ({launch, b_fire})
        2'b10:   outstanding_q <= outstanding_q + 4'd1;
        2'b01:   outstanding_q <= outstanding_q - 4'd1;
        default: outstanding_q <= outstanding_q;
      endcase

      unique case ({burst_end, b_fire && (bid_i == AXI_ID_DATA)})
        2'b10:   data_pend_q <= data_pend_q + 6'd1;
        2'b01:   data_pend_q <= data_pend_q - 6'd1;
        default: data_pend_q <= data_pend_q;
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

  // A burst stays inside one 4 KB page.
  a_no_4k : assert property (@(posedge clk) disable iff (!rst_n)
    awvalid_o |-> ((13'(awaddr_o[11:0]) + {2'd0, awlen_o, 3'd0}) < 13'd4096))
    else $error("dma_wr: burst at %h len %0d crosses 4 KB", awaddr_o, awlen_o);

  a_len : assert property (@(posedge clk) disable iff (!rst_n)
    awvalid_o |-> (awlen_o < 8'(BURST_BEATS)))
    else $error("dma_wr: burst longer than %0d beats", BURST_BEATS);

  // WLAST is on the last beat of each burst, in AW order: count the beats
  // of bursts as they are launched and compare on the W side.
  logic [BL_W-1:0] chk_len_q [16];
  logic [3:0]      chk_wr_q;
  logic [3:0]      chk_rd_q;
  logic [BL_W-1:0] chk_cnt_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      chk_wr_q  <= '0;
      chk_rd_q  <= '0;
      chk_cnt_q <= '0;
    end else begin
      if (launch) begin
        chk_len_q[chk_wr_q] <= aw_rd.beats;
        chk_wr_q            <= chk_wr_q + 4'd1;
      end
      if (w_fire) begin
        if (wlast_o) begin
          chk_cnt_q <= '0;
          chk_rd_q  <= chk_rd_q + 4'd1;
        end else begin
          chk_cnt_q <= chk_cnt_q + BL_W'(1);
        end
      end
    end
  end

  a_wlast : assert property (@(posedge clk) disable iff (!rst_n)
    w_fire |-> (wlast_o == ((chk_cnt_q + BL_W'(1)) == chk_len_q[chk_rd_q])))
    else $error("dma_wr: WLAST in the wrong place");

  // W beats only go out for bursts whose AW has been raised.
  a_w_after_launch : assert property (@(posedge clk) disable iff (!rst_n)
    wvalid_o |-> (chk_wr_q != chk_rd_q))
    else $error("dma_wr: W beat with no launched burst");

  a_outstanding : assert property (@(posedge clk) disable iff (!rst_n)
    outstanding_q <= limit)
    else $error("dma_wr: more bursts in flight than the limit");
`endif

endmodule : dma_wr
