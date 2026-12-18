# F Prime GDS in Rust (work in progress)

A from-scratch re-implementation of the F Prime Ground Data System in Rust. This branch shares no history with the Python GDS; it lives here until it gets its own repository.

- [Requirements and architecture](docs/design/requirements-and-architecture.md): the approved baseline. Read it before changing anything.
- [Comparison with YAMCS](docs/design/yamcs-comparison.md): what was adopted from YAMCS and what was not.
- [Running fgds](docs/operations.md): one command for the GDS and the flight application, where the link listens, the run directory, the database.
- [fgds repl](docs/repl.md): an interactive prompt on a running GDS.
- [fgds tui](docs/tui.md): the same prompt on a screen of three panes.
- [The web page](docs/web-page.md): the header, the tables, Commanding and Advanced.
- [Dashboard](docs/dashboard.md): the definition file of the Dashboard tab, and how a plugin adds a widget type.
- [Python client](docs/python-client.md): scripting and integration tests (`fgds_client`, the `fprime_test_api` fixture), compared with the test API of the Python GDS.
- [HANDOFF.md](HANDOFF.md): current state, decisions and next steps.
