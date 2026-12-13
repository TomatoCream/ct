# ct: CPU tests. Run inside `nix develop` (direnv enters it automatically).

# Default recipe: build
default: build

# Install git hooks (pre-commit runs nix fmt)
setup:
    @mkdir -p .git/hooks
    @cat <<'HOOK' > .git/hooks/pre-commit
    #!/bin/sh
    nix fmt
    HOOK
    @chmod +x .git/hooks/pre-commit
    @echo "Installed pre-commit hook (runs nix fmt)."

# Configure CMake and generate compile_commands.json
configure:
    cmake -B build -GNinja -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXPORT_COMPILE_COMMANDS=ON

# Build ct-core, the C++ tests and the hostinv self-test probe
build: configure
    cmake --build build
    @just -f hostinv/justfile -d hostinv probe >/dev/null

# C++ tests (CTest, incl. disassembly check) + pytest (ct incl. smoke end to end, hostinv)
test: build
    ctest --test-dir build --output-on-failure
    python3 -m pytest -q tests_py
    cd hostinv && python3 -m pytest -q tests -m "not live"

# ruff over ct and hostinv
lint:
    ruff check hostinv/hostinv hostinv/tests ct/inventory.py ct/pack.py

# Every test kind end to end, < 10 s
smoke: build
    ct run testsuites/000_mix_smoke.yaml

# Run a testsuite: just run testsuites/001_0x1_latency.yaml
run SUITE: build
    ct run {{SUITE}}

# What a testsuite would run and skip, and how long it takes
plan SUITE: build
    ct plan {{SUITE}}

# Results table: just show results/latency
show DIR: build
    ct show {{DIR}}

# marimo notebook over results/
notebook:
    marimo edit notebooks/ct.py

# marimo notebook for the ring + c2c kinds (plan 004 panels 1-8)
ring-notebook:
    marimo edit notebooks/ring.py

# Core-to-core floor: just c2c (lines x placement + the all-pairs matrix)
c2c: build
    ct run testsuites/004_1x1_c2c.yaml

# Every shipped suite on this machine, one results folder (results/all), ~21 min
all: build
    ct run testsuites/011_mix_all.yaml

# All ring suites (004 .. 010), floor first
ring: build
    for s in testsuites/00[4-9]_*.yaml testsuites/010_*.yaml; do ct run $s; done

# Node agent in the foreground (ct run spawns one itself when none listens): just agent 7000
agent PORT="7000": build
    ct agent --port {{PORT}}

# Placement this host gives each ring / c2c placement name
topology: build
    ct topology

# Host facts + warnings with fixes
host: build
    ct host

# This machine's full inventory (hostinv), with the self-test probe: just inventory /tmp/inv
inventory DIR="inventory": build
    hostinv collect --out {{DIR}} --self-test

# Save this machine's DIMM details once (asks for sudo); every inventory includes them after
dimms:
    hostinv dimms

# Package results into one self-contained archive: just pack results/latency results/write-ring
pack +DIRS:
    ct pack {{DIRS}} --out dist

# Disassembly of a hot loop: just disasm avx512_nt | just disasm chase
disasm NAME: build
    objdump -d -C -M intel --no-show-raw-insn build/ct-core | awk '/<(ct_write_{{NAME}}|latency::{{NAME}}\(.*\))>:/,/^$/'

# Explicitly regenerate LSP files (.clangd and symlink)
lsp: configure
    @if [ -f build/compile_commands.json ]; then \
        ln -sf build/compile_commands.json compile_commands.json; \
    fi
    @./generate_clangd.sh

# Build with AddressSanitizer + UBSan and run the C++ tests
sanitize:
    cmake -B build-sanitize -GNinja \
      -DCMAKE_BUILD_TYPE=Debug \
      -DCMAKE_CXX_FLAGS="-fsanitize=address,undefined -fno-sanitize-recover=all" \
      -DCMAKE_EXE_LINKER_FLAGS="-fsanitize=address"
    cmake --build build-sanitize
    ctest --test-dir build-sanitize --output-on-failure -E disasm

# Clean build artifacts and generated LSP files
clean:
    rm -rf build build-sanitize build-tsan
    rm -f compile_commands.json .clangd

# Ring tests under ThreadSanitizer (separate build dir)
tsan:
    cmake -B build-tsan -GNinja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCT_NATIVE=ON \
      -DCMAKE_CXX_FLAGS="-fsanitize=thread -g" -DCMAKE_EXE_LINKER_FLAGS="-fsanitize=thread"
    cmake --build build-tsan --target test_ring
    CT_RING_MSGS=300000 TSAN_OPTIONS=halt_on_error=1 ./build-tsan/test_ring
