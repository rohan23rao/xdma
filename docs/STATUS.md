# Status

Working notes, kept current after every milestone. Deleted when everything
is done.

## Done

- Repo skeleton, lint flow (`make lint`), cocotb runner.
- v1 RTL: parser, checksum, flow table, realigner, accelerator port, packet
  buffer, descriptor fetch, write engine, completion writer, CSR block,
  interrupt coalescing, top level.
- Testbench models (frame builder, golden model, AXI memory, host driver,
  coverage).
- Unit tests: fifo, sram, checksum, realigner, flow table, packet buffer,
  interrupt coalescing. Parser tests.
- System tests on `nic_top`: random mix paced and at wire rate, accelerator
  backpressure, DMA splitting and limits, rings, interrupts, truncation,
  error injection.
- Stress: coverage closure (84 of 90 bins, 6 documented unreachable) and
  4 soak seeds of 26000 frames each.

## Open

- Mutation run (`scripts/mutations.py` still to be adapted).
- `tb/tests/bench_system.py`, `scripts/report.py`.
- Synthesis flow in `syn/` still has the names of the project it was copied
  from.
- v1 results, then iterations v2 to v4.
- README and `docs/`.

## Reproduce

    . /opt/tools/env.sh        # tools on PATH (this machine)
    make lint
    make test                  # everything, stress last
    make test TEST=test_rings  # one file

## Next

1. Mutations.
2. Benchmark and synthesis for v1, tag `v1`.
3. Read the reports, pick the first change.
