"""What every check gets: the binaries, an output directory of its own, and its level.

A check is `fast` unless it asks for `Ref` (`ref`) or for the Python GDS (`compare`):
`pytest -m fast`, `-m ref`, `-m compare`, as `scripts/check.sh` runs them.
"""
import os
import re
import shutil
import signal
import sys
from pathlib import Path

import pytest

from lib import process

ROOT = Path(__file__).resolve().parent.parent
REF = "TestDeploymentsProject/build-artifacts/Linux/Ref"


def pytest_collection_modifyitems(items):
    for item in items:
        names = getattr(item, "fixturenames", ())
        level = "compare" if "python_gds" in names else "ref" if {"ref_bin", "ref_fprime_bin"} & set(names) else "fast"
        item.add_marker(level)


def pytest_configure(config):
    # A run that is ended from outside still stops what it started (`process.stop_all`, at exit).
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda number, _: sys.exit(128 + number))


def pytest_sessionfinish():
    process.stop_all()


def _built(variable, default, how):
    path = Path(os.environ.get(variable) or ROOT / default).resolve()
    if not path.exists():
        pytest.fail(f"{path} is not there: {how} (or set {variable})", pytrace=False)
    return str(path)


@pytest.fixture(scope="session")
def fgds_bin():
    return _built("FGDS", "target/debug/fgds", "cargo build --workspace")


@pytest.fixture(scope="session")
def browser_gds_bin():
    """The GDS of examples/browser-gds: the stock plugins and two that the browser checks need."""
    return _built("BROWSER_GDS", "target/debug/browser-gds", "cargo build --workspace")


@pytest.fixture(scope="session")
def ref_bin():
    """Stock `Ref` (CCSDS framing, the default of fgds), built by `scripts/build-ref.sh`."""
    return _built("REF_BIN", f"target/ref-ccsds/{REF}/bin/Ref", "scripts/check.sh ref builds it")


@pytest.fixture(scope="session")
def ref_fprime_bin():
    """`Ref` built with F Prime framing."""
    return _built("REF_FPRIME_BIN", f"target/ref/{REF}/bin/Ref", "scripts/check.sh ref builds it")


def _dictionary(binary):
    return str(Path(binary).parent.parent / "dict" / "RefTopologyDictionary.json")


@pytest.fixture(scope="session")
def dictionary(ref_bin):
    return _dictionary(ref_bin)


@pytest.fixture(scope="session")
def dictionary_fprime(ref_fprime_bin):
    return _dictionary(ref_fprime_bin)


@pytest.fixture(scope="session")
def fprime_venv():
    """The virtual environment of F Prime: `fprime-seqgen` and, for the comparison, the Python GDS."""
    default = Path(os.environ["FPRIME"]) / "fprime-venv" if os.environ.get("FPRIME") else "no-fprime"
    return _built("FPRIME_VENV", default, "set FPRIME to an fprime checkout with its fprime-venv")


@pytest.fixture(scope="session")
def python_gds(fprime_venv):
    """The Python of the environment that has the Python GDS installed."""
    return f"{fprime_venv}/bin/python"


def _fresh(*parts):
    base = Path(os.environ.get("CHECK_OUT") or ROOT / "target" / "check").resolve()
    out = base.joinpath(*[re.sub(r"[^\w.-]+", "_", part) for part in parts])
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    return str(out)


def _module(request):
    return Path(request.node.path).relative_to(ROOT).with_suffix("").parts


@pytest.fixture
def out(request):
    """An empty directory for what this test writes: target/check/<test file>/<test>."""
    return _fresh(*_module(request), request.node.name)


@pytest.fixture(scope="module")
def module_out(request):
    """An empty directory for what the fixtures of this file write: target/check/<test file>/shared."""
    return _fresh(*_module(request), "shared")
