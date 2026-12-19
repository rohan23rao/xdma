// Shared parameters and types for nic_dma.
//
// Sizes that a testbench or a larger build may want to change (queues, flow
// entries, FIFO depths) are module parameters whose defaults come from here.
// Widths that packed structs depend on are fixed here.

package nic_pkg;

  // ---- sizes ----
  localparam int unsigned DATA_W        = 64;
  localparam int unsigned KEEP_W        = DATA_W / 8;
  localparam int unsigned ADDR_W        = 64;
  localparam int unsigned CSR_ADDR_W    = 12;

  localparam int unsigned DEF_NUM_Q         = 2;    // RX queues, at most 2**QID_W
  localparam int unsigned QID_W         = 2;
  localparam int unsigned DEF_FLOWS         = 16;   // flow table entries
  localparam int unsigned FLOW_ID_W     = 16;

  localparam int unsigned LEN_W         = 14;   // frame length in bytes, saturating
  localparam int unsigned TS_W          = 32;   // cycle counter carried per packet
  localparam int unsigned PTR_W         = 16;   // free-running ring pointers
  localparam int unsigned STATUS_W      = 11;

  localparam int unsigned DEF_PKT_BUF_WORDS = 2048; // packet buffer, 64-bit words
  localparam int unsigned DEF_PKT_META_DEPTH = 32;  // committed packets waiting for the DMA
  localparam int unsigned DEF_ACCEL_FIFO_DEPTH = 32;
  localparam int unsigned DEF_DESC_FIFO_DEPTH = 16; // descriptors read ahead, per queue
  localparam int unsigned DMA_REC_DEPTH = 16;       // packets between data and completion
  localparam int unsigned SEQ_W         = 16;       // data burst sequence numbers

  localparam int unsigned AXI_ID_W      = 2;
  localparam int unsigned BURST_BEATS   = 16;   // longest AXI burst issued
  localparam logic [AXI_ID_W-1:0] AXI_ID_DATA = 2'd0;
  localparam logic [AXI_ID_W-1:0] AXI_ID_CPL  = 2'd1;

  localparam int unsigned MAX_LEN_RESET = 1518; // bytes as presented, FCS stripped

  // ---- header constants ----
  localparam logic [15:0] ETYPE_IPV4 = 16'h0800;
  localparam logic [15:0] ETYPE_VLAN = 16'h8100;
  localparam logic [7:0]  PROTO_UDP  = 8'd17;
  localparam int unsigned L3_OFF_PLAIN = 14;
  localparam int unsigned L3_OFF_VLAN  = 18;

  // ---- completion status bits ----
  localparam int unsigned ST_IP_CSUM_OK    = 0;  // IPv4 header checksum verified
  localparam int unsigned ST_UDP_CSUM_OK   = 1;  // UDP checksum verified
  localparam int unsigned ST_NOT_IP        = 2;  // no usable IPv4 header
  localparam int unsigned ST_NOT_UDP       = 3;  // not UDP, or a fragment
  localparam int unsigned ST_FCS_ERR       = 4;  // MAC flagged the frame
  localparam int unsigned ST_TRUNC         = 5;  // longer than the buffer, cut
  localparam int unsigned ST_FRAG          = 6;  // IPv4 fragment
  localparam int unsigned ST_UDP_CSUM_NONE = 7;  // UDP checksum field was zero
  localparam int unsigned ST_LEN_ERR       = 8;  // IP or UDP length does not fit the frame
  localparam int unsigned ST_VLAN          = 9;  // 802.1Q tag present
  localparam int unsigned ST_FLOW_HIT      = 10; // matched a flow table entry

  // ---- event counters, in CSR order from 0x040 ----
  localparam int unsigned EV_RX_FRAME      = 0;  // frames accepted
  localparam int unsigned EV_ACCEL_PKT     = 1;  // packets queued for the accelerator
  localparam int unsigned EV_DROP_BUF      = 2;  // dropped: packet buffer full
  localparam int unsigned EV_DROP_NO_DESC  = 3;  // dropped: no descriptor or completion slot
  localparam int unsigned EV_DROP_ACCEL    = 4;  // dropped or cut: accelerator FIFO full
  localparam int unsigned EV_DROP_FCS      = 5;  // dropped: FCS error
  localparam int unsigned EV_DROP_OVERSIZE = 6;  // dropped: longer than MAX_LEN
  localparam int unsigned EV_WR_BEAT       = 7;  // AXI write data beats
  localparam int unsigned EV_RD_BEAT       = 8;  // AXI read data beats
  localparam int unsigned EV_TRUNC         = 9;  // packets cut to their buffer
  localparam int unsigned EV_STALL         = 10; // times the DMA waited for a descriptor
  localparam int unsigned NUM_EV           = 11;

  // One beat of the internal frame stream.
  typedef struct packed {
    logic [DATA_W-1:0] data;
    logic [KEEP_W-1:0] keep;
    logic              last;
    logic              err;    // tuser of the MAC, meaningful with last
    logic              sof;
  } beat_t;

  // Header fields. Each field is final once the byte that carries it has
  // gone by; all of them are final when the parser raises hdr_valid.
  typedef struct packed {
    logic        is_ipv4;       // ethertype 0x0800, version 4, IHL >= 5, 20 bytes present
    logic        is_udp;        // is_ipv4, protocol 17, not a fragment, UDP header present
    logic        frag;
    logic        vlan;
    logic        steer_ok;      // is_udp, lengths consistent, at least one payload byte
    logic        udp_csum_zero; // sender did not compute a UDP checksum
    logic [6:0]  l4_off;        // byte offset of the UDP header
    logic [31:0] src_ip;
    logic [31:0] dst_ip;
    logic [15:0] src_port;
    logic [15:0] dst_port;
    logic [15:0] udp_len;
  } hdr_t;

  // What is known about a frame when its last beat goes by.
  typedef struct packed {
    logic [LEN_W-1:0] len;        // bytes, saturating
    logic             ip_csum_ok;
    logic             len_err;
    logic             oversize;
  } eof_t;

  // Steering result and the header facts later stages need. Valid from the
  // beat that completed the header to the last beat.
  typedef struct packed {
    logic                 to_accel;
    logic [QID_W-1:0]     qid;
    logic [FLOW_ID_W-1:0] flow_id;
    logic                 hit;
    logic                 is_ipv4;
    logic                 is_udp;
    logic                 frag;
    logic                 vlan;
    logic                 udp_csum_zero;
    logic [6:0]           pay_off;   // byte offset of the UDP payload
    logic [15:0]          pay_len;   // UDP payload bytes
  } steer_t;

  // Per-packet record in the packet buffer.
  typedef struct packed {
    logic [LEN_W-1:0]     len;
    logic [QID_W-1:0]     qid;
    logic [FLOW_ID_W-1:0] flow_id;
    logic [STATUS_W-1:0]  status;
    logic [TS_W-1:0]      ts;
  } pkt_meta_t;

  // Descriptor as read from the ring: 16 bytes, little endian.
  //   [63:0] buf_addr   [95:64] buf_len   [127:96] flags
  typedef struct packed {
    logic [31:0] flags;
    logic [31:0] buf_len;
    logic [63:0] buf_addr;
  } desc_t;

  // Descriptor as kept by the hardware after the fetch. buf_len saturates
  // at 2**LEN_W, which no frame reaches.
  typedef struct packed {
    logic [15:0]      cookie;
    logic [LEN_W:0]   buf_len;
    logic [63:0]      buf_addr;
  } dq_t;

  // A packet whose data is on its way to memory and whose completion entry
  // is still to be written.
  typedef struct packed {
    logic [SEQ_W-1:0]     seq_end;   // data bursts queued up to its end
    logic                 trunc;
    logic [15:0]          cookie;
    logic [LEN_W-1:0]     len;
    logic [QID_W-1:0]     qid;
    logic [FLOW_ID_W-1:0] flow_id;
    logic [STATUS_W-1:0]  status;
    logic [TS_W-1:0]      ts;
  } rec_t;

  // Ones' complement add of two 16-bit values, end-around carry folded in.
  function automatic logic [15:0] oc_add(input logic [15:0] a, input logic [15:0] b);
    logic [16:0] s;
    s = {1'b0, a} + {1'b0, b};
    // cannot carry again: the largest sum is 0x1FFFE
    return s[15:0] + {15'd0, s[16]};
  endfunction

  // Fold a wide sum of 16-bit words down to 16 bits.
  function automatic logic [15:0] oc_fold(input logic [19:0] s);
    logic [16:0] f;
    f = {1'b0, s[15:0]} + {13'd0, s[19:16]};
    return oc_add(f[15:0], {15'd0, f[16]});
  endfunction

  function automatic logic [3:0] popcount8(input logic [7:0] k);
    logic [3:0] n;
    n = 4'd0;
    for (int unsigned i = 0; i < 8; i++) n = n + {3'd0, k[i]};
    return n;
  endfunction

endpackage : nic_pkg
