# Maintainability audit of `fgds`

Audited: branch `devin/1795279000-rust-gds-integration` at `b7b679ac`, the whole workspace
(`crates/`, `plugins/`, `examples/`, `python/`, `tests/`, `scripts/`, `fixtures/`, `docs/`, CI).
Point of view: an F Prime core maintainer who inherits this and has little time for it.
Nothing in the code was changed; this file is the only artifact.

Priorities: **P0** must be fixed before calling this a product, **P1** should, **P2** nice to have.
Diff sizes are rough net line counts (`+added / -removed`). Risk is the risk of the change, not of the finding.

## Verdict

The bones are good and should be kept: one record model, a small core, compile-time plugins, a
registry that refuses conflicts at startup, no `unsafe`, no `TODO`, small functions (9 of about 1,200
functions exceed 80 lines), and plugins that genuinely do not depend on each other at the Cargo level.
A project plugin with a decoder, a route and a tab took me 96 lines and worked on the first build.

It is not yet a product a small team can own cheaply, for five reasons:

1. **The gate is red and slow.** `scripts/check.sh` fails at this head against the current `Ref`, and
   the only CI job is one serial script with a 90-minute budget that needs an F Prime build, Chromium and the Python GDS.
2. **There is no product documentation.** No quick start, no plugin guide, no API reference; the
   design document describes interfaces and dependencies the code does not have.
3. **Plugins are coupled through strings.** Record kinds, JSON body fields, option names and metadata keys
   are string literals repeated across crates, Rust and JavaScript; the compiler checks none of it.
4. **The same client code exists four to nine times** (three Rust API clients, one hand-rolled base64,
   three copies of Lit, nine Python `get`/`post` helpers).
5. **The Python comparison is still load-bearing.** The shared test harness lives in `tests/compare/`,
   and code comments, help texts and fixtures define behaviour as "as the Python GDS".

Measured size: 27 workspace crates, about 20,500 lines of Rust and JavaScript in `crates/` and `plugins/`,
7,200 lines of test scripts, 1,600 lines of Python client, 268 external crates in the lock file.

---

## 1. Architecture

### What is sound

- Layering is `fgds-dictionary` → `fgds-core` → (`fgds-shell`, plugins) → `fgds`. `scripts/check.sh`
  enforces that no plugin depends on another plugin.
- Of the 13 public traits, 11 have several real implementations (`Plugin` 34, `Subcommand` 15, `Decoder` 9,
  `Handler` 7, `Adapter` 6, `FramingLayer`/`Frame`/`Deframe` 5, `Storage` 4, `LinkReader`/`LinkWriter` 4).
  They are real extension points. Only two are not (A7, A8).
- Functions are short and files are mostly under 500 lines. `crates/fgds-core` is 4,700 lines for pipeline,
  link, router, registry, uplink and test doubles, which is proportionate.

### Findings

#### A1. Record kinds and body fields are a stringly-typed contract between plugins — P0

- **Where:** `"fprime.event"` appears in `events`, `files`, `logs`, `online`, `repl` and `fgds-shell`;
  `"fprime.channel"` in `channels`, `charts`, `online`, `repl`, `fgds-shell`; `"fprime.command"` in
  `commands` and `repl`; `"gds.decode_error"` in `fgds-core`, `events`, `channels`. Record bodies are
  `serde_json::Value` built with `json!` (160 uses) and read with `body["..."]` (33 uses in Rust, more in every tab).
  `KindId` is `String`, `PacketMeta` is `BTreeMap<String, MetaValue>`.
- **Why it hurts:** this is the hidden coupling between plugins. Cargo shows no edge from `repl` to `events`,
  yet renaming a body field of the event record silently breaks `repl`, `online`, `logs`, `files`, the
  Events tab and the Python client. `Manifest::requires_kinds` exists to declare such needs, but
  `HANDOFF.md` (S8) records that `charts`, `sequences` and the uplink handler do not use it.
- **Simplification:** add one module `fgds_core::kinds` with a constant per stock kind and a
  `#[derive(Serialize, Deserialize)]` struct per stock body (`EventBody`, `ChannelBody`, `CommandBody`).
  Producers serialize the struct, consumers deserialize it. Keep `Record.body` as `Value` on the wire and in
  storage, so project plugins stay free. Make every consumer declare `requires_kinds`.
- **Diff:** about `+250 / -200`, 10 crates touched, mechanical. **Risk:** low (wire format unchanged;
  the existing fixtures prove it). **Core interface:** additive.

#### A2. Plugin options are parsed twice from strings — P1

- **Where:** `crates/fgds-core/src/config.rs` (`PluginConfig(Map<String, Value>)`, `get` returns a `String`);
  `add_option_check` plus a second parse in the factory in `comm-tcp`, `comm-udp`, `comm-uart`,
  `framing-fprime`, `framing-ccsds`, `storage-memory`, `files`, `data-products`
  (for example `plugins/comm-uart/src/lib.rs:44` and `:51`-`:65`).
- **Why it hurts:** each option has a default in the manifest (as text), a validation closure and a parse
  site with its own fallback (`unwrap_or_default()`, `unwrap_or_else(|| "9600".into())`). The three can
  disagree, and the fallback values are dead code that looks live.
- **Simplification:** one method `PluginConfig::parse::<T: FromStr>(name) -> Result<T>` that reports the
  error with the option name, used by the factory; the core calls the factories at startup (it already
  does for decoders and encoders), which makes `add_option_check` unnecessary for most plugins. Later,
  optionally, `PluginConfig::options::<T: DeserializeOwned>()`.
- **Diff:** `+40 / -150`. **Risk:** low; `tests/cli/options.py` already covers every option's bad values.
  **Core interface:** additive, then removal of `add_option_check` if all users go.

#### A3. Three Rust clients of the same HTTP API — P1

- **Where:** `plugins/online/src/api.rs` (265 lines), `plugins/repl/src/api.rs` (158),
  `plugins/files/src/cli.rs:149` and `:301`. Each has its own `reqwest::Client`, its own `answer`,
  `seq`, `failed`, base-URL handling and WebSocket follow loop. The core's `ApiClient` is only a URL holder.
- **Why it hurts:** the copies already differ in behaviour (`repl` maps connection refusal to `Error::Io`,
  `online` does not; `repl` disables the connection pool). `repl/src/api.rs:24` decides whether the server
  answered by testing whether the error text starts with three digits.
- **Simplification:** a crate `crates/fgds-client` (blocking-free, `reqwest` + `tokio-tungstenite`) with
  `get`, `post`, `follow`, and a typed `ClientError { NoServer, Status(u16, String), Protocol }`.
  `online`, `repl` and `files` use it. `CliEnv.client` returns it. `fgds-core` keeps no HTTP client dependency.
- **Diff:** `+300 / -450`. **Risk:** medium (retry behaviour of `repl` after a GDS restart); covered by
  `tests/repl/faults.py` and `tests/tui/faults.py`.

#### A4. Hand-rolled code where a crate is already in the tree — P1

| Where | What | Use instead | Diff |
|---|---|---|---|
| `plugins/online/src/api.rs:27`-`57` | base64 encoder and base64-to-hex decoder | `base64` (already used by `commands`, `repl`, `fgds-core`) | `-30` |
| `plugins/sequences/src/time.rs` | day-of-year calendar arithmetic, leap years | `time` (workspace dependency) | `-40` |
| `plugins/repl/src/show.rs:27`, `repl/src/line.rs:85`, `online/src/lib.rs:342`, `dictionary-tab/src/merge.rs:65` | four hex helpers | one `fgds_core::hex` pair, or the `hex` crate | `-40` |
| `crates/fgds-offline/src/lib.rs:12`, `plugins/data-products/src/decode.rs:15`, `plugins/framing-fprime/src/lib.rs:18` | the same CRC-32 constant declared three times | one `fgds_core::crc32` | `-10` |
| `crates/fgds-core/src/plugin.rs:247` `StaticFiles` + `include_bytes!` lists | embedded files | keep (see A8); it is 10 lines and avoids a proc-macro dependency | 0 |
| `plugins/comm-uart/src/lib.rs` (230 lines of `rustix` termios and `AsyncFd`) | serial port | `tokio-serial`, which the design names; gains macOS/Windows | `+40 / -150` |
| `crates/fgds-core/src/lib.rs:51` | reads `/proc/self/status` to learn whether SIGINT is ignored | accept Linux-only and say so, or `nix::sys::signal::sigaction` | `±15` |

- **Why it hurts:** each is a small private algorithm someone must trust and test; the base64 one is in a
  path that carries command bytes.
- **Risk:** low, except the UART change, which needs a hardware or pty test (one exists in the crate).

#### A5. Three copies of Lit, and no shared table component — P1

- **Where:** `crates/fgds-shell/ui/lit.js`, `plugins/files/ui/lit-core.min.js`,
  `plugins/data-products/ui/lit-core.min.js`: three different builds (different checksums), about 15 KB each.
  Eight tabs import `/ui/lit.js`; `files` and `data-products` import their own.
  Ten tabs each build their own `<table>` with their own filter, sort and paging code. The design (4.8)
  promises `<gds-table>`, `<gds-filter>`, `<gds-value>`, `gds.renderers`, `gds.widgets`; the
  shell has `<gds-value>` only.
- **Why it hurts:** a Lit upgrade is three vendoring jobs; a table fix (paging and scroll lock are open
  work in `HANDOFF.md` for six tabs) is six edits. Two Lit runtimes on one page also breaks `instanceof`
  across tabs.
- **Simplification:** delete the two plugin copies and import `/ui/lit.js`. Then write one `<gds-table>`
  (columns, filter, sort, pause, paging) in the shell and move Events, Channels, Uplink, Downlink,
  Dictionaries and the command history onto it. Record the version and origin of each vendored file in one
  `THIRD_PARTY.md`.
- **Diff:** Lit: `-2 files, ±4 lines`, risk low. Table: `+300 / -600`, risk medium, covered by `tests/browser/ui.py`.

#### A6. Tab identity is declared twice — P2

- **Where:** `UiBundle { tab_id, title, order, module, .. }` in Rust and `export default { id, title, element }`
  in the module (`examples/custom-gds/src/lib.rs` and `ui/notes.js`).
- **Why it hurts:** two sources of truth; nothing says which wins when they differ (see the plugin exercise).
- **Simplification:** the module exports `{ element, setup }` only; `id`, `title` and `order` come from `/ui/tabs`.
- **Diff:** `-30`, all tabs touched. **Risk:** low.

#### A7. `RouteAccess` is declared by every plugin and read by nobody — P1

- **Where:** `crates/fgds-core/src/plugin.rs:225`-`245` ("enforced when access control is added"); no use of
  `.access` or `Access::` outside that file. Every `add_routes` call lists method, path and access by hand,
  duplicating the router.
- **Why it hurts:** a speculative abstraction that every plugin author must fill in, that can silently
  disagree with the router, and that gives a false impression of access control.
- **Simplification:** delete `Access`, `RouteAccess` and `Routes::access` until tokens exist. When they do,
  derive read/write from the HTTP method (GET is read) with an explicit override.
- **Diff:** `-80`. **Risk:** none. **Core interface:** breaking removal, trivially.

#### A8. `EmbeddedFiles` trait has one implementation — P2

- **Where:** `crates/fgds-core/src/plugin.rs:247`; only `StaticFiles` implements it.
- **Simplification:** `UiBundle.files: &'static [(&'static str, &'static [u8])]`. **Diff:** `-15`. **Risk:** none.

#### A9. `fgds-core` exports too much, including its own internals and four third-party crates — P1

- **Where:** `crates/fgds-core/src/lib.rs`: `pub use plugin::*; pub use record::*;`, 224 `pub` items,
  plus `Core`, `Router`, `Link`, `preflight`, `spawn_supervised`, and re-exports of `axum`, `clap`,
  `serde_json`, `bytes`, `async_trait`.
- **Why it hurts:** the design asks for semantic versioning of the extension points (CUS-11). Today the
  versioned surface is "everything", and an `axum` 0.7→0.8 or `clap` major bump is a breaking change for
  every project plugin. The plugin author cannot tell what is for them and what is for `fgds-shell`.
- **Simplification:** list the plugin-facing items in a `fgds_core::prelude` (what the example actually
  uses is about 30 names); move what only `fgds` and `fgds-shell` need behind `pub mod runtime`
  marked `#[doc(hidden)]`. Keep the `axum`/`clap` re-exports (they are the honest choice) but state the
  pinned major versions in the plugin guide. Add `cargo-semver-checks` on `fgds-core` to CI.
- **Diff:** `+60 / -20`. **Risk:** low.

#### A10. `fgds-offline` and `storage-memory` have confusing homes — P2

- **Where:** `crates/fgds-offline` (143 lines: CRC, a JSON formatter, file reading, used by `sequences`
  and `params`; `dictionary-tab` and `online` list it without using it). `plugins/storage-memory` registers `fgds_core::testing::MemoryStorage`
  as a product feature.
- **Why it hurts:** a crate that exists only because plugins may not share code invites a second and a
  third one; a "testing" type shipped to operators is a naming trap. 
- **Simplification:** fold `fgds-offline` into `fgds-core` as `fgds_core::offline` (it depends on nothing
  else). Move `MemoryStorage` out of `testing` into the `storage-memory` plugin and have the test helpers
  use a dev-dependency or keep a private copy of 60 lines. 
- **Diff:** `±200` of moves. **Risk:** low.

#### A11. Errors carry meaning in text — P1

- **Where:** `fgds_core::Error` has `Other(String)`, used 43 times; `Subcommand::run` and the offline
  helpers return `Result<_, String>`; `repl/src/api.rs:24` parses digits from the message.
- **Simplification:** covered by A3 for the client. For the rest, replace `Other` at the 43 sites by the
  existing variants (`Invalid`, `Config`, `Io`) or a new `Link`/`Storage` variant; delete `Other` last.
- **Diff:** `±120`. **Risk:** low.

#### A12. Leftovers of the Python-comparison era in product code — P1

- **Where:** help texts and comments define behaviour by reference to Python: `--no-page` "(as `fprime-gds -g none`)",
  subcommands "(as fprime-seqgen)", `comm-tcp-keepalive-interval` "as the Python GDS", `fgds-offline`
  "so that the bytes sent to flight stay those of `fprime-seqgen`", error text `"Can't open file '...'. "`
  (trailing space copied from Python). 17 mentions in `plugins/commands/ui/commands.js`, 6 each in
  `files/src/lib.rs` and `files/src/uplink.rs`.
  `HANDOFF.md` S7: the TCP adapter writes the text `sitting well` into the command link every 0.5 s and
  listens on `0.0.0.0:50000` by default, both copied from Python.
- **Why it hurts:** the owner asked for a product, not a mirror. A maintainer cannot tell a requirement from
  an imitation, and the reference will drift or disappear. Listening on all interfaces by default for an
  unauthenticated command link is a Python bug, copied.
- **Simplification:** state each behaviour in its own terms and move the "same as Python" note to one
  page (`docs/migrating-from-fprime-gds.md`). Default `comm-tcp-address` to `127.0.0.1:50000`; keep the
  keep-alive only if `Ref` needs it, and say why. Fix copied message quirks.
- **Diff:** `±150` of text, 2 defaults. **Risk:** low for text; the bind default is a behaviour change that
  `tests/link` must cover.

#### A13. Comment prose is hard to read — P2

- **Where:** throughout, for example `crates/fgds/src/cli.rs:33`: "The error of the command line with the
  control characters of the arguments written out: the error of the same command line with each argument
  made visible first, since the message of clap has line ends of its own that an argument must not add to."
- **Why it hurts:** comments are present and accurate, but many need two readings. Requirement tags
  (`CUS-10`, `LNK-9`, `STO-14`) point into a 715-line design document that is itself out of date.
- **Simplification:** rewrite on touch; no dedicated pass. Keep the requirement tags only if the
  requirements table survives the documentation cleanup (section 4).

#### A14. Known robustness gaps that are architecture, not features — P0

Listed in `HANDOFF.md` and `docs/design/deviations.md`, repeated here because they decide "product or not":

- S1: a storage that hangs makes the pipeline queue grow without bound (`crates/fgds-core/src/pipeline.rs`).
  Bound it and drop to `gds.storage_gap`, which already exists. `+40`, medium risk.
- No retention or size limit on the database; no schema migration (one version, newer refused).
  Decide the migration policy before the first release, since it constrains the schema. `+150`, medium risk.
- S2: history queries with a text filter have no row limit and share one connection. `+30`, low risk.

---

## 2. Is the plugin story real?

Yes, with one large caveat: **there is no plugin documentation**. `docs/` holds `repl.md`, `tui.md` and the
design. The only guide is `examples/custom-gds/src/lib.rs` (300 lines, good) and section 4.3/4.8 of the design.

### The exercise

A separate crate outside the workspace, depending on `fgds` by path: a `HeartbeatPlugin` with a record kind,
a decoder for packet type `0x42`, `GET /api/v1/heartbeat/count`, and a Heartbeat tab that lists records live.
Written by imitating `examples/custom-gds` only.

| | |
|---|---|
| Lines | 69 Rust (`main.rs`, of which about 45 are the plugin), 17 JavaScript, 10 `Cargo.toml`: 96 total |
| Build | first attempt compiled; 25 s cold for the dependent workspace |
| Result | 3 framed packets sent over TCP gave 3 `trial.heartbeat` records, the route answered `{"count":3}`, a short packet gave a `gds.decode_error` with my message, the tab was listed in `/ui/tabs` and its module served |
| Concepts needed | 14: `Plugin`, `Manifest`, `Registry`, `KindSpec`, decoder factory closure, `Decoder`, `PacketMatch`, `PacketType`, `NewRecord`, `Routes` + `RouteAccess`, axum `State<Context>`, `Records::query`, `UiBundle` + `StaticFiles`, the JavaScript tab contract (`this.gds`, default export) |

### Stumbling blocks, in the order met

1. **No guide.** Nothing says "start here". I found the example through the work-package text, not the README.
2. **One dependency is not enough to know.** `fgds = { path }` suffices and `fgds::core::*` re-exports
   axum, serde_json and bytes, which is pleasant, but it is only discoverable from the example's `use` lines.
   A plugin needing `tokio` or `serde` must add them and guess compatible versions.
3. **`PacketMatch.packet_type`** is undocumented in the example (it uses metadata matching). I guessed
   `PacketType(0x42)` from the type name. Which values the stock decoders claim, and what happens on a clash
   (startup error), is only in core tests.
4. **Decoder input.** Nothing says whether `packet` includes the packet-type descriptor. It does, and its
   width comes from the dictionary; my decoder hard-codes two bytes and would be wrong for a project with a
   one-byte descriptor. There is no helper to skip the descriptor.
5. **`add_decoder` takes a factory closure returning `Result<Box<dyn Decoder>>`**, even when no option is
   read: `Arc::new(|_| Ok(Box::new(D)))`. Same for handlers and encoders. Noise for the common case.
6. **`RouteAccess` must be written out** for every route, repeating the router, and has no effect (A7).
7. **Two error types and two `Result`s.** `fgds::core::Result` shadows `std::result::Result`; handlers
   return `std::result::Result<_, ApiError>` and decoders `std::result::Result<_, DecodeError>`, both spelled
   out in full in the example.
8. **Tab id and title in two places** (A6), and the custom element name must start with the tab id
   (stated in the design, not in the example).
9. **`this.gds`** is how the tab reaches the API. It is injected by the shell; only the example shows it.
   The `gds` object's members are documented only in design 4.8, which lists members that do not exist.
10. **No test recipe.** `fgds_core::testing` has what is needed (scripted adapter, memory storage), but the
    example's own check is a 200-line Python script with its own HTTP helpers. I tested by hand with a socket.
11. **Running needs a dictionary**; the only one outside an F Prime build is `tests/data/dictionary.json`, unmentioned.
12. **Kind naming.** `example.note`, `fprime.event`, `gds.status`: the dotted prefix convention and who owns
    which prefix is not written down.

### What to change

- Write `docs/plugins.md` from the example: ten minutes to a decoder, a route and a tab (P0, `+250` lines of prose).
- `reg.add_decoder_with(D)` / `add_handler_with` sugar for the no-option case, or accept
  `impl Into<Factory>` (P2, `+20`).
- A `Dictionary::payload(packet)` helper that strips the descriptor (P1, `+15`).
- A `fgds_core::testing::run_plugin(plugin).packet(bytes).records()` one-liner and use it in the example in
  place of half of `check.py` (P1, `+80 / -100`).
- A7, A6 above.

---

## 3. Tests

### What was run and how long it took

Warm build, 8 cores, this machine. `Ref` builds were already cached under `target/`.

| Step | Time | Result |
|---|---|---|
| `check.sh` part 1: `cargo fmt --check`, `cargo clippy --workspace --all-targets -- -D warnings`, `cargo test --workspace` (189 tests, 0 ignored), build | 43 s | pass |
| `Ref` twice (cached; a cold build is many minutes each) | 39 s | pass |
| `tests/ref/check.py` ×2, `examples/custom-gds/check.py` | 9 s | pass |
| `tests/browser/run.sh` | 60 s to the failure | **fail**, 3 runs of 3 (T1) |
| `tests/cli/run.sh` | 200 s | pass |
| `tests/dp/run.sh` | 39 s | pass |
| `tests/files/run.sh` | 221 s | pass |
| `tests/link/run.sh` | 38 s | pass |
| `tests/repl/run.sh` | 60 s | pass |
| `tests/seq/run.sh` | 194 s | pass |
| `tests/storage/run.sh` | 12 s | pass |
| `tests/tui/run.sh` | 113 s | pass |
| Python comparison: CCSDS, F Prime framing, synthetic | 44 s, 43 s, 3 s | pass |
| **Total, warm, serial** | about 19 minutes plus the rest of the browser check | |

`check.sh` itself stopped at the browser failure; the steps after it were run one by one with the same
environment (`tests/cli` ran while the comparison was running, so its time is somewhat high).

The slowest Rust test binary is `tests/dp/robustness.rs` at 26.5 s; the next ones take 3.8 s, 3.5 s and 1.0 s.

### Findings

#### T1. `scripts/check.sh` fails at the integration head — P0

- **Where:** `tests/browser/ui.py:468`, three runs out of three. The check ticks channel `Ref.blockDrv.BD_Cycles`;
  the `Ref` of the current `JPL-Devin/fprime` `devel` (`35ab604aa2`) has no `blockDrv`. The name survives in
  `fixtures/dictionary/` from an older `Ref`. `set -e` stops the script there, so nothing after the browser
  check runs in CI.
- **Why it hurts:** CI clones `JPL-Devin/fprime` at its default branch, unpinned
  (`.github/workflows/check.yml`). Any upstream change to `Ref` turns this repository red without a commit
  here. `HANDOFF.md` says the check passes; it did, against another `Ref`.
- **Simplification:** pin the F Prime revision in one file (`scripts/fprime.rev`) used by CI and printed by
  `check.sh`; bump it deliberately. In `ui.py`, pick the channel from the dictionary instead of naming it.
- **Diff:** `+10 / -5`. **Risk:** none.

#### T2. One serial script is the only gate — P0

- **Where:** `scripts/check.sh` (156 lines) and one CI job with a 90-minute timeout running `COMPARE=1`.
  `HANDOFF.md` reports 27 and 48 minutes for full runs; here 19 minutes warm, `Ref` builds cached.
- **Why it hurts:** a contributor who changes a comment waits for two `Ref` builds, Chromium and the Python
  GDS. The first failure hides all later ones. There is no way to run "the fast part".
- **Simplification:** three CI jobs from the same script, selected by an argument:
  1. `check.sh unit`: fmt, clippy, `cargo test`, the dependency rules. Needs no F Prime. Under 2 minutes cold with a Rust cache.
  2. `check.sh ref`: everything against `Ref`, with `target/ref*` cached on the pinned F Prime revision; the
     `tests/*/run.sh` scripts run in parallel (they already use free ports and their own output directories).
  3. `check.sh compare`: the Python comparison, nightly and on demand, not on every push.
  Add `Swatinem/rust-cache`. Keep the single entry point for local use.
- **Diff:** `+60 / -20` in the script and workflow. **Risk:** low. Expected contributor wait: 2 minutes for
  job 1, about 5 minutes for job 2 with caches, against 20 to 50 today.

#### T3. The 26-second robustness test runs on every `cargo test` — P1

- **Where:** `tests/dp/robustness.rs`, compiled into `plugins/data-products` through a `path =` in its
  `Cargo.toml`, and run a second time by `tests/dp/run.sh` (`cargo test -p data-products`).
- **Simplification:** make it a `cargo-fuzz` target (the design already plans this, MNT-6) or cut the
  iteration count for the default run and keep the long run behind an environment variable in the nightly job.
  Remove the second run from `tests/dp/run.sh`. Move the three files into `plugins/data-products/tests/`,
  where Cargo expects them.
- **Diff:** `±30`. **Risk:** none.

#### T4. The shared test harness lives in the Python-comparison directory, and is duplicated — P1

- **Where:** `tests/compare/scenario.py` (421 lines: start `Ref`, free ports, `wait_for`, frame builders) is
  imported through `sys.path.insert` by `tests/browser`, `tests/cli`, and others. Nine separate
  `get`/`post` helpers exist (`tests/ref`, `cli`, `storage`, `dp`, `link`, `files`, `compare`, `browser`,
  `examples/custom-gds`), three `free_port`, three `wait_for`. The product's own client
  (`python/fgds_client`) is used by one test.
- **Why it hurts:** deleting the Python comparison, which should eventually happen, breaks unrelated tests.
  The Python client, a deliverable, gets almost no exercise from 7,000 lines of Python that talk to the same API.
- **Simplification:** create `tests/lib/` (`gds.py`: start fgds and `Ref`, ports, wait) built on
  `fgds_client`; port each `check.py` to it; leave in `tests/compare/` only what needs the Python GDS.
- **Diff:** `+150 / -400`. **Risk:** low, mechanical, each directory converts alone.

#### T5. `tests/browser/ui.py` is one 1,135-line function chain; `tests/files/check.py` is 862 lines — P1

- **Why it hurts:** the first failed assertion stops everything (T1 shows this: about 35 later checks never
  ran). Failures print a bare `AssertionError` with no message. Checks depend on the state left by earlier ones.
- **Simplification:** pytest with `pytest-playwright`: one test per tab, a session fixture for GDS and
  `Ref`, `expect(locator).to_have_attribute(...)` instead of `assert page.get_attribute(...)`, which also
  removes the read-without-waiting pattern. Same for `tests/files`.
- **Diff:** `±600`, mostly re-indentation. **Risk:** low; no coverage change.

#### T6. Fixed sleeps — P1

- **Where:** 61 `time.sleep`/`sleep` calls in tests: `tests/files/check.py` 12, `tests/repl/faults.py` 8,
  `tests/compare/scenario.py` 5, `tests/tui/faults.py` 4.
- **Why it hurts:** each is either wasted time or a race on a loaded CI runner. `tests/files` takes 221 s.
- **Simplification:** replace with the existing `wait_for(condition)`; where the test waits for "nothing
  happens", wait on a positive marker (a later record) instead.
- **Diff:** `±120`. **Risk:** low.

#### T7. Tests assert on incidental detail — P2

- **Where:** `tests/browser/ui.py` asserts exact counts and names from `Ref` ("the 18 `_PRM_SET` and
  `_PRM_SAVE` commands", element ids, message wording such as
  `Sorry, no matching options.`); the comparison tests pin byte
  equality with Python output for texts that are not sent to flight.
- **Simplification:** derive expected counts from the dictionary in use; assert wording only for messages
  that are part of an interface. Keep byte equality for what goes to the flight software.

#### T8. Layering — P1

- Unit level is good: `fgds-core` tests use scripted adapters and memory storage, the storage conformance
  suite runs against both storages, framing has vectors.
- Missing middle layer: the HTTP API is tested in `crates/fgds-shell/tests/api.rs` with a fake core, but
  most plugin routes (`files`, `data-products`, `sequences`, `commands`) are only exercised against a live
  `Ref`. `HANDOFF.md` says so for file transfers. A scripted-adapter test per plugin route would move
  most of `tests/files/check.py` into `cargo test` and off the `Ref` path.
- `fixtures/` is 5.8 MB, generated by `fixtures/tools/` from a specific Python GDS commit
  (`fixtures/VERSIONS.txt`). Keep the fixtures as golden vectors; they are valuable. Keep the generator
  only as long as the Python GDS is a reference, and say in `fixtures/README.md` that they are frozen.

#### T9. Warnings in a "warnings denied" build — P2

- Cargo prints manifest warnings on every command: unused `workspace.package.rust-version`, unused
  dependency `fgds-offline` in `dictionary-tab` and `online`, unused `serde` in `fgds-dictionary`. `-D warnings` does not catch them.
- **Simplification:** fix the four manifests; add `cargo machete` or `cargo udeps` to job 1. `±10`.

---

## 4. Documentation

Today: `README.md` (9 lines, "work in progress", links only), `HANDOFF.md` (131 lines of rounds, batches and
rules for sessions), `docs/design/requirements-and-architecture.md` (715 lines, half requirements, half
architecture, with a milestone plan), `docs/design/deviations.md` (192 lines of review history),
`docs/design/yamcs-comparison.md`, `docs/repl.md`, `docs/tui.md` (both good), five `tests/*/README.md`.

The design document is stale where it matters to a newcomer: it names `tokio-serial`, `rust-embed` and
`notify` as dependencies (none is used), describes `UiBundle.title` as `&str` (it is `Option`), promises one
shared WebSocket (the shell opens one per subscription) and UI components that do not exist.

### Target set

| File | Content | Source |
|---|---|---|
| `README.md` | What it is, install, `fgds run --dictionary ...` against `Ref` in five lines, screenshot, links | new, 60 lines |
| `docs/user-guide.md` | Options and `fgds.toml`, tabs, subcommands, storage and replay, logs | new; fold in `repl.md`, `tui.md` |
| `docs/architecture.md` | Records and pipeline, link and framing, router, storage, shell; one diagram; what is not a plugin | sections 4.1, 4.2, 4.4 to 4.6, 4.9, 4.10 of the design, corrected against the code |
| `docs/plugins.md` | Tutorial from `examples/custom-gds`, each extension point, the `gds` JavaScript object, testing a plugin, versioning promise | new (section 2 above); 4.3 and 4.8 of the design |
| `docs/api.md` | HTTP and WebSocket API version 1, record JSON, error format, the Python client | section 4.7 and `python/` docstrings; better, generate the route list from the registry and test it |
| `CONTRIBUTING.md` | Build, the three check levels and their run times, how to add a test, style rules, how to regenerate fixtures | `HANDOFF.md` "How to run" and "Rules", `fixtures/README.md` |
| `CHANGELOG.md` | Starts at 0.1.0; one line per user-visible change | new |
| `docs/known-limitations.md` | "Not built" and "Known gaps", as issues or a short list | `deviations.md` "Not built", `HANDOFF.md` "Known gaps", "Open work on the page" |
| `docs/migrating-from-fprime-gds.md` | Differences an fprime-gds user will meet; where behaviour was deliberately kept | `deviations.md` "Coming from fprime-gds" |
| `docs/requirements.md` | Section 3 of the design, if the team wants requirement tracing; otherwise delete it and the tags in comments | section 3 |

### Delete

- `HANDOFF.md` entirely, after moving the four items above. Rounds, checkpoints, batch lists, "pass
  criterion (user, round 9)", "rules for every session" and review-finding numbers (S1, S7, "re-review,
  finding 4") are history; git has it.
- `docs/design/deviations.md` entirely, after the moves: "Decisions taken without asking", "Core amendments
  (after the review of the first slice)", "To change in the design before other plugins are built" describe
  how the design was reached, not the product.
- From the design: section 6 (implementation plan, milestones, "how the work is done"), 4.11 (amendments),
  the quotations of the product owner in the goals table, and section 5 once `cargo deny` and `Cargo.toml` are the truth.
- `docs/design/yamcs-comparison.md`: keep only if someone still needs the argument; otherwise delete.
- `tests/compare/README.md` and the "as Python" notes go with the comparison when it is retired.

Priority **P0** for README, plugin guide and deleting `HANDOFF.md`; **P1** for the rest. About `+900 / -1,100`
lines of prose. Risk: none.

---

## 5. Dependencies

### Count

- 26 direct external crates across the workspace; 268 external packages in `Cargo.lock` (295 entries with
  the 27 workspace crates).
- `repl` alone (`rustyline`, `ratatui`, `crossterm`, `nix`, `unicode-width`) accounts for 86 of them
  (`deviations.md`), 26 of which are Windows-only targets never built on Linux.

### Licences

All permissive: 171 MIT/Apache-2.0 dual, 60 MIT, 18 Unicode-3.0 (`icu_*` through `reqwest`/`url`), 2 BSL-1.0
(`clipboard-win`, `error-code`, Windows-only through `rustyline`), the rest BSD/Zlib/Unlicense alternatives.
No GPL or LGPL-only crate (one offers LGPL as an alternative to MIT/Apache). Bundled non-Rust code:
SQLite (public domain) through `rusqlite` `bundled`, Lit (BSD-3-Clause), Chart.js (MIT, licence file present).
This was read from `cargo metadata`; **no `cargo deny` or `cargo audit` runs anywhere**, and neither is
installed in the check environment. There is no `NOTICE`/third-party file for the vendored JavaScript.

### Findings

| # | Finding | Fix | Diff | Risk | Prio |
|---|---|---|---|---|---|
| D1 | No licence or advisory gate; `deviations.md` explains why it was skipped (offline environment) | `deny.toml` (allow MIT, Apache-2.0, BSD-2/3, ISC, Zlib, Unicode-3.0, BSL-1.0, Unlicense) and `cargo deny check` in CI job 1, which has network | `+30` | none | P0 |
| D2 | No `rust-toolchain.toml`; `workspace.package.rust-version` is declared but no crate inherits it; CI uses floating `stable` | add the toolchain file, `rust-version.workspace = true` in each crate, an MSRV job | `+30` | none | P1 |
| D3 | Behind current majors: `axum` 0.7 (0.8 is out), `thiserror` 1 (2 is also in the tree, so both compile), `rusqlite` 0.32, `tokio-tungstenite` 0.24, `toml` 0.8 | upgrade once, before the plugin interface is declared stable, because `axum` is re-exported to plugins | `±60` | low to medium (`axum` path syntax) | P1 |
| D4 | Duplicate versions compiled: `base64` 0.22/0.23, `thiserror` 1/2, `hashbrown` 0.14/0.17, and others | mostly resolved by D3; add `multiple-versions = "warn"` to `deny.toml` | 0 | none | P2 |
| D5 | `reqwest` is in the stock binary for three CLI clients; it brings `hyper-util`, `url`, the `icu_*` family | acceptable; after A3 it sits in one crate. Do not hand-roll an HTTP client | 0 | - | keep |
| D6 | `repl` costs 86 packages for `fgds repl` and `fgds tui` | put `repl` behind a default-on cargo feature of `fgds`, so a project can build without it; no code change in the plugin | `+10` | none | P2 |
| D7 | `nix` (repl) and `rustix` (comm-uart) both wrap termios | after A4 (`tokio-serial`), `rustix` leaves the direct list; or use `rustix` in both | `±20` | low | P2 |
| D8 | `async-trait` in the public traits | keep. Native `async fn` in traits is not usable with `dyn` yet; revisit when it is | 0 | - | keep |
| D9 | Vendored JavaScript (Lit ×3, Chart.js 205 KB) has no recorded version or update procedure | `THIRD_PARTY.md` with version, URL and checksum; one Lit (A5) | `+20` | none | P1 |
| D10 | `miniz_oxide` is a direct dependency of `data-products` for one use; `flate2` is the mainstream front end | keep `miniz_oxide`; it is already in the tree through other crates and has no C code | 0 | - | keep |
| D11 | Playwright is pinned (`1.60.0`) and installed at test time into `target/browser-venv`; Python test dependencies have no lock file | `tests/requirements.txt`, cached in CI | `+5` | none | P2 |

Health: every direct dependency is a mainstream, actively maintained crate (tokio, axum, clap, serde, rusqlite,
reqwest, ratatui, rustyline, time, tracing). None is a single-maintainer niche crate. That part of the owner's
request ("well-supported crates") is met, with the exceptions listed in A4.

---

## 6. Ordered refactoring plan

Each step is independent of the later ones, leaves `scripts/check.sh` green, and can be reviewed alone.
Sizes are net lines; "day" means one engineer.

| # | Step | Findings | Size | Verify with |
|---|---|---|---|---|
| 1 | Pin the F Prime revision; make the browser check pick its channel from the dictionary; get `check.sh` green | T1 | 15 lines, 0.5 day | full `check.sh` |
| 2 | Split `check.sh` into `unit`, `ref`, `compare`; three CI jobs with caches; `compare` nightly | T2 | 80 lines, 1 day | CI run times |
| 3 | Add `deny.toml`, `cargo deny`, `rust-toolchain.toml`, inherit `rust-version`, fix the four manifest warnings | D1, D2, T9 | 80 lines, 0.5 day | job `unit` |
| 4 | Write `README.md`, `docs/plugins.md`, `CONTRIBUTING.md`; move known gaps to `docs/known-limitations.md`; delete `HANDOFF.md` and `deviations.md` | section 4 | prose, 2 days | a newcomer follows the README |
| 5 | Delete `RouteAccess`/`Access`; replace `EmbeddedFiles` by a slice; single source for tab id and title | A7, A8, A6 | -120 lines, 0.5 day | `cargo test`, browser check, example |
| 6 | Replace hand-rolled base64, hex, CRC duplicates and calendar code by crates and one core helper | A4 (not UART) | -130 lines, 0.5 day | `cargo test`, `tests/seq` |
| 7 | One Lit: delete the two plugin copies; add `THIRD_PARTY.md` | A5 (first half), D9 | -2 files, 0.5 day | browser check |
| 8 | `fgds_core::kinds` with constants and typed bodies for event, channel, command; consumers declare `requires_kinds` | A1 | 450 lines touched, 2 days | all fixtures and vectors unchanged |
| 9 | `PluginConfig::parse`; factories validate; remove `add_option_check` where unused | A2 | -110 lines, 1 day | `tests/cli/options.py` |
| 10 | `crates/fgds-client`; port `online`, `repl`, `files` CLI; typed client error; remove `Error::Other` | A3, A11 | -150 lines net, 2 days | `tests/repl`, `tests/tui`, `tests/cli`, `tests/files` |
| 11 | `tests/lib` on top of `fgds_client`; port each `tests/*/check.py`; replace sleeps by `wait_for` | T4, T6 | -250 lines, 2 days, one directory at a time | each `run.sh` |
| 12 | Browser and files checks as pytest, one test per tab; robustness test out of the default run | T5, T3 | 600 lines moved, 1.5 days | same assertions pass |
| 13 | Scripted-adapter tests for plugin routes in `cargo test`; shrink the against-`Ref` scripts to one smoke test per feature | T8 | +400 / -500, 3 days | coverage of routes by `cargo test` |
| 14 | Bound the pipeline queue under a hung storage; row limit on filtered queries; decide and implement schema migration and retention | A14 | 220 lines, 3 days | storage conformance suite, `tests/storage` |
| 15 | Upgrade `axum`, `thiserror`, `rusqlite`, `tokio-tungstenite`; narrow the `fgds-core` surface to a prelude; add `cargo-semver-checks`; tag 0.2.0 as the first versioned plugin interface | D3, A9 | 150 lines, 1.5 days | example and trial plugin compile unchanged apart from imports |
| 16 | `<gds-table>` in the shell; port six tabs; this also delivers paging and scroll lock from the open-work list | A5 (second half) | +300 / -600, 3 days | browser check |
| 17 | Product wording: remove "as the Python GDS" from help and comments, default the TCP listener to loopback, write the migration page; fold `fgds-offline` into the core; move `MemoryStorage` | A12, A10 | 350 lines touched, 1.5 days | `tests/link`, `tests/cli` |
| 18 | `tokio-serial` for `comm-uart`; `repl` behind a cargo feature; macOS CI job | A4 (UART), D6, D7 | -100 lines, 1 day | pty test, macOS build |
| 19 | Retire the per-push Python comparison: keep the frozen fixtures and vectors, move `tests/compare` to the nightly job or delete it | A12, T2 | -1,000 lines when deleted, 0.5 day | fixtures still pass |

Steps 1 to 4 are the P0 set (4 days). Steps 5 to 13 are the P1 structural work (about 12 days). The rest can
follow in any order.

---

## 7. Good things that must NOT be changed

- **The record as the single data model** (`seq`, `run`, `kind`, `id`, `entity`, `raw`, `meta`, `body`) shared by
  plugins, storage, API, stream, UI and Python. Everything composes because of it. Type the stock bodies (A1); do not replace the model.
- **Compile-time plugin composition** (`Gds::builder().with_defaults().without(..).with(..).run()`), no
  dynamic loading. One line per stock plugin in `crates/fgds/src/lib.rs`.
- **The registry's startup conflict check** that names both plugins, and the decoder ambiguity check.
- **`unsafe_code = "forbid"`** across the workspace and the script check that every crate inherits it.
- **The rule that plugins do not depend on plugins**, and its check. Fix the string coupling (A1) inside this rule, not by relaxing it.
- **Fault containment**: decoder panics become `gds.decode_error` records, handler panics become
  `gds.plugin_fault`, a tab that throws gets an error panel. All three are tested.
- **Storage behind a trait with a conformance suite** run against every implementation
  (`crates/fgds-core/src/testing/conformance.rs`).
- **The pipeline order** (number, store, broadcast) with sequence reservation, and `storage_gap` /
  `storage_recovered` records instead of silent loss.
- **Layered framing** (`add_framing_layer`, `add_framing_profile`) with metadata that decoders can match on.
- **Display hardening**: `fgds_core::visible` for terminal output, text-only rendering in the page, the
  Content Security Policy, the `Origin` check on the API.
- **Golden fixtures and vectors** in `fixtures/` (framing, command arguments, sequences, data products). Freeze them; do not delete them with the Python comparison.
- **The free-port, own-output-directory discipline of the test scripts**, and the "nothing left behind"
  check at the end of `check.sh` (no stray files, no stray processes).
- **No frontend build step**: plain ES modules and custom elements served from the binary.
- **Small functions, no `TODO`s, two `#[allow]`s.** Keep clippy at `-D warnings`.
- **`examples/custom-gds`** as a compiled, tested example. It is the best documentation in the repository; build the plugin guide on it.
- **`docs/repl.md` and `docs/tui.md`**: user-facing, accurate, with stated limits. This is the tone the rest of the documentation should have.

---

## Appendix: how this audit was done

- Read `README.md`, `HANDOFF.md`, both design documents, every `Cargo.toml`, `scripts/`, the workflow, all of
  `crates/fgds-core` and `crates/fgds`, and the structure and selected files of each plugin, the shell UI,
  `python/` and `tests/`.
- Ran `cargo fmt --check`, `cargo clippy --workspace --all-targets -- -D warnings`,
  `cargo test --workspace`, `cargo build --workspace --all-targets`: all pass.
- Ran `COMPARE=1 FPRIME=~/repos/fprime scripts/check.sh`: fails in `tests/browser/run.sh` (T1). Ran the remaining `tests/*/run.sh` and the three comparison runs separately: all pass; times in section 3.
- Built and ran the throw-away plugin of section 2 outside the repository; it is not committed.
- Dependency data from `cargo metadata` and `Cargo.lock`. No advisory database was consulted.

Not verified: a cold full run time (the `Ref` builds were cached), macOS or Windows builds, hardware serial
ports, and the browser checks after line 468 of `ui.py`, which never ran.
