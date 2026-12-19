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

- v2 measured, written up and tagged: descriptor read-ahead, overlapped
  packets, two-port packet buffer. 25 mutations, all killed.

## Open

- v3: clock period. Carry-save checksums and three register stages are
  written and pass the tests in a second worktree; a first synthesis of
  the whole design gives 1.53 ns against 2.83. Not measured or merged yet.
- v4: the limit on open write bursts (see the README's "what limits it
  now").
- `docs/img/rx_parser.png` comes with v3.
- Tags `v1` and `v2` exist only in the local clone: the remote refused tag
  pushes. The commits are in `docs/results.md`; `git tag v1 <commit>`
  recreates them.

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

1. Finish v3: full regression, mutations, benchmark, synthesis of the
   touched blocks, write-up, tag.
2. v4 from the v3 reports.
