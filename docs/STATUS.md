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

- Mutation set: 23 mutations, all killed (`make mutate`).
- Benchmark, synthesis flow, report generator.
- v1 measured, written up and tagged.

## Open

- v2: slow path throughput. Descriptors read ahead, packets overlapped in
  the DMA, a packet buffer memory that can be read while it is written.
- v3: clock period (checksum arithmetic on the input beat).
- v4: to be decided from the v3 reports.
- `docs/img/rx_parser.png` and `docs/img/dma.png` are not drawn yet.

## Reproduce

    . /opt/tools/env.sh        # tools on PATH (this machine)
    make lint
    make test                  # everything, stress last
    make test TEST=test_rings  # one file

## Notes

- Run `make mutate` before `make test`, not after: the mutation runs
  overwrite the test result files that `scripts/report.py --collect` counts.
- Never run mutations while a benchmark or synthesis is running in the same
  tree. They edit the RTL in place.

## Next

1. Finish v2, full regression, benchmark, synthesize the changed blocks.
2. Tag `v2`, then read its reports.
