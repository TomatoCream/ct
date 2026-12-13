# Justfile for the latency benchmark

# Default recipe: build the project
default: build

# Install git hooks (pre-commit runs nix fmt)
setup:
    @mkdir -p .git/hooks
    @cat <<'EOF' > .git/hooks/pre-commit
    #!/bin/sh
    nix fmt
    EOF
    @chmod +x .git/hooks/pre-commit
    @echo "Installed pre-commit hook (runs nix fmt)."

# Configure CMake and generate compile_commands.json
configure:
    cmake -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -GNinja

# Build the project
build: configure
    cmake --build build

# Run the application
run: build
    ./build/main

# Latency sweep: just bench [max_MiB] [cpu]
bench max="512" cpu="0": build
    ./build/main {{max}} {{cpu}}

# Explicitly regenerate LSP files (.clangd and symlink)
# Note: This is also handled automatically by entering the nix shell
lsp: configure
    @if [ -f build/compile_commands.json ]; then \
        ln -sf build/compile_commands.json compile_commands.json; \
    fi
    @./generate_clangd.sh

# Clean build artifacts and generated LSP files
clean:
    rm -rf build build-sanitize
    rm -f compile_commands.json .clangd

# Disassemble the optimized chase loop (check it is one dependent load per hop)
disasm: build
    objdump -d -C -M intel --no-show-raw-insn build/main | awk '/<latency::chase/,/^$/'

# Build with AddressSanitizer + UBSan and run tests
sanitize:
    cmake -B build-sanitize -GNinja \
      -DCMAKE_BUILD_TYPE=Debug \
      -DCMAKE_CXX_FLAGS="-fsanitize=address,undefined -fno-sanitize-recover=all" \
      -DCMAKE_EXE_LINKER_FLAGS="-fsanitize=address"
    cmake --build build-sanitize
    ctest --test-dir build-sanitize --output-on-failure
