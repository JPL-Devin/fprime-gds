# Checks of the Python client and of the online subcommands

`tests/cli/run.sh` (run by `scripts/check.sh`, which sets `FGDS`, `REF_BIN`, `DICTIONARY`, `VENV` and `OUT`) does five things.

1. `python/tests/unit`: `fgds_client` against a fake GDS (`fake_gds.py`), without flight software.
2. `ref_int.py`: starts `fgds` and `Ref`, runs the `Ref` integration tests of F Prime (the files of
   `$FPRIME/TestDeploymentsProject/Ref/test/int`, unchanged) through the `fprime_test_api` fixture of `fgds_client`.
3. `check.py`: the subcommands of `plugins/online` and `file-uplink` against `Ref`: what they print, where, and
   the exit code (a command sent; an unknown command, a literal beyond the type and a missing argument refused;
   the listings; `events -t` with no event; an uplink confirmed, refused by `Ref`, and without a destination).
4. `options.py`: `fgds check` and `fgds run` refuse the same plugin option values.
5. `visible.py`: no text output carries a control character of the data.

The `fgds` binary used is `$FGDS`, the stock binary, against the stock `Ref` (CCSDS framing).

## Ref integration tests

| Tests | Result |
| --- | --- |
| `ref_integration_test.py` (10 tests: streaming, commands, event filter, signal generation, sequences, system resources, file uplink, parameter database) | pass |
| `test_dp_catalog_priority_range.py` (2 tests) | pass |
| `test_rust.py` (10 tests) | skipped by the file itself: `fprime-wasm` is not installed |
| `test_fpy.py::test_fpy_sequence` | deselected: `fprime-fpyc` needs `llvmlite` |

Other suites run by hand, and what the client supports: `docs/python-client.md`.

A test that fails is run once more, alone, only when `ref.log` has events printed during that test whose
flight times are in no received packet (`Ref` drops events of a burst now and then, with the Python GDS
too); `ref_int.py` prints how many and the first one. Any other failure stands.
