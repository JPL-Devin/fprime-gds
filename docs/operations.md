# Running fgds

## One command

```
fgds run --deployment <directory> [--open]
```

starts the GDS, then the flight application, and with `--open` the page in the browser. `<directory>` is the
build artefact directory of a deployment (`build-artifacts/<platform>/<name>`, holding `dict/` and `bin/`), or a
directory whose `build-artifacts` holds exactly one deployment (the project or the deployment directory). The
dictionary is the `*Dictionary.json` of `dict/`, the application the one file of `bin/`.

| Option | Effect |
|---|---|
| `--deployment <directory>` | Dictionary and application of a deployment that was built |
| `--dictionary <file>` | This dictionary, not the one of the deployment |
| `--app <path>` | This application, with or without `--deployment` |
| `--no-app` | With `--deployment`: its dictionary only; the application is started by hand |
| `--open` | Open the page in the browser |

The application is started once the link listens, with `-a <host> -p <port>` of `--comm-tcp-address` when the
adapter is `tcp-server` (the default) and no argument otherwise. What it prints is in `app.log` of the run
directory. If it ends, the GDS says so in its log and keeps running. Ctrl-C (or a terminate signal) stops the
link, stores what was accepted, then asks the application to end and kills it if it has not after 2 s.

## Where the link listens

| Adapter | Option | Default |
|---|---|---|
| `tcp-server` | `--comm-tcp-address` | `127.0.0.1:50000` |
| `udp` | `--comm-udp-recv-address`, `--comm-udp-recv-port` | `127.0.0.1` |

The defaults take flight software on this machine only. For flight software on another machine, name the
address of an interface, or `0.0.0.0` for all of them: whoever reaches that port can send bytes the GDS decodes
and read the commands it sends. The page and the API (`--bind`) are on `127.0.0.1:5000`.

The GDS writes only frames to the link. The Python GDS also writes the text `sitting well` twice a second, to
find out that a TCP peer has left; flight software discards it as bytes outside a frame, and `fgds` finds a
peer that left by reading the socket.

## The run directory

With `--logs <directory>` (default `logs`) every run has its own directory, `<logs>/<start time>/`, and
everything the run writes is in it:

| File | Content |
|---|---|
| `gds.db` | The records (unless `--database <file>` keeps one database across runs) |
| `raw.log` | The bytes received from and sent to the link |
| `app.log` | The output of the application started with `--app` or `--deployment` |
| `files/downlink/` | Downlinked files |
| `files/uplink/` | Copies of the files uploaded through the page or the API |

`--files-directory <directory>` keeps the files of every run in one place instead.

## The database

- **Durability.** Every commit is synchronised to the disk (`synchronous = FULL` with a write-ahead log): what
  the status counts as stored survives a kill of the process and a power loss. A killed GDS loses the records
  accepted during its last commit, a few milliseconds of them.
- **Damage.** The file is checked when it is opened (`PRAGMA quick_check`). A damaged file is refused by name
  and left as it is: restore a copy, or name another file.
- **Versions.** A database of an earlier version of `fgds` is copied to `<file>.bak` and then migrated; one of
  a later version is refused.
- **Retention.** `--storage-sqlite-keep-runs <n>` deletes, at start, the runs before the last `n` of a database
  kept across runs. The file does not shrink; the room is used again.
- **Status.** `GET /api/v1/status`, `storage`: `size_bytes`, `free_bytes` of the disk, `low_space` (and a
  warning) below `--storage-sqlite-min-free-mb` (default 500), read every 5 s.

## When storage fails or hangs

A record waits for storage at most 2 s. After that, storage is `failed` in the status and records are
delivered live at once, marked `stored: false`; nothing waits and nothing accumulates. `storage.unstored`
counts the records that were not written and `storage.gap` gives their first and last sequence number. Each
failed commit is one more attempt: when one succeeds the state is `ok` again and the gap is a record of the
database.

## History queries

A page of `GET /api/v1/records` holds at most 10,000 records (1,000 by default) and `next` is the cursor of the
following page (`after_seq`). A filter that matches few records reads at most 100,000 rows a page: such a page
can be short, or empty, and still have a `next`; the history ends when `next` is absent.

## Plugins that need other plugins

A plugin names the record kinds and the routes it needs in its manifest (`requires_kinds`,
`requires_routes`). `fgds run` and `fgds check` refuse a set of plugins in which one is missing, naming both:
disable the dependent plugin too.
