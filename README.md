# latency

Measures L1 / L2 / L3 / DRAM load latency by pointer chasing.

Each buffer is split into 64-byte cache lines, which are linked into one random
cycle, so every load depends on the previous one and lands on a new line.
Buffers are 2 MiB aligned and advised for transparent huge pages (fewer TLB
misses). The thread is pinned to one CPU. Each size gets one warmup pass,
then the best of 3 timed runs of 8M hops (`CLOCK_MONOTONIC_RAW`).

```sh
nix develop
just bench            # 4 KiB .. 512 MiB on cpu 0
just bench 1024 2     # up to 1 GiB, pinned to cpu 2
ctest --test-dir build --output-on-failure
```

For steadier numbers: `sudo cpupower frequency-set -g performance`.

Code: `src/latency.hpp` (API), `src/app.cpp` (allocate, build cycle, chase,
time), `src/main.cpp` (sweep and output).
