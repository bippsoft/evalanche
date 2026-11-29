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
month. It is expected to fail the `constraints` and `version` checks, since
both pin the nixpkgs rev and the evaluator versions. The maintainer who
lands it reruns the probes and updates `VERIFIED_REV` in
`src/evalanche/constraints.py`, the version lines and any catalogue counts
that move.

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
