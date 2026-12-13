{
  description = "ct: CPU tests (memory latency, shared-memory write bandwidth, ...)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-parts.url = "github:hercules-ci/flake-parts";
    treefmt-nix.url = "github:numtide/treefmt-nix";
    systems.url = "github:nix-systems/default";
    # ring kind, medium uws: WebSocket server library, built from source (not in nixpkgs)
    uwebsockets = { url = "github:uNetworking/uWebSockets/v20.81.0"; flake = false; };
    usockets = { url = "github:uNetworking/uSockets/v0.8.8"; flake = false; };
  };

  outputs =
    inputs@{ self
    , flake-parts
    , ...
    }:
    flake-parts.lib.mkFlake { inherit inputs; } {
      systems = import inputs.systems;

      imports = [
        inputs.treefmt-nix.flakeModule
      ];

      perSystem =
        { config
        , self'
        , pkgs
        , lib
        , ...
        }:
        let
          # --- Configuration ---
          # Available versions: llvmPackages_16, llvmPackages_17, llvmPackages_18, llvmPackages_19, etc.
          llvmVersion = "llvmPackages_21";
          llvmPkgs = pkgs.${llvmVersion};

          # Use the selected LLVM version's stdenv (explicitly libc++ version)
          stdenv = llvmPkgs.libcxxStdenv;

          # Build-time dependencies
          nativeBuildInputs = with pkgs; [
            cmake
            ninja
            pkg-config
            llvmPkgs.libcxxClang
          ] ++ lib.optional (pkgs.stdenv.hostPlatform.isLinux) mold;

          # Python driver (ct/), notebook, tests
          python = pkgs.python3.withPackages (
            ps: with ps; [
              typer
              rich
              pydantic
              pyyaml
              polars
              pyarrow
              plotly
              marimo
              pytest
            ]
          );

          # Run-time dependencies
          buildInputs = with pkgs; [
            # Add libraries here
            llvmPkgs.libcxx
            # ring kind comparison media: Aeron C client + C media driver (aeronmd)
            aeron-cpp
          ];
        in
        {
          # Formatting configuration
          treefmt = {
            projectRootFile = "flake.nix";
            programs = {
              nixpkgs-fmt.enable = true;
              clang-format.enable = true;
              cmake-format.enable = true;
            };
          };

          # Main package definition
          packages.default = stdenv.mkDerivation {
            pname = "ct";
            version = "0.1.0";
            src = ./.;

            inherit nativeBuildInputs buildInputs;

            # Configure CMake to use Ninja (and Mold on Linux)
            cmakeFlags = [ "-GNinja" "-DCT_UWS_SRC=${inputs.uwebsockets}" "-DCT_USOCKETS_SRC=${inputs.usockets}" ]
              ++ lib.optionals pkgs.stdenv.hostPlatform.isLinux [
              "-DCMAKE_EXE_LINKER_FLAGS=-fuse-ld=mold"
              "-DCMAKE_SHARED_LINKER_FLAGS=-fuse-ld=mold"
            ];
          };

          # Development shell
          devShells.default = pkgs.mkShell.override { inherit stdenv; } {
            inputsFrom = [ self'.packages.default ];

            packages = with pkgs; [
              # LSPs and tooling.
              # Only the libc++ wrapper: llvmPkgs.clang is wrapped for GCC's
              # libstdc++ and would shadow it on PATH, compiling against
              # libstdc++ headers while CMake links libc++ (undefined symbols).
              llvmPkgs.libcxxClang
              llvmPkgs.llvm
              llvmPkgs.clang-tools # Includes clangd matching our LLVM version
              cmake-language-server
              bear # For generating compile_commands.json if CMake fails to
              gdb
              lldb
              pahole
              valgrind
              just
              # ct driver + measurement tools
              aeron-cpp # aeronmd on PATH: must match the client library ct-core links
              python
              perf
              strace
              binutils
              ruff
              # hostinv collectors (lscpu, ethtool, ip, dmidecode)
              util-linux
              ethtool
              iproute2
              pciutils
              dmidecode
            ] ++ lib.optional (pkgs.stdenv.hostPlatform.isLinux) mold;

            # The Nix cc-wrapper drops -march=native unless this is set.
            NIX_ENFORCE_NO_NATIVE = 0;
            # uws medium sources (pinned flake inputs)
            CT_UWS_SRC = "${inputs.uwebsockets}";
            CT_USOCKETS_SRC = "${inputs.usockets}";

            shellHook = ''
              export PYTHONPATH="$PWD:$PWD/hostinv''${PYTHONPATH:+:$PYTHONPATH}"
              export PATH="$PWD/bin:$PWD/build:$PATH"
              echo "--- C++ Development Environment ---"
              # Export flags for tools that don't pick up the stdenv automatically
              # Absolute paths, so no other clang on PATH can be picked up.
              export CC=${llvmPkgs.libcxxClang}/bin/clang
              export CXX=${llvmPkgs.libcxxClang}/bin/clang++
              echo "Compiler: $($CXX --version | head -n1)"

              # Generate .clangd to help LSPs find Nix store paths
              bash ./generate_clangd.sh

              # Symlink compile_commands.json if it exists in build directory
              if [ -f build/compile_commands.json ] && [ ! -f compile_commands.json ]; then
                ln -s build/compile_commands.json .
              fi

              # Advice for LSP support
              if [ ! -f compile_commands.json ] && [ ! -d build ]; then
                echo "Tip: Run 'cmake -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON' to generate LSP data."
              fi

              # Suggest installing the pre-commit hook once
              if [ -d .git ] && [ ! -f .git/hooks/pre-commit ]; then
                echo "Tip: Run 'just setup' to install a pre-commit hook that runs nix fmt."
              fi
            '';
          };

          # Check for CI
          checks = {
            formatting = config.treefmt.build.check self;
            build = self'.packages.default;
          };
        };
    };
}
