# The web page

`fgds` serves one page (by default `http://127.0.0.1:5000`). Each tab is a plugin; this page describes what the
tabs share and the tabs whose controls need a word.

## Header

- **Run selector.** `Run N (live)` is what the GDS receives now. Any older run of the database can be chosen: the
  page is then loaded as `/?run=N` and shows the records and the dictionary of that run, read only. Nothing new
  arrives, and sending a command or switching the link is disabled. Uplink, Downlink, Logs and Sequences always
  show the live GDS.
- **GDS** and **Link** badges: whether the page reaches the GDS, and the state of the flight link
  (`connected`, `disconnected`, `disabled`) with its last error as a tooltip. The round light next to them is
  green while records arrive.
- **Theme** switch, light or dark, remembered by the browser.

## Tables

Commanding history, Events, Channels, Uplink, Downlink, Dictionaries, Logs and the tables of Advanced are one
component (`crates/fgds-shell/ui/table.js`, `<gds-table>`); a plugin tab uses it by giving it rows and columns.

- **Filter**: words separated by spaces must all be in the row, case ignored; `a -or- b` takes either.
- **Sort**: click a column title; click again for the other direction, a third time for the order received.
- **Pages** of 50, 200 or 1000 rows with `First`, `<`, `>`, `Last`. Only the page shown is in the document, so a
  table of several 100,000 rows answers at once.
- **Follow latest**: when set, the table stays on the newest rows. When cleared, the rows shown are held and the
  button counts what arrived since.
- **Columns**: which columns are shown, remembered by the browser.
- **Export CSV**: the rows the filters keep, with the columns shown.

Events also filters by severity and component and colours a row by its severity. Channels filters by component,
shows how long ago each value was received (`Age`) and shows an array or a structure as a list of
members that opens. The Events and Channels `Clear` buttons empty the table of this browser; the records stay in
the GDS.

## Commanding

The command is chosen from a list that a search box narrows to the names holding the text typed. Each argument has the
input of its type (a select for an enumeration or a boolean, a number input for a float, one
input per member of an array or a structure) and a tooltip with its type and its dictionary annotation. A value
that the type refuses is marked and the command is not sent. A row of the history is sent again with `Resend`
or put back in the form with `Load`.

## Advanced

- **Link and storage**: state, last error, and the link switch.
- **Received**: the count of each record kind since the GDS started.
- **Problems**: discarded bytes, packets no decoder matches, decode errors, plugin faults and storage gaps, with
  the reason and the packet. `Clear` hides the ones listed, in this browser, also after a reload; the records
  stay in the GDS.
- Versions, the tabs with their plugins, and the runs of the database.
- `channels_display_last_received`: show the sample received last instead of the one with the newest flight time.

Settings of the Python page that do not exist, because they tune its polling: the polling intervals (nothing is
polled: records arrive on a WebSocket), `event_buffer_size` and `command_buffer_size` (the page pages through
all stored records; Events keeps the last 200,000 in the browser), `response_object_limit` (the record API pages
by itself) and `compact_commanding` (the form is one compact layout).
