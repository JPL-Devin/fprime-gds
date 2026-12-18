# F Prime GDS in Rust (work in progress)

A from-scratch re-implementation of the F Prime Ground Data System in Rust. This branch shares no history with the Python GDS; it lives here until it gets its own repository.

- [Requirements and architecture](docs/design/requirements-and-architecture.md): the approved baseline. Read it before changing anything.
- [Comparison with YAMCS](docs/design/yamcs-comparison.md): what was adopted from YAMCS and what was not.
- [Running fgds](docs/operations.md): one command for the GDS and the flight application, where the link listens, the run directory, the database.
- [fgds repl](docs/repl.md): an interactive prompt on a running GDS.
- [fgds tui](docs/tui.md): the same prompt on a screen of three panes.
- [HANDOFF.md](HANDOFF.md): current state, decisions and next steps.
