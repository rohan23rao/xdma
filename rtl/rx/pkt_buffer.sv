// Packet buffer: store-and-forward FIFO between the frame stream and the DMA.
//
// Frames are written into a two-port SRAM as they arrive, before anyone
// knows whether they will be kept. The verdict comes with the last beat. A
// kept frame moves the commit pointer past itself and pushes one record into
// the metadata FIFO; any other frame moves the write pointer back to the
// commit pointer, so nothing of it is ever visible to the read side.
//
// The input cannot wait. If the SRAM or the metadata FIFO is full the frame
// is dropped whole and drop_full_stb_o pulses (only for frames that were to
// be kept).
//
// The SRAM has a write port and a read port. Writes never wait, and reads
// do not wait for writes: a word is read in any cycle the output FIFO has
// room for it. rd_valid_o / rd_ready_i is an ordinary stream.
//
// The two ports never meet on one address. A read is always below the
// commit pointer and a write at or above it, and when the two wrap onto the
// same slot the buffer is full and the write is refused.
//
// Each word is 65 bits: 64 of data and a last flag.
//
// Latency: a frame is readable 1 cycle after its last beat; first word out
// 2 cycles after that (SRAM read, output FIFO).
// Throughput: write 1 beat per cycle and read 1 word per cycle, at the same
// time.
// Critical path: pointers -> full compare -> SRAM write enable.

module pkt_buffer
  import nic_pkg::*;
#(
  parameter  int unsigned WORDS      = nic_pkg::DEF_PKT_BUF_WORDS,
  parameter  int unsigned META_DEPTH = nic_pkg::DEF_PKT_META_DEPTH,
  localparam int unsigned AW         = $clog2(WORDS)
) (
  input  logic              clk,
  input  logic              rst_n,

  input  logic              beat_valid_i,
  input  beat_t             beat_i,
  input  logic              commit_i,        // with beat_i.last: keep the frame
  input  pkt_meta_t         meta_i,          // with beat_i.last
  output logic              drop_full_stb_o,

  output logic              meta_valid_o,
  input  logic              meta_ready_i,
  output pkt_meta_t         meta_o,

  output logic              rd_valid_o,
  input  logic              rd_ready_i,
  output logic [DATA_W-1:0] rd_data_o,
  output logic              rd_last_o,

  output logic [AW:0]       level_o          // words in use, uncommitted included
);

  localparam int unsigned OUT_DEPTH = 4;
  localparam int unsigned SRAM_W    = DATA_W + 1;

  logic [AW:0] wr_ptr_q;
  logic [AW:0] commit_ptr_q;
  logic [AW:0] rd_ptr_q;
  logic        ovf_q;

  logic        ovf_c;
  logic        full;
  logic        do_wr;
  logic        ovf_n;
  logic [AW:0] wr_ptr_n;
  logic        meta_wr_ready;
  logic        keep;

  assign level_o  = wr_ptr_q - rd_ptr_q;
  assign full     = (level_o == (AW + 1)'(WORDS));
  assign ovf_c    = beat_i.sof ? 1'b0 : ovf_q;
  assign do_wr    = beat_valid_i && !ovf_c && !full;
  assign ovf_n    = ovf_c || (beat_valid_i && full);
  assign wr_ptr_n = do_wr ? (wr_ptr_q + (AW + 1)'(1)) : wr_ptr_q;
  assign keep     = beat_valid_i && beat_i.last && commit_i && !ovf_n && meta_wr_ready;

  assign drop_full_stb_o = beat_valid_i && beat_i.last && commit_i && !keep;

  // ---- read side ----
  logic                     avail;
  logic                     pend_q;       // a read is in the SRAM
  logic [2:0]               out_count;
  logic                     rd_issue;
  logic                     out_wr_ready;
  logic [SRAM_W-1:0]        sram_rdata;

  assign avail    = (commit_ptr_q != rd_ptr_q);
  // a word already in the SRAM output counts against the output FIFO
  assign rd_issue = avail && ((out_count + {2'b00, pend_q}) < 3'(OUT_DEPTH));

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      wr_ptr_q     <= '0;
      commit_ptr_q <= '0;
      rd_ptr_q     <= '0;
      ovf_q        <= 1'b0;
      pend_q       <= 1'b0;
    end else begin
      pend_q <= rd_issue;
      if (rd_issue) rd_ptr_q <= rd_ptr_q + (AW + 1)'(1);
      if (beat_valid_i) begin
        ovf_q <= ovf_n;
        if (beat_i.last) begin
          if (keep) begin
            wr_ptr_q     <= wr_ptr_n;
            commit_ptr_q <= wr_ptr_n;
          end else begin
            wr_ptr_q <= commit_ptr_q;
          end
        end else begin
          wr_ptr_q <= wr_ptr_n;
        end
      end
    end
  end

  sram_1r1w #(
    .WIDTH (SRAM_W),
    .DEPTH (WORDS)
  ) u_sram (
    .clk     (clk),
    .we_i    (do_wr),
    .waddr_i (wr_ptr_q[AW-1:0]),
    .wdata_i ({beat_i.last, beat_i.data}),
    .re_i    (rd_issue),
    .raddr_i (rd_ptr_q[AW-1:0]),
    .rdata_o (sram_rdata)
  );

  fifo #(
    .WIDTH (DATA_W + 1),
    .DEPTH (OUT_DEPTH)
  ) u_out_fifo (
    .clk        (clk),
    .rst_n      (rst_n),
    .wr_valid_i (pend_q),
    .wr_ready_o (out_wr_ready),
    .wr_data_i  (sram_rdata),
    .rd_valid_o (rd_valid_o),
    .rd_ready_i (rd_ready_i),
    .rd_data_o  ({rd_last_o, rd_data_o}),
    .count_o    (out_count),
    .empty_o    (),
    .full_o     ()
  );

  fifo #(
    .WIDTH ($bits(pkt_meta_t)),
    .DEPTH (META_DEPTH)
  ) u_meta_fifo (
    .clk        (clk),
    .rst_n      (rst_n),
    .wr_valid_i (keep),
    .wr_ready_o (meta_wr_ready),
    .wr_data_i  (meta_i),
    .rd_valid_o (meta_valid_o),
    .rd_ready_i (meta_ready_i),
    .rd_data_o  (meta_o),
    .count_o    (),
    .empty_o    (),
    .full_o     ()
  );

`ifndef SYNTHESIS
  // A dropped frame leaves nothing behind: every frame starts writing at
  // the commit pointer.
  a_clean_start : assert property (@(posedge clk) disable iff (!rst_n)
    (beat_valid_i && beat_i.sof) |-> (wr_ptr_q == commit_ptr_q))
    else $error("pkt_buffer: frame starts with uncommitted words in the buffer");

  // The read side never reaches into a frame that is not committed.
  a_read_committed : assert property (@(posedge clk) disable iff (!rst_n)
    rd_issue |-> (commit_ptr_q != rd_ptr_q))
    else $error("pkt_buffer: read past the commit pointer");

  a_ports_apart : assert property (@(posedge clk) disable iff (!rst_n)
    (do_wr && rd_issue) |-> (wr_ptr_q[AW-1:0] != rd_ptr_q[AW-1:0]))
    else $error("pkt_buffer: read and write on the same word");

  a_out_fifo_room : assert property (@(posedge clk) disable iff (!rst_n)
    pend_q |-> out_wr_ready)
    else $error("pkt_buffer: SRAM word arrived with the output FIFO full");

  a_level_bound : assert property (@(posedge clk) disable iff (!rst_n)
    level_o <= (AW + 1)'(WORDS))
    else $error("pkt_buffer: level above capacity");
`endif

endmodule : pkt_buffer
