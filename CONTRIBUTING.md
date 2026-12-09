# Contributing

## Checks

`nix flake check` builds every check in the build sandbox, and
`nix develop -c pytest tests` runs the same tests outside it. Two variables
enable tests that the sandbox cannot run.

- **`EVALANCHE_NETWORK=1`** reads a flake on GitHub at a fixed rev.
- **`EVALANCHE_HOST=1`** runs `tests/test_host.py`, which needs a real host.
  It runs an evaluator under `cgroup_wrapper` on Linux, which needs a
  systemd user manager, and points a host `store =` setting and
  `NIX_REMOTE` at a chroot store.

The `Build` workflow runs every flake check on `ubuntu-24.04`,
`ubuntu-24.04-arm` and `macos-15`, and the test suite with both variables
against a CppNix and a Lix host daemon on `ubuntu-24.04`.

## Evaluators

Core features are evaluator-agnostic. They follow the Nix language and the
module system as documented, not the behaviour of one evaluator's
implementation. Documented means the Nix reference manual. Where the
manuals of the evaluators disagree or are silent, `differential` reports
the difference instead of choosing a side. Two messages that the wording
table pairs count as agreement, and a difference listed in the divergence
list is counted as a known divergence and not signed.

Knowledge about particular evaluators, such as their names, binaries,
families, wording differences and known divergences, lives in
`src/evalanche/evaluators.py` and the tables it owns. The wording table in
`src/evalanche/wording.py` and the divergence list in
`src/evalanche/divergences.nix` are still separate files, and #65 moves
them, or at least their family keys, under `evaluators.py`.

CppNix still acts as the reference in these places. Each is a current gap
tracked in #65, not intended behaviour.

- **`valid-input` and `merge`** search on CppNix alone and evaluate the
  other evaluators only on the shrunk failures. #65 decides that they
  search on every evaluator in the list.
- **Schema export** runs under every evaluator and takes the schema of the
  first evaluator in the list as its reference (#85), which is CppNix in
  the order of `EVALUATORS`. Target loading uses the same evaluator.
- **Hints** are read and resolved under CppNix.
- **Divergence list**: without the `divergences.json` that the package
  build writes, `src/evalanche/divergences.py` evaluates `divergences.nix`
  with CppNix. The probes themselves run under both pinned evaluators in
  the `divergences` flake check.
- **`merge` derived paths**: the walk of input derivations reads both sides
  from the CppNix store (#63).

Evaluators are therefore not named outside `src/evalanche/evaluators.py`.
Code works over the evaluator list, `cli.evaluators(args)` or `EVALUATORS`,
and does not refer to a particular evaluator by its name, its constant or
its environment variable.

`tests/test_evaluator_names.py` counts such references in the Python and
Nix files under `src/evalanche`, in each function, against a baseline that
records the references #65 has yet to remove. A count above its baseline
fails and lists the references of that function. A count below it also
fails, until the baseline is lowered to match. `wording.py` and
`divergences.nix` are exempt until #65 moves their family keys.

## Commits

A commit subject starts with a verb in Title Case and ends in a period.
`+` joins independent items in one subject, as in
`Add Hints + expected-error Class + Hint Records.` The body names the files
touched.

## Signing and landing

Every commit on `main` is signed by a key under `keys/`. The
`Commit signatures` job of the `Build` workflow verifies every commit of a
push to `main`, and every commit of a pull request from a branch of this
repository, against those keys.

A rebase merge on GitHub discards the signatures, and a merge or squash
commit carries GitHub's key. A pull request is therefore opened for review
and checks. Once `Checks verdict`, `Host verdict` and `Commit signatures`
pass on its head commit, a maintainer fast-forwards `main` to that commit
locally and pushes it. GitHub marks the pull request as merged when its head
reaches `main`.

An outside contribution does not need to be signed by its author, and the
signature job is skipped for a pull request from a fork. The same holds for
the Dependabot and input update branches. The maintainer who lands such a
change signs its commits.

## Input updates

`update-inputs.yml` opens a pull request titled `Update Flake Inputs.` each
month. A nixpkgs bump fails the `constraints` check until `VERIFIED_REV` and
its docstring in `src/evalanche/constraints.py` move to the new rev. The
`version` check is not expected to fail, since it reads both the expected
and the printed versions from the pinned packages. It fails only when the
`--version` output changes format or the wrapper runs a different binary.
Catalogue counts move only when a first-find count changes. The bot commit
is unsigned, so a maintainer squashes the bump into one commit holding
`flake.lock` and `VERIFIED_REV`, signs it, and lands it.

## AI assistance

Contributions written with AI assistance are welcome.

Most of the code in evalanche is AI-generated. Every change has a person in
the loop, and that applies to maintainers and outside contributors alike.
The person piloting the agent makes each decision consciously, reads the
code before it is committed, and answers for it as their own work. What
lands is reviewed AI code.

A pull request names the tool and the extent of its use in the
`AI assistance` section of the template, or says `none`. The contributor
can explain what the change does and how it fits the rest of evalanche
without the agent's help. Issues and comments may be drafted with AI
assistance, and a person reviews and edits them before they are posted.
