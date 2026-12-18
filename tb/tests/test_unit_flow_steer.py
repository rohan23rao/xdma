"""flow_steer: table access, exact match, optional source match, lowest index
wins, and the decision leaves with the beat that completed the header."""

import random

import cocotb
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge

from models.golden import FlowEntry
from runner import rtl, run
from tbutil import u

FLOWS = 16


def pack_hdr(*, dst_ip=0, dst_port=0, src_ip=0, steer_ok=1, is_udp=1, is_ipv4=1,
             l4_off=34, udp_len=108, src_port=0, vlan=0, frag=0, csum_zero=0) -> int:
    """nic_pkg::hdr_t, most significant field first."""
    v = 0
    for val, width in ((is_ipv4, 1), (is_udp, 1), (frag, 1), (vlan, 1), (steer_ok, 1),
                       (csum_zero, 1), (l4_off, 7), (src_ip, 32), (dst_ip, 32),
                       (src_port, 16), (dst_port, 16), (udp_len, 16)):
        v = (v << width) | (val & ((1 << width) - 1))
    return v


def unpack_steer(v: int) -> dict:
    """nic_pkg::steer_t."""
    out = {}
    for name, width in reversed((("to_accel", 1), ("qid", 2), ("flow_id", 16), ("hit", 1),
                                 ("is_ipv4", 1), ("is_udp", 1), ("frag", 1), ("vlan", 1),
                                 ("udp_csum_zero", 1), ("pay_off", 7), ("pay_len", 16))):
        out[name] = v & ((1 << width) - 1)
        v >>= width
    return out


async def start(dut):
    dut.rst_n.value = 0
    for n in ("tbl_we_i", "tbl_idx_i", "tbl_word_i", "tbl_wdata_i", "default_q_i",
              "beat_valid_i", "beat_i", "hdr_valid_i", "hdr_stb_i", "hdr_i", "eof_i", "ts_i"):
        getattr(dut, n).value = 0
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for _ in range(3):
        await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)


async def tbl_write(dut, idx, word, data):
    dut.tbl_we_i.value = 1
    dut.tbl_idx_i.value = idx
    dut.tbl_word_i.value = word
    dut.tbl_wdata_i.value = data
    await FallingEdge(dut.clk)
    dut.tbl_we_i.value = 0


async def program(dut, idx, e: FlowEntry):
    await tbl_write(dut, idx, 3, 0)
    await tbl_write(dut, idx, 0, e.dst_ip)
    await tbl_write(dut, idx, 1, e.src_ip)
    await tbl_write(dut, idx, 2, e.dst_port)
    await tbl_write(dut, idx, 3, e.word3())


async def lookup(dut, **kw) -> dict:
    """Present a header for one cycle and return the registered decision."""
    dut.hdr_i.value = pack_hdr(**kw)
    dut.hdr_stb_i.value = 1
    dut.hdr_valid_i.value = 1
    dut.beat_valid_i.value = 1
    await FallingEdge(dut.clk)
    dut.hdr_stb_i.value = 0
    dut.hdr_valid_i.value = 0
    dut.beat_valid_i.value = 0
    assert u(dut.steer_valid_o) and u(dut.beat_valid_o), \
        "the decision did not leave with the beat"
    s = unpack_steer(u(dut.steer_o))
    s["hit_stb"] = u(dut.hit_stb_o)
    s["hit_idx"] = u(dut.hit_idx_o)
    await FallingEdge(dut.clk)
    assert not u(dut.steer_valid_o)
    return s


@cocotb.test()
async def test_table_readback(dut):
    """Every word of every entry reads back what was written."""
    await start(dut)
    rng = random.Random(40)
    model = {}
    for idx in range(FLOWS):
        for word in range(4):
            data = rng.getrandbits(32)
            await tbl_write(dut, idx, word, data)
            mask = (0xFFFFFFFF, 0xFFFFFFFF, 0xFFFF, 0xFFFF0037)[word]
            model[(idx, word)] = data & mask
    for (idx, word), want in model.items():
        dut.tbl_idx_i.value = idx
        dut.tbl_word_i.value = word
        await FallingEdge(dut.clk)
        assert u(dut.tbl_rdata_o) == want, f"entry {idx} word {word}"


@cocotb.test()
async def test_match_and_action(dut):
    """Each entry matches its own key and returns its own action."""
    await start(dut)
    rng = random.Random(41)
    dut.default_q_i.value = 1
    entries = []
    for idx in range(FLOWS):
        e = FlowEntry(dst_ip=rng.getrandbits(32), dst_port=rng.getrandbits(16),
                      to_accel=bool(idx & 1), queue=idx % 4, flow_id=0x100 + idx)
        entries.append(e)
        await program(dut, idx, e)
    for idx, e in enumerate(entries):
        s = await lookup(dut, dst_ip=e.dst_ip, dst_port=e.dst_port, src_ip=rng.getrandbits(32))
        assert s["hit"] and s["hit_stb"] and s["hit_idx"] == idx
        assert s["to_accel"] == int(e.to_accel) and s["qid"] == e.queue
        assert s["flow_id"] == e.flow_id
        # one bit off in the address or the port is a miss
        for kw in (dict(dst_ip=e.dst_ip ^ (1 << rng.randrange(32)), dst_port=e.dst_port),
                   dict(dst_ip=e.dst_ip, dst_port=e.dst_port ^ (1 << rng.randrange(16)))):
            s = await lookup(dut, **kw)
            assert not s["hit"] and not s["hit_stb"] and not s["to_accel"]
            assert s["qid"] == 1 and s["flow_id"] == 0, "a miss goes to the default queue"


@cocotb.test()
async def test_source_match(dut):
    """match_src narrows an entry to one source address; without it the
    source is ignored. The destination port, not the source port, is the key."""
    await start(dut)
    await program(dut, 3, FlowEntry(dst_ip=0x0A000001, dst_port=4000, src_ip=0x0A0000FE,
                                    match_src=True, to_accel=True, flow_id=7))
    await program(dut, 5, FlowEntry(dst_ip=0x0A000002, dst_port=4000, src_ip=0x0A0000FE,
                                    match_src=False, queue=1, flow_id=9))
    assert (await lookup(dut, dst_ip=0x0A000001, dst_port=4000, src_ip=0x0A0000FE))["flow_id"] == 7
    assert not (await lookup(dut, dst_ip=0x0A000001, dst_port=4000, src_ip=0x0A0000FD))["hit"]
    assert (await lookup(dut, dst_ip=0x0A000002, dst_port=4000, src_ip=0x12345678))["flow_id"] == 9
    # a frame from port 4000 to another port is not a match
    assert not (await lookup(dut, dst_ip=0x0A000002, dst_port=4001, src_port=4000))["hit"]


@cocotb.test()
async def test_lowest_index_wins(dut):
    """Two entries with the same key: the lower index decides. Clearing its
    valid bit hands the flow to the other."""
    await start(dut)
    for idx, fid in ((9, 0x99), (4, 0x44), (12, 0xCC)):
        await program(dut, idx, FlowEntry(dst_ip=0xC0A80001, dst_port=53, queue=idx % 4,
                                          flow_id=fid))
    s = await lookup(dut, dst_ip=0xC0A80001, dst_port=53)
    assert s["hit_idx"] == 4 and s["flow_id"] == 0x44
    await tbl_write(dut, 4, 3, 0)
    s = await lookup(dut, dst_ip=0xC0A80001, dst_port=53)
    assert s["hit_idx"] == 9 and s["flow_id"] == 0x99


@cocotb.test()
async def test_only_steerable_udp_matches(dut):
    """A header the parser did not mark steerable never matches, whatever its
    bytes say. Payload offset and length are passed on."""
    await start(dut)
    await program(dut, 0, FlowEntry(dst_ip=0, dst_port=0, to_accel=True, flow_id=1))
    assert (await lookup(dut, dst_ip=0, dst_port=0))["hit"]
    s = await lookup(dut, dst_ip=0, dst_port=0, steer_ok=0, is_udp=0)
    assert not s["hit"] and not s["to_accel"] and not s["is_udp"]
    s = await lookup(dut, dst_ip=0, dst_port=0, l4_off=78, udp_len=1000, vlan=1, csum_zero=1)
    assert s["pay_off"] == 86 and s["pay_len"] == 992 and s["vlan"] and s["udp_csum_zero"]


@cocotb.test()
async def test_decision_holds_for_the_frame(dut):
    """The decision stays put while the frame's later beats go through."""
    await start(dut)
    await program(dut, 2, FlowEntry(dst_ip=5, dst_port=6, to_accel=True, flow_id=0x55))
    dut.hdr_i.value = pack_hdr(dst_ip=5, dst_port=6)
    dut.hdr_stb_i.value = 1
    dut.hdr_valid_i.value = 1
    dut.beat_valid_i.value = 1
    await FallingEdge(dut.clk)
    dut.hdr_stb_i.value = 0
    first = u(dut.steer_o)
    # the parser's fields are only promised stable until the frame ends, but
    # the table may be rewritten under a frame in flight
    await tbl_write(dut, 2, 3, 0)
    for _ in range(5):
        await FallingEdge(dut.clk)
        assert u(dut.steer_valid_o) and u(dut.steer_o) == first
    dut.hdr_valid_i.value = 0
    dut.beat_valid_i.value = 0
    await FallingEdge(dut.clk)
    assert not u(dut.steer_valid_o)


@pytest.mark.unit
def test_flow_steer():
    run(toplevel="flow_steer", test_module="test_unit_flow_steer",
        sources=rtl("rx/flow_steer"), parameters={"FLOWS": FLOWS})
