#!/usr/bin/env bash
# The checks of this repository, the same locally and in the workflow, in three levels:
#
#   fast     format, lints, `cargo test`, and the checks under tests/ that need the binaries only
#   ref      the checks under tests/ against the `Ref` deployment of F Prime, the browser checks included
#   compare  the bytes sent to the flight software and the data decoded, compared with the Python GDS
#            (tests/compare/README.md); not run on every push
#
# Usage: scripts/check.sh [fast] [ref] [compare]        (no level: all three)
#
# `ref` and `compare` need F Prime at the revision of scripts/fprime.rev. Without FPRIME it is fetched
# into target/fprime with its tools (scripts/fprime.sh); FPRIME names another checkout that has its
# virtual environment in fprime-venv. Ref is built from copies of the checkout, once per revision: as
# it is (CCSDS framing, under target/ref-ccsds) and with F Prime framing (under target/ref).
#
# One check alone, after a first run: target/test-venv/bin/pytest -c tests/pytest.ini tests/link
set -euo pipefail
cd "$(dirname "$0")/.."
levels=${*:-fast ref compare}
for level in $levels; do
    case "$level" in fast | ref | compare) ;; *) echo "usage: scripts/check.sh [fast] [ref] [compare]"; exit 2 ;; esac
done
out=target/check
rm -rf "$out"
mkdir -p "$out"
tools=target/test-venv
fgds=$PWD/target/debug/fgds

# What the checks under tests/ run with (tests/requirements.txt), installed once.
test_tools() {
    if ! cmp -s tests/requirements.txt "$tools/requirements.txt"; then
        python3 -m venv "$tools"
        "$tools/bin/pip" install --quiet -r tests/requirements.txt
        cp tests/requirements.txt "$tools/requirements.txt"
    fi
}

# The checks of one level, in parallel: each has its own ports and its own directory under target/check.
run_tests() {
    "$tools/bin/python" -m pytest -c tests/pytest.ini -q -n "${CHECK_JOBS:-auto}" -m "$1" tests
}

# F Prime at the pinned revision, and Ref built from it with each framing.
flight_software() {
    [ -n "${ref:-}" ] && return
    if [ -z "${FPRIME:-}" ]; then
        scripts/fprime.sh target/fprime
        FPRIME=$PWD/target/fprime
    fi
    export FPRIME
    venv=${FPRIME_VENV:-$FPRIME/fprime-venv}
    revision=$(git -C "$FPRIME" rev-parse HEAD)
    if [ "$revision" != "$(cat scripts/fprime.rev)" ]; then
        echo "  note: $FPRIME is at $revision, the checks are made against $(cat scripts/fprime.rev) (scripts/fprime.rev)"
    fi
    echo "== Ref of F Prime $revision, as it is (CCSDS framing) and with F Prime framing"
    PATH="$venv/bin:$PATH" scripts/build-ref.sh "$FPRIME" target/ref-ccsds ccsds
    PATH="$venv/bin:$PATH" scripts/build-ref.sh "$FPRIME" target/ref fprime
    ref=$PWD/target/ref-ccsds/TestDeploymentsProject/build-artifacts/Linux/Ref
    ref_fprime=$PWD/target/ref/TestDeploymentsProject/build-artifacts/Linux/Ref
}

fast() {
    if grep -L '^workspace = true' $(grep -l '^\[lints\]' crates/*/Cargo.toml plugins/*/Cargo.toml examples/*/Cargo.toml) | grep .; then
        echo "these crates do not take the workspace lints (unsafe_code = forbid)"; exit 1
    fi
    test "$(ls crates/*/Cargo.toml plugins/*/Cargo.toml examples/*/Cargo.toml | wc -l)" = \
         "$(grep -l '^\[lints\]' crates/*/Cargo.toml plugins/*/Cargo.toml examples/*/Cargo.toml | wc -l)"
    grep -q '^unsafe_code = "forbid"' Cargo.toml
    echo "  ok: every crate forbids unsafe"
    # MNT-1: plugins depend on the core crates only, never on another plugin.
    cargo metadata --format-version 1 --no-deps | python3 -c '
import json, sys
packages = json.load(sys.stdin)["packages"]
plugins = {p["name"] for p in packages if "/plugins/" in p["manifest_path"]}
bad = [(p["name"], d["name"]) for p in packages if p["name"] in plugins
       for d in p["dependencies"] if d["name"] in plugins and d.get("kind") != "dev"]
for name, dependency in bad:
    print(f"plugin {name} depends on plugin {dependency}")
sys.exit(1 if bad else 0)'
    echo "  ok: no plugin depends on another plugin"
    cargo fmt --check
    echo "  ok: cargo fmt --check"
    cargo clippy --workspace --all-targets --quiet -- -D warnings
    echo "  ok: cargo clippy -D warnings"
    # MNT-5: no known vulnerability, no licence outside deny.toml, no crate from outside crates.io.
    cargo deny --version >/dev/null 2>&1 || { echo "cargo deny is not installed: cargo install cargo-deny --locked"; exit 1; }
    cargo deny check --hide-inclusion-graph 2>&1 | tail -1 | grep -q "advisories ok, bans ok, licenses ok, sources ok" \
        || { cargo deny check --hide-inclusion-graph; exit 1; }
    echo "  ok: cargo deny check"
    cargo test --workspace --quiet 2>&1 | tee "$out/test.log" | grep -E "^test result|FAILED|panicked|^error" \
        | awk '/^test result: ok/ {n += $4; next} {print; bad = 1} END {if (bad) exit 1; print "  ok: cargo test, " n " tests passed"}'
    cargo test -p data-products --test robustness --quiet 2>&1 | grep -q "^test result: ok" \
        || { echo "the robustness test of data-products failed"; exit 1; }
    echo "  ok: data-products robustness test"
    cargo build --workspace --quiet
    PYTHONPATH=python "$tools/bin/python" -m pytest -q -p no:cacheprovider --rootdir python python/tests/unit
    python3 examples/custom-gds/check.py target/debug tests/data/dictionary.json "$PWD/$out/example"
    run_tests fast
}

ref() {
    flight_software
    cargo build --workspace --quiet
    "$tools/bin/playwright" install chromium >/dev/null
    run_tests ref
}

compare() {
    flight_software
    cargo build --workspace --quiet
    dictionary=$ref/dict/RefTopologyDictionary.json
    # The Python GDS is imported from the virtual environment of F Prime.
    python=$venv/bin/python
    PATH="$venv/bin:$PATH" "$python" tests/compare/compare.py --fgds "$fgds" --ref "$ref/bin/Ref" --framing ccsds \
        --dictionary "$dictionary" --python "$python" --out "$PWD/$out/compare"
    PATH="$venv/bin:$PATH" "$python" tests/compare/compare.py --fgds "$fgds" --ref "$ref_fprime/bin/Ref" --framing fprime \
        --dictionary "$ref_fprime/dict/RefTopologyDictionary.json" --python "$python" --out "$PWD/$out/compare-fprime"
    # The same scenario on bytes made here: what Ref does not send.
    PATH="$venv/bin:$PATH" "$python" tests/compare/compare.py --fgds "$fgds" --dictionary "$dictionary" \
        --python "$python" --out "$PWD/$out/synthetic"
    PATH="$venv/bin:$PATH" "$python" tests/compare/files.py --fgds "$fgds" --ref "$ref/bin/Ref" \
        --dictionary "$dictionary" --out "$PWD/$out/compare-files"
    FGDS=$fgds DICTIONARY=$dictionary VENV=$venv OUT=$PWD/$out/seq bash tests/seq/run.sh
}

test_tools
for level in $levels; do
    echo "== $level"
    began=$SECONDS
    "$level"
    echo "== $level: passed in $((SECONDS - began)) s"
done

echo "== nothing left behind"
# Databases and logs go to the output directory of each check, never into the tree.
left=$(git status --porcelain --ignored=matching | grep -v -e '^!! target/$' -e '__pycache__/$' || true)
if [ -n "$left" ]; then
    echo "files left in the repository tree:"; echo "$left"; exit 1
fi
echo "  ok: no file left in the repository tree"
# A process started by a check and still running would disturb the next run.
left=$(pgrep -af "$PWD/target/|fprime_gds|fprime-gds" | grep -v -e "scripts/check.sh" -e pgrep || true)
if [ -n "$left" ]; then
    echo "processes left running:"; echo "$left"; exit 1
fi
echo "  ok: no process left running"

echo "check: all passed ($levels)"
