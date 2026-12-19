// Fast path: UDP payload of steered flows to the accelerator stream.
//
// Picks the payload bytes out of the frame stream, realigns them so the
// first payload byte is in lane 0, and queues the beats in a small FIFO that
// absorbs m_tready_i dropping.
//
// The checksum and FCS verdict only exists when the frame ends, after the
// payload has started to leave. So the last beat of every packet is held
// until the verdict is in and goes out with tuser = "discard this packet".
// Everything before the last beat is forwarded as it arrives.
//
// Nothing upstream can wait. If the FIFO cannot take a packet's first beat
// the packet is dropped whole. If it fills in the middle of a packet the
// packet is ended early with an empty last beat and tuser set; one slot is
// always kept free for that beat. Both cases count as one dropped packet.
//
// A steered frame that ends before its payload starts produces one empty
// beat with tuser set, so the accelerator sees every packet it was promised.
//
// Latency: 2 cycles from a payload beat at the input to the FIFO output
// (realigner register, FIFO write); the last beat 1 more.
// Critical path: byte counts -> realigner shifters (see realigner.sv).

module accel_port
  import nic_pkg::*;
#(
  parameter  int unsigned DEPTH   = nic_pkg::DEF_ACCEL_FIFO_DEPTH,
  localparam int unsigned CNT_W   = $clog2(DEPTH + 1),
  localparam int unsigned LAT_W   = 12
) (
  input  logic                  clk,
  input  logic                  rst_n,

  input  logic                  beat_valid_i,
  input  beat_t                 beat_i,
  input  logic                  steer_valid_i,
  input  steer_t                steer_i,
  input  logic                  bad_i,        // with beat_i.last: discard verdict
  input  logic [TS_W-1:0]       ts_i,
  input  logic [TS_W-1:0]       cyc_i,

  output logic                  m_tvalid_o,
  input  logic                  m_tready_i,
  output logic [DATA_W-1:0]     m_tdata_o,
  output logic [KEEP_W-1:0]     m_tkeep_o,
  output logic                  m_tlast_o,
  output logic                  m_tuser_o,    // with tlast: discard the packet
  output logic [FLOW_ID_W-1:0]  m_tflow_o,    // valid with a packet's first beat

  output logic                  pkt_stb_o,    // a packet went into the FIFO whole
  output logic                  drop_stb_o,   // a packet was dropped or cut
  output logic                  lat_stb_o,    // first beat of a packet left
  output logic [LAT_W-1:0]      lat_o         // cycles since its frame arrived
);

  // ---- payload selection ----
  logic [7:0]  idx_q;        // index of the next beat in its frame
  logic        started_q;    // the first payload beat has gone by
  logic        done_q;       // the payload has ended, the frame has not
  logic [15:0] rem_q;

  logic [7:0]  idx;
  logic        sel;
  logic        first;
  logic [2:0]  lo;
  logic [3:0]  nkeep;
  logic [3:0]  avail;
  logic [15:0] rem;
  logic [3:0]  take_n;
  logic        feed;
  logic        feed_last;
  logic        empty_pkt;

  assign idx    = beat_i.sof ? 8'd0 : idx_q;
  assign sel    = beat_valid_i && steer_valid_i && steer_i.to_accel;
  assign first  = sel && !started_q && (idx == {4'd0, steer_i.pay_off[6:3]});
  assign lo     = first ? steer_i.pay_off[2:0] : 3'd0;
  assign nkeep  = keep_count(beat_i.keep);
  assign avail  = (nkeep > {1'b0, lo}) ? (nkeep - {1'b0, lo}) : 4'd0;
  assign rem    = started_q ? rem_q : steer_i.pay_len;
  assign take_n = (rem < 16'(avail)) ? rem[3:0] : avail;
  assign feed   = sel && (started_q || first) && !done_q && (take_n != 4'd0);
  assign feed_last = feed && ((16'(take_n) == rem) || beat_i.last);
  // the frame ended before a single payload byte
  assign empty_pkt = sel && beat_i.last && !started_q && !feed;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      idx_q     <= '0;
      started_q <= 1'b0;
      done_q    <= 1'b0;
      rem_q     <= '0;
    end else if (beat_valid_i) begin
      idx_q <= (idx == 8'hFF) ? 8'hFF : (idx + 8'd1);
      if (beat_i.last) begin
        started_q <= 1'b0;
        done_q    <= 1'b0;
      end else if (feed) begin
        started_q <= 1'b1;
        done_q    <= feed_last;
        rem_q     <= rem - 16'(take_n);
      end
    end
  end

  logic        ra_valid;
  logic [63:0] ra_data;
  logic [7:0]  ra_keep;
  logic        ra_first;
  logic        ra_last;

  realigner u_realigner (
    .clk         (clk),
    .rst_n       (rst_n),
    .in_valid_i  (feed),
    .in_data_i   (beat_i.data),
    .in_first_i  (first),
    .in_last_i   (feed_last),
    .in_off_i    (lo),
    .in_cnt_i    (take_n),
    .out_valid_o (ra_valid),
    .out_data_o  (ra_data),
    .out_keep_o  (ra_keep),
    .out_first_o (ra_first),
    .out_last_o  (ra_last)
  );

  // ---- last-beat hold and verdict ----
  logic        vd_valid_q;
  logic        vd_bad_q;
  logic        lb_valid_q;
  logic [63:0] lb_data_q;
  logic [7:0]  lb_keep_q;
  logic        lb_first_q;
  logic        empty_q;
  // Flow and arrival time of the packet in flight. The steering stage moves
  // on to the next frame before this one's last beat is written.
  logic [FLOW_ID_W-1:0] pkt_flow_q;
  logic [LAT_W-1:0]     pkt_ts_q;

  logic        lb_push;
  assign lb_push = lb_valid_q && vd_valid_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      vd_valid_q <= 1'b0;
      vd_bad_q   <= 1'b0;
      lb_valid_q <= 1'b0;
      lb_data_q  <= '0;
      lb_keep_q  <= '0;
      lb_first_q <= 1'b0;
      empty_q    <= 1'b0;
      pkt_flow_q <= '0;
      pkt_ts_q   <= '0;
    end else begin
      empty_q <= empty_pkt;
      if (first || empty_pkt) begin
        pkt_flow_q <= steer_i.flow_id;
        pkt_ts_q   <= ts_i[LAT_W-1:0];
      end
      if (lb_push) begin
        lb_valid_q <= 1'b0;
        vd_valid_q <= 1'b0;
      end
      if (sel && beat_i.last) begin
        vd_valid_q <= 1'b1;
        vd_bad_q   <= bad_i || empty_pkt;
      end
      if (ra_valid && ra_last) begin
        lb_valid_q <= 1'b1;
        lb_data_q  <= ra_data;
        lb_keep_q  <= ra_keep;
        lb_first_q <= ra_first;
      end else if (empty_q) begin
        lb_valid_q <= 1'b1;
        lb_data_q  <= '0;
        lb_keep_q  <= '0;
        lb_first_q <= 1'b1;
      end
    end
  end

  // ---- FIFO write, with whole-packet drop ----
  typedef struct packed {
    logic [DATA_W-1:0]    data;
    logic [KEEP_W-1:0]    keep;
    logic                 first;
    logic                 last;
    logic                 bad;
    logic [FLOW_ID_W-1:0] flow_id;
    logic [LAT_W-1:0]     ts;
  } entry_t;

  logic             drop_q;       // rest of the current packet is discarded
  entry_t           wr_entry;
  logic             wr_valid;
  logic [CNT_W-1:0] count;
  logic [CNT_W-1:0] free;
  logic             room2;

  logic             req_mid;      // a beat that is not the packet's last
  logic             req_first;
  logic             req_last;

  assign free      = CNT_W'(DEPTH) - count;
  assign room2     = free >= CNT_W'(2);
  assign req_mid   = ra_valid && !ra_last;
  assign req_last  = lb_push;
  assign req_first = req_mid ? ra_first : lb_first_q;

  always_comb begin
    wr_valid         = 1'b0;
    wr_entry         = '0;
    wr_entry.flow_id = pkt_flow_q;
    wr_entry.ts      = pkt_ts_q;
    drop_stb_o       = 1'b0;
    pkt_stb_o        = 1'b0;

    if (req_mid) begin
      wr_entry.data  = ra_data;
      wr_entry.keep  = ra_keep;
      wr_entry.first = ra_first;
      if (!drop_q) begin
        if (room2) begin
          wr_valid = 1'b1;
        end else begin
          drop_stb_o = 1'b1;
          if (!req_first) begin
            // cut the packet: an empty last beat tells the accelerator to
            // discard what it has
            wr_valid       = 1'b1;
            wr_entry.data  = '0;
            wr_entry.keep  = '0;
            wr_entry.last  = 1'b1;
            wr_entry.bad   = 1'b1;
          end
        end
      end
    end else if (req_last) begin
      wr_entry.data  = lb_data_q;
      wr_entry.keep  = lb_keep_q;
      wr_entry.first = lb_first_q;
      wr_entry.last  = 1'b1;
      wr_entry.bad   = vd_bad_q;
      if (!drop_q) begin
        if (!req_first || room2) begin
          wr_valid  = 1'b1;
          pkt_stb_o = 1'b1;
        end else begin
          drop_stb_o = 1'b1;
        end
      end
    end
  end

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      drop_q <= 1'b0;
    end else begin
      if (req_last)                               drop_q <= 1'b0;
      else if (req_mid && !drop_q && !room2)      drop_q <= 1'b1;
    end
  end

  entry_t rd_entry;
  logic   wr_ready;

  fifo #(
    .WIDTH ($bits(entry_t)),
    .DEPTH (DEPTH)
  ) u_fifo (
    .clk        (clk),
    .rst_n      (rst_n),
    .wr_valid_i (wr_valid),
    .wr_ready_o (wr_ready),
    .wr_data_i  (wr_entry),
    .rd_valid_o (m_tvalid_o),
    .rd_ready_i (m_tready_i),
    .rd_data_o  (rd_entry),
    .count_o    (count),
    .empty_o    (),
    .full_o     ()
  );

  assign m_tdata_o = rd_entry.data;
  assign m_tkeep_o = rd_entry.keep;
  assign m_tlast_o = rd_entry.last;
  assign m_tuser_o = rd_entry.last && rd_entry.bad;
  assign m_tflow_o = rd_entry.flow_id;

  // registered: it only feeds a histogram
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      lat_stb_o <= 1'b0;
      lat_o     <= '0;
    end else begin
      lat_stb_o <= m_tvalid_o && m_tready_i && rd_entry.first;
      lat_o     <= cyc_i[LAT_W-1:0] - rd_entry.ts;
    end
  end

`ifndef SYNTHESIS
  a_no_overflow : assert property (@(posedge clk) disable iff (!rst_n)
    wr_valid |-> wr_ready)
    else $error("accel_port: write into a full FIFO");

  // The held last beat of one packet is always gone before the next
  // packet's first beat comes out of the realigner.
  a_hold_free : assert property (@(posedge clk) disable iff (!rst_n)
    !(req_mid && lb_push))
    else $error("accel_port: two packets at the FIFO write in one cycle");

  a_hold_no_overwrite : assert property (@(posedge clk) disable iff (!rst_n)
    ((ra_valid && ra_last) || empty_q) |-> (!lb_valid_q || lb_push))
    else $error("accel_port: held last beat overwritten");

  a_m_stable : assert property (@(posedge clk) disable iff (!rst_n)
    (m_tvalid_o && !m_tready_i) |=> (m_tvalid_o && $stable(m_tdata_o) &&
      $stable(m_tkeep_o) && $stable(m_tlast_o) && $stable(m_tuser_o)))
    else $error("accel_port: m_axis changed while stalled");
`endif

endmodule : accel_port
