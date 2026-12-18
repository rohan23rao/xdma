// Interrupt coalescing for one queue.
//
// pending is the number of completions software has not consumed: the
// hardware head minus the consumed index software wrote. The interrupt
// fires when
//
//   pending >= cnt_thresh_i, or
//   pending > 0 for timer_thresh_i cycles since the timer was last cleared.
//
// It is a level: once raised it stays up until software writes the consumed
// index. That write also clears the timer, so if entries are still pending
// the timer starts again from the write. A count threshold of 0 or 1 fires
// on the first completion.
//
// Latency: 1 cycle from the head moving to irq_o.
// Critical path: head - tail -> compare with the threshold.

module irq_coalesce
  import nic_pkg::*;
(
  input  logic              clk,
  input  logic              rst_n,

  input  logic              en_i,
  input  logic [PTR_W-1:0]  head_i,
  input  logic [PTR_W-1:0]  tail_i,
  input  logic              tail_wr_i,     // software wrote the consumed index
  input  logic [15:0]       cnt_thresh_i,
  input  logic [15:0]       timer_thresh_i,

  output logic              irq_o
);

  logic [PTR_W-1:0] pending;
  logic [15:0]      timer_q;
  logic             irq_q;
  logic             cnt_hit;
  logic             timer_hit;

  assign pending   = head_i - tail_i;
  assign cnt_hit   = (pending != '0) && (pending >= cnt_thresh_i);
  assign timer_hit = (pending != '0) && (timer_q >= timer_thresh_i);
  assign irq_o     = irq_q;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      timer_q <= '0;
      irq_q   <= 1'b0;
    end else if (!en_i || tail_wr_i) begin
      timer_q <= '0;
      irq_q   <= 1'b0;
    end else begin
      if (pending == '0)            timer_q <= '0;
      else if (timer_q != 16'hFFFF) timer_q <= timer_q + 16'd1;
      if (cnt_hit || timer_hit) irq_q <= 1'b1;
    end
  end

`ifndef SYNTHESIS
  // No interrupt without a reason: it only rises on one of the two rules.
  a_rise_reason : assert property (@(posedge clk) disable iff (!rst_n)
    $rose(irq_q) |-> $past(cnt_hit || timer_hit))
    else $error("irq_coalesce: interrupt rose with neither rule met");

  a_clear : assert property (@(posedge clk) disable iff (!rst_n)
    tail_wr_i |=> !irq_q)
    else $error("irq_coalesce: interrupt survived a consumed-index write");
`endif

endmodule : irq_coalesce
