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

- v3 measured, written up and tagged: carry-save checksums and three
  register stages, 2.83 to 1.53 ns.

## Open

- v4: completion entries that are neighbours in the ring share a write
  burst, one staged burst per queue. Written in a second worktree, passes
  the DMA, ring, system and error tests there. Full regression, mutations
  and measurement still to do.
- Tags `v1` to `v3` exist only in the local clone: the remote refused tag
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

1. Finish v4: full regression, mutations, benchmark, synthesis of
   `dma_top` and `nic_top`, write-up, tag.
2. Final pass over the docs against the code.
