import { useState, type FormEvent } from "react";
import { api } from "../api";
import { isMoney, isQty } from "../decimal";
import { ErrorBox, Page, useAction, useLoad } from "../ui";

type Tab = "items" | "partners" | "warehouses";
const TABS: [Tab, string][] = [["items", "Items"], ["partners", "Vendors & customers"], ["warehouses", "Warehouses"]];

export default function Master() {
  const [tab, setTab] = useState<Tab>("items");
  return (
    <Page title="Items, vendors and warehouses" back="/">
      <div className="chips" role="tablist">
        {TABS.map(([k, label]) => <button key={k} role="tab" aria-selected={tab === k} className={`chip ${tab === k ? "on" : ""}`} onClick={() => setTab(k)}>{label}</button>)}
      </div>
      {tab === "items" && <Items />}
      {tab === "partners" && <Partners />}
      {tab === "warehouses" && <Warehouses />}
      <p className="muted">Loading many at once? Use <a href="#/import">Import from Excel</a>.</p>
    </Page>
  );
}

function Items() {
  const list = useLoad(api.items, []);
  const act = useAction();
  const [f, setF] = useState({ sku: "", name: "", kind: "raw", uom: "pcs", reorder_level: "0", sale_price: "0" });
  const valid = f.sku.trim() && f.name.trim() && isQty(f.reorder_level) && isMoney(f.sale_price);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body = { ...f, sku: f.sku.trim(), name: f.name.trim(), uom: f.uom.trim() || "pcs" };
    if (await act.run(() => api.createItem(body), `item-${JSON.stringify(body)}`)) { setF({ ...f, sku: "", name: "" }); list.reload(); }
  };
  return (
    <>
      <form className="inline" onSubmit={submit}>
        <label>SKU<input value={f.sku} maxLength={50} onChange={(e) => setF({ ...f, sku: e.target.value })} /></label>
        <label>Name<input value={f.name} maxLength={200} onChange={(e) => setF({ ...f, name: e.target.value })} /></label>
        <label>Type
          <select value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>
            <option value="raw">Raw material</option><option value="finished">Finished product</option>
          </select>
        </label>
        <label>Unit<input value={f.uom} maxLength={10} onChange={(e) => setF({ ...f, uom: e.target.value })} /></label>
        <label>Reorder level<input inputMode="decimal" value={f.reorder_level} aria-invalid={!isQty(f.reorder_level)} onChange={(e) => setF({ ...f, reorder_level: e.target.value })} /></label>
        <label>Sale price (₹)<input inputMode="decimal" value={f.sale_price} aria-invalid={!isMoney(f.sale_price)} onChange={(e) => setF({ ...f, sale_price: e.target.value })} /></label>
        <ErrorBox error={act.error} />
        <button className="primary" disabled={!valid || act.busy}>Add item</button>
      </form>
      <ErrorBox error={list.error} />
      <table><thead><tr><th>SKU</th><th>Name</th><th>Type</th><th>Unit</th></tr></thead>
        <tbody>{list.data?.map((i) => <tr key={i.id}><td>{i.sku}</td><td>{i.name}</td><td>{i.kind === "raw" ? "Raw" : "Finished"}</td><td>{i.uom}</td></tr>)}</tbody></table>
      {list.data?.length === 0 && <p className="muted">No items yet.</p>}
    </>
  );
}

function Partners() {
  const customers = useLoad(() => fetchAll(), []);
  const act = useAction();
  const [f, setF] = useState({ kind: "vendor", name: "", gstin: "" });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body = { kind: f.kind, name: f.name.trim(), gstin: f.gstin.trim() || null };
    if (await act.run(() => api.createPartner(body), `partner-${JSON.stringify(body)}`)) { setF({ ...f, name: "", gstin: "" }); customers.reload(); }
  };
  return (
    <>
      <form className="inline" onSubmit={submit}>
        <label>Type
          <select value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}><option value="vendor">Vendor</option><option value="customer">Customer</option></select>
        </label>
        <label>Name<input value={f.name} maxLength={200} onChange={(e) => setF({ ...f, name: e.target.value })} /></label>
        <label>GSTIN (optional)<input value={f.gstin} maxLength={20} onChange={(e) => setF({ ...f, gstin: e.target.value })} /></label>
        <ErrorBox error={act.error} />
        <button className="primary" disabled={!f.name.trim() || act.busy}>Add</button>
      </form>
      <table><thead><tr><th>Name</th><th>Type</th><th>GSTIN</th></tr></thead>
        <tbody>{customers.data?.map((p) => <tr key={p.id}><td>{p.name}</td><td>{p.kind === "vendor" ? "Vendor" : "Customer"}</td><td>{p.gstin ?? ""}</td></tr>)}</tbody></table>
    </>
  );
}
const fetchAll = async () => {
  const [v, c] = await Promise.all([api.vendors(), api.customers()]);
  return [...v, ...c];
};

function Warehouses() {
  const list = useLoad(api.warehouses, []);
  const act = useAction();
  const [f, setF] = useState({ code: "", name: "" });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body = { code: f.code.trim().toUpperCase(), name: f.name.trim() };
    if (await act.run(() => api.createWarehouse(body), `wh-${JSON.stringify(body)}`)) { setF({ code: "", name: "" }); list.reload(); }
  };
  return (
    <>
      <form className="inline" onSubmit={submit}>
        <label>Code (short, e.g. MAIN)<input value={f.code} maxLength={20} onChange={(e) => setF({ ...f, code: e.target.value })} /></label>
        <label>Name<input value={f.name} maxLength={100} onChange={(e) => setF({ ...f, name: e.target.value })} /></label>
        <ErrorBox error={act.error} />
        <button className="primary" disabled={!f.code.trim() || !f.name.trim() || act.busy}>Add warehouse</button>
      </form>
      <table><thead><tr><th>Code</th><th>Name</th></tr></thead>
        <tbody>{list.data?.map((w) => <tr key={w.id}><td>{w.code}</td><td>{w.name}</td></tr>)}</tbody></table>
    </>
  );
}
