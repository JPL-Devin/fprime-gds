// The Data Products tab: the indexed products with their header fields, the decoded header
// and records of the selected one, and its file and JSON export to save (DP-2..5).
import { LitElement, html, nothing } from "/ui/lit.js";

const KIND = "fprime.data_product";
const SHOWN = 500; // records drawn at once; the others are reached with the filter or `Show all`
const COLUMNS = [
  ["container", "Container"],
  ["container_id", "Id"],
  ["time", "Flight time"],
  ["priority", "Priority"],
  ["size", "Size"],
  ["source", "Source"],
  ["validation", "Validation"],
];

// The text of one column of one product: what is shown and what the filter matches.
function cell(product, column) {
  switch (column) {
    case "time":
      return product.time ? `${product.time.seconds}.${String(product.time.microseconds).padStart(6, "0")}` : "";
    case "source":
      return product.missing ? "missing" : product.sources.map((s) => `${s.source}: ${s.path}`).join(", ");
    case "validation":
      return product.valid ? "valid" : product.error || "invalid";
    default:
      return product[column] === null || product[column] === undefined ? "" : String(product[column]);
  }
}

// A decoded value as rows of [label, text]: nested members and elements are indented.
function rows(value, label, depth, out) {
  if (value !== null && typeof value === "object") {
    if (label !== null) out.push([depth, label, Array.isArray(value) ? `${value.length} elements` : ""]);
    for (const [key, item] of Object.entries(value)) rows(item, Array.isArray(value) ? `[${key}]` : key, depth + 1, out);
  } else {
    // A record that is one scalar has no label.
    out.push([Math.max(depth, 0), label ?? "", String(value)]);
  }
  return out;
}

class DataProductsTab extends LitElement {
  static properties = {
    products: { state: true },
    filters: { state: true },
    selected: { state: true },
    detail: { state: true },
    failure: { state: true },
    recordFilter: { state: true },
    all: { state: true },
  };

  createRenderRoot() { return this; }

  constructor() {
    super();
    this.products = new Map();
    this.filters = {};
    this.selected = null;
    this.detail = null;
    this.failure = null;
    this.recordFilter = "";
    this.all = false;
  }

  connectedCallback() {
    super.connectedCallback();
    // Replay the index of this run, then follow it: each record replaces its entity.
    this.stop = this.gds.records.subscribe({ kinds: [KIND], afterSeq: 0 }, (record) => {
      this.products = new Map(this.products).set(record.entity, record.body);
      if (record.entity === this.selected) this.select(record.entity);
    });
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    if (this.stop) this.stop();
  }

  async select(hash) {
    if (this.selected !== hash) Object.assign(this, { recordFilter: "", all: false });
    this.selected = hash;
    this.detail = null;
    this.failure = null;
    try {
      const detail = await this.gds.api.get(`/data-products/${encodeURIComponent(hash)}`);
      if (this.selected === hash) this.detail = detail;
    } catch (error) {
      if (this.selected === hash) this.failure = error.message;
    }
  }

  visible() {
    const wanted = Object.entries(this.filters).filter(([, text]) => text);
    return [...this.products.values()].filter((product) =>
      wanted.every(([column, text]) => cell(product, column).toLowerCase().includes(text.toLowerCase())));
  }

  render() {
    const products = this.visible();
    const choose = (product) => (event) => {
      if (event.type === "click" || event.key === "Enter" || event.key === " ") { event.preventDefault(); this.select(product.hash); }
    };
    return html`
      <h2>Data Products</h2>
      <table class="gds products">
        <thead>
          <tr>${COLUMNS.map(([, title]) => html`<th>${title}</th>`)}</tr>
          <tr>${COLUMNS.map(([column, title]) => html`<th><input type="search"
            aria-label="Filter ${title}" placeholder="filter" .value=${this.filters[column] || ""}
            @input=${(event) => { this.filters = { ...this.filters, [column]: event.target.value }; }}></th>`)}</tr>
        </thead>
        <tbody>
          ${products.map((product) => html`
            <tr class="choice" tabindex="0" aria-selected=${product.hash === this.selected} @click=${choose(product)} @keydown=${choose(product)}>
              ${COLUMNS.map(([column]) => html`<td class=${column === "validation" && !product.valid
                || column === "source" && product.missing ? "bad error-text" : ""}>${cell(product, column)}</td>`)}
            </tr>`)}
        </tbody>
      </table>
      ${products.length ? nothing : html`<div class="muted empty">${this.products.size ? "No rows." : "No data product indexed in this run."}</div>`}
      ${this.selected ? this.renderDetail() : nothing}`;
  }

  renderDetail() {
    if (this.failure) return html`<div class="panel bad error-text" role="alert">${this.failure}</div>`;
    if (!this.detail) return html`<div class="panel muted">Decoding…</div>`;
    const { product, decoded, error } = this.detail;
    const lines = (value) => rows(value, null, -1, []);
    const address = `/api/v1/data-products/${encodeURIComponent(product.hash)}`;
    return html`
      <div class="panel">
        <h3>${product.name}</h3>
        <div class="toolbar">
          ${product.missing ? nothing : html`<a class="action secondary raw" download href="${address}/raw">Download file</a>`}
          ${decoded ? html`<a class="action secondary export" download href="${address}/export">Export JSON</a>` : nothing}
        </div>
        ${product.error ? html`<p class="bad error-text">Validation: ${product.error}</p>` : nothing}
        ${error ? html`<p class="bad error-text">${error.code === "missing" ? "Missing" : "Not decoded"}: ${error.message}</p>` : nothing}
        ${decoded ? html`
          <h3>Header</h3>
          <table class="gds tree"><tbody>${lines(decoded.Header).map(([depth, label, text]) =>
            html`<tr><td class="mono pre">${"  ".repeat(depth)}${label}</td><td class="mono">${text}</td></tr>`)}</tbody></table>
          ${this.renderRecords(decoded.Records, lines)}` : nothing}
      </div>`;
  }

  // One row per record: its place in the product, its name and identifier, and its value (a structure
  // or an array one member per line).
  renderRecords(records, lines) {
    const wanted = this.recordFilter.toLowerCase();
    const listed = records.map((record, index) => ({
      index, name: record.Record.record_name, id: record.Record.record_id,
      value: lines(record.Data).map(([depth, label, text]) => `${"  ".repeat(depth)}${label}${label && text ? ": " : ""}${text}`).join("\n"),
    })).filter((r) => `${r.name}\n${r.id}\n${r.value}`.toLowerCase().includes(wanted));
    const shown = this.all ? listed : listed.slice(0, SHOWN);
    return html`
      <h3>Records (${records.length})</h3>
      <div class="toolbar">
        <label>Filter <input type="search" class="record-filter" placeholder="filter records" .value=${this.recordFilter}
          @input=${(event) => { this.recordFilter = event.target.value; }}></label>
      </div>
      <table class="gds records">
        <thead><tr><th>#</th><th>Record</th><th>Id</th><th>Value</th></tr></thead>
        <tbody>${shown.map((r) => html`<tr>
          <td class="nowrap mono">${r.index}</td><td class="mono">${r.name}</td><td class="nowrap mono">${r.id}</td><td class="mono pre value">${r.value}</td></tr>`)}</tbody>
      </table>
      ${shown.length < listed.length ? html`<p>${shown.length} of ${listed.length} records shown.
        <button class="all" @click=${() => { this.all = true; }}>Show all</button></p>` : nothing}`;
  }
}
customElements.define("data-products-tab", DataProductsTab);

export default { id: "data-products", title: "Data Products", element: "data-products-tab" };
