# Contributing

## Build

Rust 1.89 or newer (`rustup`), and a C compiler for the bundled SQLite.

```
cargo build --locked            # target/debug/fgds
cargo build --locked --release  # target/release/fgds
```

The page has no build step: the files under `crates/fgds-shell/ui` and `plugins/*/ui` are embedded in the
binary as they are. After changing one, build again and reload the page.

## Layout

| Path | Holds |
|---|---|
| `crates/fgds-dictionary` | The JSON dictionary, the types, the codec of values |
| `crates/fgds-core` | Records, pipeline, link, uplink, status, configuration, the plugin traits, the test doubles |
| `crates/fgds-shell` | The HTTP server, the core routes, the page shell and its shared table |
| `crates/fgds` | The binary: the builder, the command line, the launcher |
| `plugins/*` | One crate per feature; a plugin depends on the core, never on another plugin's internals |
| `examples/custom-gds` | A project binary with its own plugins, built and run by the checks |
| `python/` | `fgds_client`, the Python client and integration-test API |
| `tests/*` | Checks against a running `fgds`, each with a `run.sh` |
| `fixtures/` | Reference inputs and outputs taken from the Python GDS |

[docs/architecture.md](docs/architecture.md) describes how the parts fit.

## Checks

Three levels. Run the first while working, the second before pushing.

| Level | Command | Needs | Time |
|---|---|---|---|
| 1 | `cargo fmt --check`, `cargo clippy --workspace --all-targets -- -D warnings`, `cargo test --workspace` | Rust | about 2 minutes after the first build |
| 2 | `FPRIME=<fprime checkout> scripts/check.sh` | Level 1, plus `cargo-deny`, Python 3, and an fprime checkout with its virtual environment in `fprime-venv` | about 15 minutes; the first run also builds `Ref` twice, about 15 minutes more |
| 3 | `COMPARE=1 FPRIME=<fprime checkout> scripts/check.sh` | Level 2, plus `fprime-gds` installed in that virtual environment | a few minutes more |

`scripts/check.sh` is what the workflow runs. It runs level 1, `cargo deny check`, `fgds` against `Ref` with
both framings, the example project binary, then every `tests/*/run.sh`, and fails if a check leaves a file in
the tree or a process running. Level 3 adds the comparison with the Python GDS of the bytes sent and of the
data decoded ([tests/compare/README.md](tests/compare/README.md)).

`cargo deny check` is part of `scripts/check.sh fast` and of nothing else: it reads the advisory database from
the network, which `cargo test` must not need. Install the version the workflow uses:

```
cargo install cargo-deny --locked --version 0.22.3
```

Every Cargo command of the checks uses `Cargo.lock` as committed (`--locked`); a change of a dependency is a
change of `Cargo.toml` and `Cargo.lock` in one commit. `.github/dependabot.yml` proposes the updates of crates,
of the Python test tools and of the actions. Nothing watches the vendored JavaScript: at each release, compare
the versions of [THIRD_PARTY.md](THIRD_PARTY.md) with upstream.

One check alone, once `Ref` is built under `target/ref-ccsds`:

```
A=$PWD/target/ref-ccsds/TestDeploymentsProject/build-artifacts/Linux/Ref
FGDS=$PWD/target/debug/fgds REF_BIN=$A/bin/Ref DICTIONARY=$A/dict/RefTopologyDictionary.json \
    OUT=$PWD/target/check/browser tests/browser/run.sh
```

## Tests

Every behaviour has a test, at the lowest level that shows it:

| What changed | Where the test goes |
|---|---|
| A function, a codec, a decoder, a route | A Rust test in the crate: `#[cfg(test)]` beside the code, or `tests/` of the crate for its public interface. `fgds_core::testing::FakeGds` runs a core on a scripted link ([docs/plugins.md](docs/plugins.md#testing-a-plugin)) |
| A storage | `storage_conformance` of `fgds_core::testing::conformance` |
| A subcommand, or anything that needs flight software | A script under `tests/<area>/`, started by its `run.sh`. A new directory with a `run.sh` is picked up by `scripts/check.sh` |
| The page | `tests/browser/ui.py` (Playwright) |
| The Python client | `python/tests` |

Do not weaken a test to make it pass. A test that depends on timing waits for a condition, never for a
duration.

## Style

- `rustfmt` at 120 columns (`rustfmt.toml`); `clippy` with warnings as errors; the lints of the workspace
  `Cargo.toml` apply to every crate.
- No `unsafe`: the workspace forbids it. Data from outside the process (the link, a file, a request) never panics the GDS: it is refused with an error.
- Errors are sentences that name the thing and the reason: `no log named x`, not `not found`.
- Comments say what the code cannot: why, and what must stay true. No history in comments; git has it.
- A dependency is added only when it replaces code that would otherwise be written and maintained here, and it
  must pass `cargo deny check` (`deny.toml`: licences, advisories, sources).
- JavaScript: plain ES modules, Lit from `/ui/lit.js`, no build step, no inline script or style (the content
  security policy refuses them). Colours come from the variables of `crates/fgds-shell/ui/shell.css`, so both
  themes work. Values are put in the page as text. A vendored library is kept once and listed in
  [THIRD_PARTY.md](THIRD_PARTY.md).
- Documentation: short factual sentences. Every command shown was run; every option named exists.

A change to a trait of `crates/fgds-core/src/plugin.rs`, to the record JSON or to a route of `/api/v1` changes
what projects build on: say so in the change, and add a line to [CHANGELOG.md](CHANGELOG.md).

## Fixtures

`fixtures/` holds inputs and expected outputs produced by the Python GDS at a pinned commit; nothing in it is
written by hand. [fixtures/README.md](fixtures/README.md) gives the commands that regenerate it and what each
directory holds. Regenerating must give byte-identical files; a difference is a change of the reference and is
reviewed as such.
