"""Driver and checker for the parser harness (tb/harness/parse_tb.sv)."""

from cocotb.clock import Clock
from cocotb.triggers import FallingEdge

from models.golden import parse
from models.packets import to_beats
from tbutil import u


async def start(dut, max_len=1518):
    dut.rst_n.value = 0
    dut.en_i.value = 1
    dut.max_len_i.value = max_len
    dut.s_tvalid.value = 0
    dut.s_tdata.value = 0
    dut.s_tkeep.value = 0
    dut.s_tlast.value = 0
    dut.s_tuser.value = 0
    import cocotb
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for _ in range(3):
        await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)


async def send(dut, frame, rng=None, p_idle=0.0, gap=1):
    """Drive one frame and return what the parser and checksum said about it.

    Returned dict: the header fields sampled when hdr_stb pulsed, the beat
    index it pulsed on, and the end-of-frame verdicts.
    """
    beats = to_beats(frame.data)
    res = dict(stb_beat=None, stb_count=0, out=bytearray())
    out_beat = 0
    pending = list(beats)
    done = False
    cycles = 0
    while not done:
        if pending and not (rng and p_idle and rng.random() < p_idle):
            data, keep, last = pending.pop(0)
            dut.s_tdata.value = data
            dut.s_tkeep.value = keep
            dut.s_tlast.value = int(last)
            dut.s_tuser.value = int(last and frame.fcs_err)
            dut.s_tvalid.value = 1
        else:
            dut.s_tvalid.value = 0
        await FallingEdge(dut.clk)
        cycles += 1
        assert cycles < 10000, "frame never came out of the parser"
        if u(dut.hdr_stb):
            res["stb_count"] += 1
            res["stb_beat"] = out_beat
            assert u(dut.beat_valid), "hdr_stb without a beat"
            for f in ("is_ipv4", "is_udp", "frag", "vlan", "steer_ok", "udp_csum_zero",
                      "l4_off", "src_ip", "dst_ip", "src_port", "dst_port", "udp_len"):
                res[f] = u(getattr(dut, f))
        if u(dut.beat_valid):
            n = bin(u(dut.beat_keep)).count("1")
            res["out"] += u(dut.beat_data).to_bytes(8, "little")[:n]
            assert u(dut.beat_sof) == (out_beat == 0)
            if u(dut.beat_last):
                assert u(dut.hdr_valid), "frame ended with no header verdict"
                res["len"] = u(dut.eof_len)
                res["ip_csum_ok"] = u(dut.eof_ip_csum_ok)
                res["len_err"] = u(dut.eof_len_err)
                res["oversize"] = u(dut.eof_oversize)
                res["err"] = u(dut.beat_err)
                # the checksum verdict comes one cycle behind the last beat
                dut.s_tvalid.value = 0
                await FallingEdge(dut.clk)
                assert u(dut.csum_valid), "no checksum verdict after the last beat"
                res["udp_sum_ok"] = u(dut.udp_csum_ok)
                done = True
            out_beat += 1
    for _ in range(gap - 1):
        await FallingEdge(dut.clk)
    return res


def check(frame, res, max_len=1518):
    """Compare a send() result with the golden parse of the same bytes."""
    p = parse(frame.data)
    tag = frame.note or f"{len(frame.data)} bytes"
    assert bytes(res["out"]) == frame.data, f"{tag}: frame bytes changed on the way through"
    assert res["stb_count"] == 1, f"{tag}: hdr_stb pulsed {res['stb_count']} times"
    assert res["len"] == p.n, f"{tag}: length {res['len']} != {p.n}"
    assert res["err"] == int(frame.fcs_err)
    assert res["oversize"] == int(p.n > max_len), f"{tag}: oversize"
    for f, want in (("is_ipv4", p.is_ipv4), ("is_udp", p.is_udp), ("vlan", p.vlan),
                    ("steer_ok", p.steer_ok)):
        assert res[f] == int(want), f"{tag}: {f} = {res[f]}, expected {int(want)}"
    assert res["ip_csum_ok"] == int(p.ip_csum_ok), \
        f"{tag}: ip_csum_ok = {res['ip_csum_ok']}, expected {int(p.ip_csum_ok)}"
    assert res["len_err"] == int(p.len_err), \
        f"{tag}: len_err = {res['len_err']}, expected {int(p.len_err)}"
    if p.is_ipv4:
        assert res["frag"] == int(p.frag), f"{tag}: frag"
        assert res["src_ip"] == p.src_ip and res["dst_ip"] == p.dst_ip, f"{tag}: addresses"
    if p.is_udp:
        assert res["l4_off"] == p.l4, f"{tag}: l4_off {res['l4_off']} != {p.l4}"
        assert res["src_port"] == p.sport and res["dst_port"] == p.dport, f"{tag}: ports"
        assert res["udp_len"] == p.ulen, f"{tag}: udp_len"
        assert res["udp_csum_zero"] == int(p.udp_csum_zero), f"{tag}: udp_csum_zero"
        # the header is settled on the beat that carries its last byte
        assert res["stb_beat"] == (p.l4 + 7) // 8, \
            f"{tag}: header settled on beat {res['stb_beat']}, last header byte is in beat {(p.l4 + 7) // 8}"
        if not p.len_err:
            assert res["udp_sum_ok"] == int(p.udp_sum_ok), \
                f"{tag}: udp sum ok = {res['udp_sum_ok']}, expected {int(p.udp_sum_ok)}"
    return p
