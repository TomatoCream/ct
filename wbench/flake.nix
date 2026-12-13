{
  description = "wbench: the fastest way to write messages into shared memory";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/e5bdc4a41d4c072fe1e3787eaa0320a384741d44";

  outputs =
    { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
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
    in
    {
      devShells.${system}.default = pkgs.mkShell {
        packages = with pkgs; [
          gcc
          cmake
          ninja
          just
          python
          perf
          strace
          binutils
          git
        ];
        # The Nix cc-wrapper drops -march=native unless this is set.
        NIX_ENFORCE_NO_NATIVE = 0;
        shellHook = ''
          export PYTHONPATH="$PWD''${PYTHONPATH:+:$PYTHONPATH}"
          export PATH="$PWD/bin:$PWD/build:$PATH"
        '';
      };
      formatter.${system} = pkgs.nixfmt-rfc-style;
    };
}
