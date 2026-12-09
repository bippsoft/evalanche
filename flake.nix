{
  description = "Differential fuzzer for the CppNix and Lix evaluators";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { self, nixpkgs }:
    let
      inherit (nixpkgs) lib;

      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
      ];

      forAllSystems = f: lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      project = (lib.importTOML ./pyproject.toml).project;

      # The evaluators under test. Both come from the pinned nixpkgs so that
      # every run uses the same builds, whatever `nix` is on PATH.
      evaluators = pkgs: {
        cppnix = pkgs.nixVersions.latest;
        lix = pkgs.lixPackageSets.latest.lix;
      };

      # `EVALANCHE_PINNED_LIB` is the `lib` that targets use when they do not
      # bring their own. Reproducers fetch the same source as a tarball by
      # its rev and NAR hash.
      evaluatorEnv = pkgs: {
        EVALANCHE_CPPNIX_BIN = "${(evaluators pkgs).cppnix}/bin";
        EVALANCHE_LIX_BIN = "${(evaluators pkgs).lix}/bin";
        EVALANCHE_PINNED_LIB = "${nixpkgs}/lib";
        EVALANCHE_PINNED_REV = nixpkgs.rev;
        EVALANCHE_PINNED_NARHASH = nixpkgs.narHash;
      };

      # A third evaluator for the tests of the comparison core (#46). It is
      # never part of a run.
      thirdEvaluatorEnv = pkgs: {
        EVALANCHE_LIX_2_96_BIN = "${pkgs.lixPackageSets.lix_2_96.lix}/bin";
      };

      dependencies = ps: [ ps.hypothesis ];
    in
    {
      packages = forAllSystems (
        pkgs:
        let
          python3Packages = pkgs.python3Packages;
        in
        {
          evalanche = python3Packages.buildPythonApplication {
            pname = project.name;
            inherit (project) version;
            pyproject = true;

            src = lib.fileset.toSource {
              root = ./.;
              fileset = lib.fileset.unions [
                ./pyproject.toml
                ./README.md
                ./src
              ];
            };

            build-system = [ python3Packages.setuptools ];
            dependencies = dependencies python3Packages;

            # The divergence list ships as JSON, so a run never evaluates
            # `divergences.nix`.
            preBuild = ''
              ${(evaluators pkgs).cppnix}/bin/nix-instantiate --eval --strict --json \
                --store dummy:// src/evalanche/divergences.nix > src/evalanche/divergences.json
            '';

            makeWrapperArgs = lib.flatten (
              lib.mapAttrsToList (name: value: [
                "--set"
                name
                value
              ]) (evaluatorEnv pkgs)
            );

            pythonImportsCheck = [ "evalanche" ];

            passthru = evaluators pkgs;

            meta = {
              inherit (project) description;
              mainProgram = "evalanche";
            };
          };

          default = self.packages.${pkgs.stdenv.hostPlatform.system}.evalanche;

          inherit (evaluators pkgs) cppnix lix;
        }
      );

      devShells = forAllSystems (
        pkgs:
        let
          editable = pkgs.python3Packages.mkPythonEditablePackage {
            pname = project.name;
            inherit (project) version scripts;
            root = "$EVALANCHE_SRC";
            dependencies = dependencies pkgs.python3Packages;
          };
        in
        {
          default = pkgs.mkShell {
            packages = [
              (pkgs.python3.withPackages (ps: [
                editable
                ps.pytest
              ]))
            ];
            env = evaluatorEnv pkgs // thirdEvaluatorEnv pkgs;
            shellHook = ''
              export EVALANCHE_SRC="$PWD/src"
            '';
          };
        }
      );

      checks = forAllSystems (
        pkgs:
        let
          evalanche = self.packages.${pkgs.stdenv.hostPlatform.system}.evalanche;
          # Checks that read the host store, which the darwin sandbox denies.
          hostStore = lib.optionalAttrs pkgs.stdenv.hostPlatform.isDarwin { __noChroot = true; };
          # Run the fuzz loop on the fixtures under both evaluators with the
          # pytest files `tests`, run the reproducers it prints, and replay
          # the corpus it writes. A reproducer fetches the pinned nixpkgs by
          # its NAR hash, so the source is added to a private store first,
          # under the name `fetchTarball` gives it, and nothing is
          # downloaded. `git` builds the `git+file` flake that stands in for
          # a remote flake, and Lix fetches it with `git`.
          fuzzCheck =
            name: tests:
            pkgs.runCommand "evalanche-${name}"
              {
                nativeBuildInputs = [
                  evalanche
                  pkgs.git
                  (pkgs.python3.withPackages (ps: [
                    (ps.toPythonModule evalanche)
                    ps.pytest
                  ]))
                ];
                src = lib.fileset.toSource {
                  root = ./.;
                  fileset = lib.fileset.unions (
                    tests
                    ++ [
                      ./tests/reproduce.py
                      ./tests/catalogue.py
                      ./tests/fixtures/fuzz
                    ]
                  );
                };
                env = evaluatorEnv pkgs;
              }
              ''
                cp -r $src/tests tests
                chmod -R u+w tests
                export HOME=$TMPDIR/home
                export NIX_STORE_DIR=$TMPDIR/store
                export NIX_STATE_DIR=$TMPDIR/state
                export NIX_LOG_DIR=$TMPDIR/log
                export NIX_CONF_DIR=$TMPDIR/conf
                mkdir -p $HOME $NIX_CONF_DIR
                # Locking a flake ref reads the global flake registry, which
                # the sandbox cannot download. CppNix ignores `flake-registry`
                # in a file that does not enable `flakes` itself.
                printf 'experimental-features = nix-command flakes\nflake-registry =\n' > $NIX_CONF_DIR/nix.conf
                ${(evaluators pkgs).cppnix}/bin/nix --extra-experimental-features nix-command \
                  store add --mode nar --name source ${nixpkgs}
                python3 -m pytest -p no:cacheprovider --rootdir "$PWD" ${
                  lib.concatMapStringsSep " " (test: "tests/${baseNameOf test}") tests
                }
                touch $out
              '';
        in
        {
          inherit evalanche;

          # Export every schema fixture under both evaluators and compare it
          # with the expected file. `--store dummy://` keeps evaluation away
          # from the store database and the daemon, so the check needs no
          # state directory and runs in the sandbox.
          schema =
            pkgs.runCommand "evalanche-schema"
              {
                nativeBuildInputs = [ pkgs.jq ];
                src = lib.fileset.toSource {
                  root = ./.;
                  fileset = lib.fileset.unions [
                    ./src/evalanche/schema.nix
                    ./tests/schema
                  ];
                };
              }
              ''
                for fixture in $src/tests/schema/fixtures/*.nix; do
                  name=$(basename $fixture .nix)
                  expr="import $src/src/evalanche/schema.nix { target = { modules = [ $fixture ]; lib = import ${nixpkgs}/lib; }; }"
                  for bin in ${(evaluators pkgs).cppnix}/bin ${(evaluators pkgs).lix}/bin; do
                    echo "$name: $bin"
                    $bin/nix-instantiate --store dummy:// --eval --strict --json -E "$expr" | jq -S . > got.json
                    diff -u $src/tests/schema/expected/$name.json got.json
                  done
                done
                touch $out
              '';

          # Check the built-in constraint table against the pinned lib under
          # both evaluators. `flake.lock` is included so that the test can
          # compare its rev with the rev the table was verified at.
          constraints =
            pkgs.runCommand "evalanche-constraints"
              {
                nativeBuildInputs = [
                  (pkgs.python3.withPackages (ps: [
                    (ps.toPythonModule evalanche)
                    ps.pytest
                  ]))
                ];
                src = lib.fileset.toSource {
                  root = ./.;
                  fileset = lib.fileset.unions [
                    ./flake.lock
                    ./tests/constraints
                    ./tests/test_constraints.py
                  ];
                };
                env = evaluatorEnv pkgs;
              }
              ''
                python3 -m pytest -p no:cacheprovider --rootdir $src $src/tests/test_constraints.py
                touch $out
              '';

          # Check the wording table, the divergence list against its
          # documentation, and the comparison core, and run every
          # divergence probe under both evaluators and the core under a
          # third. Probes use `--store dummy://`, so the check runs in the
          # sandbox.
          divergences =
            pkgs.runCommand "evalanche-divergences"
              {
                nativeBuildInputs = [
                  (pkgs.python3.withPackages (ps: [
                    (ps.toPythonModule evalanche)
                    ps.pytest
                  ]))
                ];
                src = lib.fileset.toSource {
                  root = ./.;
                  fileset = lib.fileset.unions [
                    ./docs/divergences.md
                    ./tests/test_wording.py
                    ./tests/test_divergences.py
                  ];
                };
                env = evaluatorEnv pkgs // thirdEvaluatorEnv pkgs;
              }
              ''
                export HOME=$TMPDIR/home
                python3 -m pytest -p no:cacheprovider --rootdir $src $src/tests/test_wording.py $src/tests/test_divergences.py
                touch $out
              '';

          # Count the references to evaluators by name outside
          # `evaluators.py` against the baseline of the test (#101).
          evaluator-names =
            pkgs.runCommand "evalanche-evaluator-names"
              {
                nativeBuildInputs = [
                  (pkgs.python3.withPackages (ps: [
                    (ps.toPythonModule evalanche)
                    ps.pytest
                  ]))
                ];
                src = lib.fileset.toSource {
                  root = ./.;
                  fileset = lib.fileset.unions [
                    ./src/evalanche
                    ./tests/test_evaluator_names.py
                  ];
                };
              }
              ''
                python3 -m pytest -p no:cacheprovider --rootdir $src $src/tests/test_evaluator_names.py
                touch $out
              '';

          version = pkgs.runCommand "evalanche-version" { } ''
            ${lib.getExe evalanche} --version > $out
            grep -Fx 'evalanche ${project.version}' $out
            grep -Fx 'cppnix: nix (Nix) ${(evaluators pkgs).cppnix.version}' $out
            grep -Fx 'lix: nix (Lix, like Nix) ${(evaluators pkgs).lix.version}' $out
          '';

          # The CLI tests run both evaluators against the fixtures. Loading a
          # flake copies it into a store, so they get a store of their own
          # under the build directory.
          cli =
            pkgs.runCommand "evalanche-cli"
              {
                nativeBuildInputs = [
                  evalanche
                  (pkgs.python3.withPackages (ps: [ ps.pytest ]))
                ];
                src = lib.fileset.toSource {
                  root = ./.;
                  fileset = ./tests;
                };
                env = evaluatorEnv pkgs;
              }
              ''
                cp -r $src/tests tests
                chmod -R u+w tests
                export HOME=$TMPDIR/home
                export NIX_STORE_DIR=$TMPDIR/store
                export NIX_STATE_DIR=$TMPDIR/state
                export NIX_LOG_DIR=$TMPDIR/log
                export NIX_CONF_DIR=$TMPDIR/conf
                mkdir -p $HOME $NIX_CONF_DIR
                python3 -m pytest -p no:cacheprovider --rootdir "$PWD" tests/test_cli.py
                touch $out
              '';

          # The fuzz loop tests, the catalogue rows and the merge
          # catalogue rows run in three checks, so that each one fits the
          # budget from #30 on every platform (#96).
          fuzz = fuzzCheck "fuzz" [
            ./tests/test_fuzz.py
            ./tests/test_merge.py
            ./tests/test_corpus.py
          ];
          catalogue = fuzzCheck "catalogue" [ ./tests/test_catalogue.py ];
          catalogue-merge = fuzzCheck "catalogue-merge" [ ./tests/test_catalogue_merge.py ];

          # Load the hint fixtures, run the fuzz loop with and without
          # hints under both evaluators, and run the reproducers it prints,
          # which fetch the pinned nixpkgs from a private store as `fuzz`
          # does.
          hints =
            pkgs.runCommand "evalanche-hints"
              {
                nativeBuildInputs = [
                  evalanche
                  (pkgs.python3.withPackages (ps: [
                    (ps.toPythonModule evalanche)
                    ps.pytest
                  ]))
                ];
                src = lib.fileset.toSource {
                  root = ./.;
                  fileset = lib.fileset.unions [
                    ./tests/test_hints.py
                    ./tests/fixtures/hints
                    ./tests/reproduce.py
                  ];
                };
                env = evaluatorEnv pkgs;
              }
              ''
                cp -r $src/tests tests
                chmod -R u+w tests
                export HOME=$TMPDIR/home
                export NIX_STORE_DIR=$TMPDIR/store
                export NIX_STATE_DIR=$TMPDIR/state
                export NIX_LOG_DIR=$TMPDIR/log
                export NIX_CONF_DIR=$TMPDIR/conf
                mkdir -p $HOME $NIX_CONF_DIR
                ${(evaluators pkgs).cppnix}/bin/nix --extra-experimental-features nix-command \
                  store add --mode nar --name source ${nixpkgs}
                python3 -m pytest -p no:cacheprovider --rootdir "$PWD" tests/test_hints.py
                touch $out
              '';

          # Fuzz the invalid-mode fixtures under both evaluators and run the
          # reproducers of the near misses they accept, which fetch the
          # pinned nixpkgs from a private store as `fuzz` does.
          invalid =
            pkgs.runCommand "evalanche-invalid"
              {
                nativeBuildInputs = [
                  evalanche
                  (pkgs.python3.withPackages (ps: [
                    (ps.toPythonModule evalanche)
                    ps.pytest
                  ]))
                ];
                src = lib.fileset.toSource {
                  root = ./.;
                  fileset = lib.fileset.unions [
                    ./tests/test_invalid.py
                    ./tests/fixtures/invalid
                    ./tests/reproduce.py
                  ];
                };
                env = evaluatorEnv pkgs;
              }
              ''
                cp -r $src/tests tests
                chmod -R u+w tests
                export HOME=$TMPDIR/home
                export NIX_STORE_DIR=$TMPDIR/store
                export NIX_STATE_DIR=$TMPDIR/state
                export NIX_LOG_DIR=$TMPDIR/log
                export NIX_CONF_DIR=$TMPDIR/conf
                mkdir -p $HOME $NIX_CONF_DIR
                ${(evaluators pkgs).cppnix}/bin/nix --extra-experimental-features nix-command \
                  store add --mode nar --name source ${nixpkgs}
                python3 -m pytest -p no:cacheprovider --rootdir "$PWD" tests/test_invalid.py
                touch $out
              '';

          # Fuzz `configuration` targets, dotted fragments and `--select`
          # under both evaluators, and run a reproducer. The targets are
          # `evalModules` results built with the pinned lib, and one is a
          # NixOS configuration from the pinned nixpkgs source, so nothing
          # is downloaded. A dotted fragment locks a flake whose `nixpkgs`
          # input is that source.
          configuration =
            pkgs.runCommand "evalanche-configuration"
              {
                nativeBuildInputs = [
                  evalanche
                  (pkgs.python3.withPackages (ps: [
                    (ps.toPythonModule evalanche)
                    ps.pytest
                  ]))
                ];
                src = lib.fileset.toSource {
                  root = ./.;
                  fileset = lib.fileset.unions [
                    ./tests/test_configuration.py
                    ./tests/fixtures/configuration
                    ./tests/reproduce.py
                  ];
                };
                env = evaluatorEnv pkgs;
              }
              ''
                cp -r $src/tests tests
                chmod -R u+w tests
                export HOME=$TMPDIR/home
                export NIX_STORE_DIR=$TMPDIR/store
                export NIX_STATE_DIR=$TMPDIR/state
                export NIX_LOG_DIR=$TMPDIR/log
                export NIX_CONF_DIR=$TMPDIR/conf
                mkdir -p $HOME $NIX_CONF_DIR
                printf 'experimental-features = nix-command flakes\nflake-registry =\n' > $NIX_CONF_DIR/nix.conf
                ${(evaluators pkgs).cppnix}/bin/nix --extra-experimental-features nix-command \
                  store add --mode nar --name source ${nixpkgs}
                python3 -m pytest -p no:cacheprovider --rootdir "$PWD" tests/test_configuration.py
                touch $out
              '';

          # Draw generated modules for every fixture schema and check under
          # both evaluators that each value passes its type. The evaluations
          # read the host store and need only a state directory of their own.
          # The darwin sandbox denies the evaluators the host store, which
          # they `stat` on opening, so this and `harness` run outside it on
          # darwin, which needs `sandbox = relaxed`.
          strategies =
            pkgs.runCommand "evalanche-strategies"
              (
                hostStore
                // {
                  nativeBuildInputs = [
                    (pkgs.python3.withPackages (ps: [
                      (ps.toPythonModule evalanche)
                      ps.pytest
                    ]))
                  ];
                  src = lib.fileset.toSource {
                    root = ./.;
                    fileset = lib.fileset.unions [
                      ./tests/test_strategies.py
                      ./tests/strategies
                      ./tests/schema/fixtures
                      ./tests/constraints/fixture.nix
                    ];
                  };
                  env = evaluatorEnv pkgs;
                }
              )
              ''
                export NIX_STATE_DIR=$TMPDIR/state
                python3 -m pytest -p no:cacheprovider --rootdir $src $src/tests/test_strategies.py
                touch $out
              '';

          # The harness and outcome tests run both evaluators. They read the
          # host store and need only a state directory of their own. The
          # budget tests read the memory fixtures and this host's memory. The
          # export tests run no evaluator.
          harness =
            pkgs.runCommand "evalanche-harness"
              (
                hostStore
                // {
                  nativeBuildInputs = [
                    (pkgs.python3.withPackages (ps: [
                      (ps.toPythonModule evalanche)
                      ps.pytest
                    ]))
                  ];
                  src = lib.fileset.toSource {
                    root = ./.;
                    fileset = lib.fileset.unions [
                      ./tests/test_harness.py
                      ./tests/test_outcome.py
                      ./tests/test_budget.py
                      ./tests/test_export.py
                      ./tests/fixtures/memory
                    ];
                  };
                  env = evaluatorEnv pkgs;
                }
              )
              ''
                export NIX_STATE_DIR=$TMPDIR/state
                python3 -m pytest -p no:cacheprovider --rootdir $src $src/tests/test_harness.py $src/tests/test_outcome.py $src/tests/test_budget.py $src/tests/test_export.py
                touch $out
              '';
        }
      );

      formatter = forAllSystems (pkgs: pkgs.nixfmt);
    };
}
