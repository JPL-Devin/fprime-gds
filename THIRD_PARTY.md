# Third-party files

JavaScript libraries kept in this repository and served by the binary. Each is kept once. There is no package
manager for the page: an update replaces the files below with those of the new release.

| Library | Version | Licence | Files | Used by | Origin |
|---|---|---|---|---|---|
| Lit | 3.2.1 (`lit-html` 3.2.1, `lit-element` 4.1.1, `@lit/reactive-element` 2.0.4) | BSD-3-Clause | `crates/fgds-shell/ui/lit.js` | every tab, as `/ui/lit.js` | <https://lit.dev>, the bundle `lit-core.min.js` of the `lit` package |
| CodeMirror 5 | 5.65.21 | MIT | `plugins/sequences/ui/codemirror/` (`codemirror.js`, `codemirror.css`, the add-ons `lint.js`, `show-hint.js`, `show-hint.css`) | the editor of the Sequences tab | <https://codemirror.net/5/> |
| Chart.js | 4.4.1 | MIT | `plugins/charts/ui/chart.umd.js` | the Charts tab and the `chart` widget of the Dashboard | <https://www.chartjs.org> |

The licence of CodeMirror is `plugins/sequences/ui/codemirror/LICENSE.md`, the one of Chart.js
`plugins/charts/ui/chart.LICENSE.md`. `lit.js` carries its copyright and licence identifier in its first lines.

To update a library: replace its files with the same files of the new release, change the version in this table
and run `scripts/check.sh ref`, which runs the browser checks. The version of each file is in the file itself: `CodeMirror.version` in
`codemirror.js`, the first comment of `chart.umd.js`, and `litHtmlVersions` in `lit.js`.

The Rust dependencies are listed in `Cargo.lock`; `cargo deny check` reads their licences against `deny.toml`.
