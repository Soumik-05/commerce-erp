import { useState, type FormEvent } from "react";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { isMoney, isQty } from "../decimal";
import { inr, qty } from "../format";
import { ErrorBox, Page, useAction, useLoad } from "../ui";

const ImportHint = () => {
  const { can } = useAuth();
  return can("import.write") ? <p className="muted">Loading many at once? Use <Link to="/import">Import from Excel</Link>.</p> : null;
};

/** Items: everyone who works with them sees the list; adding one needs master.write. */
export function Items() {
  const { can } = useAuth();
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
    <Page title="Items">
      {can("master.write") && (
        <form className="inline" aria-label="Add an item" onSubmit={submit}>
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
      )}
      <ErrorBox error={list.error} />
      {list.loading && !list.data && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="empty">No items yet.{can("master.write") && " Add the first one above."}</p>}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Items">
          <thead><tr><th>SKU</th><th>Name</th><th>Type</th><th>Unit</th><th className="num">Reorder level</th><th className="num">Sale price</th></tr></thead>
          <tbody>{list.data.map((i) => (
            <tr key={i.id}><td>{i.sku}</td><td>{i.name}</td><td>{i.kind === "raw" ? "Raw material" : "Finished product"}</td><td>{i.uom}</td>
              <td className="num">{qty(i.reorder_level ?? "")}</td><td className="num">{i.sale_price ? inr(i.sale_price) : ""}</td></tr>
          ))}</tbody>
        </table></div>
      )}
      <ImportHint />
    </Page>
  );
}

/** Suppliers (?kind=vendor) and customers (?kind=customer): one page each, adding needs master.write. */
export function Partners() {
  const [params] = useSearchParams();
  const kind = params.get("kind");
  if (kind !== "vendor" && kind !== "customer") return <Navigate to="/partners?kind=vendor" replace />;
  return <PartnerList key={kind} kind={kind} />;
}

function PartnerList({ kind }: { kind: "vendor" | "customer" }) {
  const { can } = useAuth();
  const list = useLoad(kind === "vendor" ? api.vendors : api.customers, [kind]);
  const act = useAction();
  const [f, setF] = useState({ name: "", gstin: "" });
  const one = kind === "vendor" ? "supplier" : "customer";
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body = { kind, name: f.name.trim(), gstin: f.gstin.trim() || null };
    if (await act.run(() => api.createPartner(body), `partner-${JSON.stringify(body)}`)) { setF({ name: "", gstin: "" }); list.reload(); }
  };
  return (
    <Page title={kind === "vendor" ? "Suppliers" : "Customers"}>
      {can("master.write") && (
        <form className="inline" aria-label={`Add a ${one}`} onSubmit={submit}>
          <label>Name<input value={f.name} maxLength={200} onChange={(e) => setF({ ...f, name: e.target.value })} /></label>
          <label>GSTIN (optional)<input value={f.gstin} maxLength={20} onChange={(e) => setF({ ...f, gstin: e.target.value })} /></label>
          <ErrorBox error={act.error} />
          <button className="primary" disabled={!f.name.trim() || act.busy}>Add {one}</button>
        </form>
      )}
      <ErrorBox error={list.error} />
      {list.loading && !list.data && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="empty">No {one}s yet.{can("master.write") && " Add the first one above."}</p>}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label={kind === "vendor" ? "Suppliers" : "Customers"}>
          <thead><tr><th>Name</th><th>GSTIN</th><th className="num">Payment terms</th></tr></thead>
          <tbody>{list.data.map((p) => (
            <tr key={p.id}><td>{p.name}</td><td>{p.gstin ?? ""}</td>
              <td className="num">{p.payment_terms_days === undefined ? "" : `${p.payment_terms_days} days`}</td></tr>
          ))}</tbody>
        </table></div>
      )}
    </Page>
  );
}

/** Warehouses: the list for everyone who works with stock; adding one needs master.write. */
export function Warehouses() {
  const { can } = useAuth();
  const list = useLoad(api.warehouses, []);
  const act = useAction();
  const [f, setF] = useState({ code: "", name: "" });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body = { code: f.code.trim().toUpperCase(), name: f.name.trim() };
    if (await act.run(() => api.createWarehouse(body), `wh-${JSON.stringify(body)}`)) { setF({ code: "", name: "" }); list.reload(); }
  };
  return (
    <Page title="Warehouses">
      {can("master.write") && (
        <form className="inline" aria-label="Add a warehouse" onSubmit={submit}>
          <label>Code (short, e.g. MAIN)<input value={f.code} maxLength={20} onChange={(e) => setF({ ...f, code: e.target.value })} /></label>
          <label>Name<input value={f.name} maxLength={100} onChange={(e) => setF({ ...f, name: e.target.value })} /></label>
          <ErrorBox error={act.error} />
          <button className="primary" disabled={!f.code.trim() || !f.name.trim() || act.busy}>Add warehouse</button>
        </form>
      )}
      <ErrorBox error={list.error} />
      {list.loading && !list.data && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="empty">No warehouses yet.{can("master.write") && " Add the first one above."}</p>}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Warehouses">
          <thead><tr><th>Code</th><th>Name</th></tr></thead>
          <tbody>{list.data.map((w) => <tr key={w.id}><td>{w.code}</td><td>{w.name}</td></tr>)}</tbody>
        </table></div>
      )}
    </Page>
  );
}
