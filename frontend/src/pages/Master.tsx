import { useState, type FormEvent } from "react";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { compare, isMoney, isQty } from "../decimal";
import { inr, qty } from "../format";
import { isGstRate, isHsn, normaliseGstin, rate } from "../gst";
import type { GstState, Item, Partner, Warehouse } from "../types";
import { ErrorBox, Page, StatusBadge, useAction, useLoad } from "../ui";

const ImportHint = () => {
  const { can } = useAuth();
  return can("import.write") ? <p className="muted">Loading many at once? Use <Link to="/import">Import from Excel</Link>.</p> : null;
};

/** Items: everyone who works with them sees the list; adding or changing one needs master.write. Each item has a GST
 *  rate (required, 0 to 40 %) and may have an HSN code (roadmap 1.4). */
export function Items() {
  const { can } = useAuth();
  const list = useLoad(api.items, []);
  const act = useAction();
  const [f, setF] = useState({ sku: "", name: "", kind: "raw", uom: "pcs", reorder_level: "0", sale_price: "0", gst_rate: "", hsn_code: "" });
  const [editing, setEditing] = useState<Item | null>(null);
  const hsnOk = f.hsn_code.trim() === "" || isHsn(f.hsn_code.trim());
  const valid = f.sku.trim() && f.name.trim() && isQty(f.reorder_level) && isMoney(f.sale_price) && isGstRate(f.gst_rate) && hsnOk;
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body = { ...f, sku: f.sku.trim(), name: f.name.trim(), uom: f.uom.trim() || "pcs", gst_rate: f.gst_rate.trim(),
                   hsn_code: f.hsn_code.trim() || null };
    if (await act.run(() => api.createItem(body), `item-${JSON.stringify(body)}`)) { setF({ ...f, sku: "", name: "", hsn_code: "" }); list.reload(); }
  };
  const writes = can("master.write");
  return (
    <Page title="Items">
      {writes && (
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
          <GstFields rate={f.gst_rate} hsn={f.hsn_code} onRate={(v) => setF({ ...f, gst_rate: v })} onHsn={(v) => setF({ ...f, hsn_code: v })} id="new" />
          <ErrorBox error={act.error} />
          <button className="primary" disabled={!valid || act.busy}>Add item</button>
        </form>
      )}
      <ErrorBox error={list.error} />
      {list.loading && !list.data && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="empty">No items yet.{writes && " Add the first one above."}</p>}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Items">
          <thead><tr><th>SKU</th><th>Name</th><th>Type</th><th>Unit</th><th>HSN</th><th className="num">GST</th><th className="num">Reorder level</th>
            <th className="num">Sale price</th>{writes && <th></th>}</tr></thead>
          <tbody>{list.data.map((i) => (
            <tr key={i.id}><td>{i.sku}</td><td>{i.name}</td><td>{i.kind === "raw" ? "Raw material" : "Finished product"}</td><td>{i.uom}</td>
              <td>{i.hsn_code ?? ""}</td><td className="num">{rate(i.gst_rate)}</td>
              <td className="num">{qty(i.reorder_level ?? "")}</td><td className="num">{i.sale_price ? inr(i.sale_price) : ""}</td>
              {writes && <td><button className="link" aria-label={`Change ${i.name}`} onClick={() => setEditing(i)}>Change</button></td>}</tr>
          ))}</tbody>
        </table></div>
      )}
      {editing && <ItemChange key={editing.id} item={editing} done={() => { setEditing(null); list.reload(); }} cancel={() => setEditing(null)} />}
      <ImportHint />
    </Page>
  );
}

/** The GST rate (required, no default) and HSN code fields of an item form. */
function GstFields({ rate: r, hsn, onRate, onHsn, id }: { rate: string; hsn: string; onRate: (v: string) => void; onHsn: (v: string) => void; id: string }) {
  const rateOk = isGstRate(r), hsnOk = hsn.trim() === "" || isHsn(hsn.trim());
  return (
    <>
      <label>GST rate (%)<input inputMode="decimal" value={r} aria-invalid={r !== "" && !rateOk} aria-describedby={`${id}-rate-hint`}
                                onChange={(e) => onRate(e.target.value)} /></label>
      <span className="hint" id={`${id}-rate-hint`}>A percentage from 0 to 40, for example 0, 5, 18 or 40.</span>
      <label>HSN code<input inputMode="numeric" value={hsn} maxLength={8} aria-invalid={!hsnOk} aria-describedby={`${id}-hsn-hint`}
                            onChange={(e) => onHsn(e.target.value)} /></label>
      <span className="hint" id={`${id}-hsn-hint`}>Optional: 4, 6 or 8 digits.</span>
    </>
  );
}

/** Changes an item's GST rate, HSN code and sale price; sends only what changed. */
function ItemChange({ item, done, cancel }: { item: Item; done: () => void; cancel: () => void }) {
  const act = useAction();
  const [f, setF] = useState({ gst_rate: item.gst_rate, hsn_code: item.hsn_code ?? "", sale_price: item.sale_price ?? "0.00" });
  const changes: { gst_rate?: string; hsn_code?: string | null; sale_price?: string } = {};
  if (compare(f.gst_rate.trim(), item.gst_rate, 2) !== 0) changes.gst_rate = f.gst_rate.trim();
  if (f.hsn_code.trim() !== (item.hsn_code ?? "")) changes.hsn_code = f.hsn_code.trim() || null;
  if (compare(f.sale_price.trim(), item.sale_price ?? "0", 2) !== 0) changes.sale_price = f.sale_price.trim();
  const ok = isGstRate(f.gst_rate) && (f.hsn_code.trim() === "" || isHsn(f.hsn_code.trim())) && isMoney(f.sale_price);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (await act.run(() => api.updateItem(item.id, changes), `item-change-${item.id}-${JSON.stringify(changes)}`)) done();
  };
  return (
    <form className="inline" aria-label={`Change ${item.name}`} onSubmit={save}>
      <b>{item.sku} · {item.name}</b>
      <GstFields rate={f.gst_rate} hsn={f.hsn_code} onRate={(v) => setF({ ...f, gst_rate: v })} onHsn={(v) => setF({ ...f, hsn_code: v })} id={`item-${item.id}`} />
      <label>Sale price (₹)<input inputMode="decimal" value={f.sale_price} aria-invalid={!isMoney(f.sale_price)} onChange={(e) => setF({ ...f, sale_price: e.target.value })} /></label>
      <p className="muted">Orders and bills already made keep the rate and HSN code they were made with.</p>
      <ErrorBox error={act.error} />
      <button className="primary" disabled={!ok || Object.keys(changes).length === 0 || act.busy}>Save</button>
      <button type="button" className="link" onClick={cancel}>Cancel</button>
    </form>
  );
}

/** Suppliers (?kind=vendor) and customers (?kind=customer): one page each, adding needs master.write. */
export function Partners() {
  const [params] = useSearchParams();
  const kind = params.get("kind");
  if (kind !== "vendor" && kind !== "customer") return <Navigate to="/partners?kind=vendor" replace />;
  return <PartnerList key={kind} kind={kind} />;
}

/** A state code with its name: "Maharashtra (27)". */
const stateName = (states: GstState[] | null, code: string | null) =>
  code === null ? "" : `${states?.find((s) => s.code === code)?.name ?? "State"} (${code})`;

function PartnerList({ kind }: { kind: "vendor" | "customer" }) {
  const { can } = useAuth();
  const list = useLoad(kind === "vendor" ? api.vendors : api.customers, [kind]);
  const states = useLoad(api.gstStates, []);
  const act = useAction();
  const [f, setF] = useState({ name: "", gstin: "", state_code: "", address: "" });
  const [editing, setEditing] = useState<Partner | null>(null);
  const one = kind === "vendor" ? "supplier" : "customer";
  const gstin = normaliseGstin(f.gstin);
  const valid = f.name.trim() && (gstin !== "" || f.state_code !== "");
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body = { kind, name: f.name.trim(), gstin: gstin || null, state_code: f.state_code || null,
                   ...(f.address.trim() ? { address: f.address.trim() } : {}) };
    if (await act.run(() => api.createPartner(body), `partner-${JSON.stringify(body)}`)) { setF({ name: "", gstin: "", state_code: "", address: "" }); list.reload(); }
  };
  const writes = can("master.write");
  return (
    <Page title={kind === "vendor" ? "Suppliers" : "Customers"}>
      {writes && (
        <form className="inline" aria-label={`Add a ${one}`} onSubmit={submit}>
          <label>Name<input value={f.name} maxLength={200} onChange={(e) => setF({ ...f, name: e.target.value })} /></label>
          <label>GSTIN (optional)<input value={f.gstin} maxLength={20} onChange={(e) => setF({ ...f, gstin: e.target.value })} /></label>
          <StateSelect states={states.data} value={f.state_code} onChange={(v) => setF({ ...f, state_code: v })} id="new" />
          <label>Address (optional)<textarea value={f.address} maxLength={500} onChange={(e) => setF({ ...f, address: e.target.value })} /></label>
          <ErrorBox error={act.error} />
          <button className="primary" disabled={!valid || act.busy}>Add {one}</button>
        </form>
      )}
      <ErrorBox error={list.error} />
      {list.loading && !list.data && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="empty">No {one}s yet.{writes && " Add the first one above."}</p>}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label={kind === "vendor" ? "Suppliers" : "Customers"}>
          <thead><tr><th>Name</th><th>GSTIN</th><th>State</th>{kind === "customer" && <th>Type</th>}<th className="num">Payment terms</th>
            {writes && <th></th>}</tr></thead>
          <tbody>{list.data.map((p) => (
            <tr key={p.id}><td>{p.name}</td><td className="nowrap">{p.gstin ?? ""}</td><td>{stateName(states.data, p.state_code)}</td>
              {kind === "customer" && <td>{p.b2b ? "Business (B2B)" : "Consumer (B2C)"}</td>}
              <td className="num">{p.payment_terms_days === undefined ? "" : `${p.payment_terms_days} days`}</td>
              {writes && <td><button className="link" aria-label={`Change ${p.name}`} onClick={() => setEditing(p)}>Change</button></td>}</tr>
          ))}</tbody>
        </table></div>
      )}
      {editing && <PartnerChange key={editing.id} partner={editing} states={states.data}
                                 done={() => { setEditing(null); list.reload(); }} cancel={() => setEditing(null)} />}
    </Page>
  );
}

function StateSelect({ states, value, onChange, id }: { states: GstState[] | null; value: string; onChange: (v: string) => void; id: string }) {
  return (
    <>
      <label>State
        <select value={value} aria-describedby={`${id}-state-hint`} onChange={(e) => onChange(e.target.value)}>
          <option value="">Choose a state…</option>
          {states?.map((s) => <option key={s.code} value={s.code}>{s.name} ({s.code})</option>)}
        </select>
      </label>
      <span className="hint" id={`${id}-state-hint`}>With a GSTIN the state comes from it.</span>
    </>
  );
}

/** Changes a partner's GSTIN and state; sends only what changed. A new GSTIN brings its state (the server says so). */
function PartnerChange({ partner, states, done, cancel }: { partner: Partner; states: GstState[] | null; done: () => void; cancel: () => void }) {
  const act = useAction();
  const [f, setF] = useState({ gstin: partner.gstin ?? "", state_code: partner.state_code ?? "", address: partner.address ?? "" });
  const changes: { gstin?: string | null; state_code?: string; address?: string | null } = {};
  const g = normaliseGstin(f.gstin);
  if (g !== (partner.gstin ?? "")) changes.gstin = g || null;
  if (f.state_code !== (partner.state_code ?? "") && f.state_code !== "") changes.state_code = f.state_code;
  if (f.address.trim() !== (partner.address ?? "")) changes.address = f.address.trim() || null;
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (await act.run(() => api.updatePartner(partner.id, changes), `partner-change-${partner.id}-${JSON.stringify(changes)}`)) done();
  };
  return (
    <form className="inline" aria-label={`Change ${partner.name}`} onSubmit={save}>
      <b>{partner.name}</b>
      <label>GSTIN<input value={f.gstin} maxLength={20} onChange={(e) => setF({ ...f, gstin: e.target.value })} /></label>
      <StateSelect states={states} value={f.state_code} onChange={(v) => setF({ ...f, state_code: v })} id={`partner-${partner.id}`} />
      <label>Address<textarea value={f.address} maxLength={500} onChange={(e) => setF({ ...f, address: e.target.value })} /></label>
      <p className="muted">Orders, invoices and bills already made keep the state, GSTIN and address they were made with.</p>
      <ErrorBox error={act.error} />
      <button className="primary" disabled={Object.keys(changes).length === 0 || act.busy}>Save</button>
      <button type="button" className="link" onClick={cancel}>Cancel</button>
    </form>
  );
}

/** Warehouses: the list for everyone who works with stock; adding one, or making its stock (not) for sale (roadmap
 *  1.7: a returns quarantine for food that cannot be resold), needs master.write. */
export function Warehouses() {
  const { can } = useAuth();
  const list = useLoad(api.warehouses, []);
  const act = useAction();
  const [f, setF] = useState({ code: "", name: "", sellable: true });
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body = { code: f.code.trim().toUpperCase(), name: f.name.trim(), ...(f.sellable ? {} : { sellable: false }) };
    if (await act.run(() => api.createWarehouse(body), `wh-${JSON.stringify(body)}`)) {
      setF({ code: "", name: "", sellable: true }); list.reload();
    }
  };
  const toggle = async (w: Warehouse) => {
    if (await act.run(() => api.updateWarehouse(w.id, { sellable: !w.sellable }), `wh-sellable-${w.id}-${!w.sellable}`)) list.reload();
  };
  return (
    <Page title="Warehouses">
      {can("master.write") && (
        <form className="inline" aria-label="Add a warehouse" onSubmit={submit}>
          <label>Code (short, e.g. MAIN)<input value={f.code} maxLength={20} onChange={(e) => setF({ ...f, code: e.target.value })} /></label>
          <label>Name<input value={f.name} maxLength={100} onChange={(e) => setF({ ...f, name: e.target.value })} /></label>
          <label className="check"><input type="checkbox" checked={f.sellable} onChange={(e) => setF({ ...f, sellable: e.target.checked })} />
            Stock here is for sale</label>
          <ErrorBox error={act.error} />
          <button className="primary" disabled={!f.code.trim() || !f.name.trim() || act.busy}>Add warehouse</button>
        </form>
      )}
      <ErrorBox error={list.error} />
      {list.loading && !list.data && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="empty">No warehouses yet.{can("master.write") && " Add the first one above."}</p>}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Warehouses">
          <thead><tr><th>Code</th><th>Name</th><th>Stock</th>{can("master.write") && <th></th>}</tr></thead>
          <tbody>{list.data.map((w) => <tr key={w.id}><td>{w.code}</td><td>{w.name}</td>
            <td>{w.sellable ? <StatusBadge label="For sale" tone="done" /> : <StatusBadge label="Not for sale" tone="refused" />}</td>
            {can("master.write") && <td><button className="small" disabled={act.busy} aria-label={`${w.sellable ? "Stop selling from" : "Sell from"} ${w.code}`}
              onClick={() => toggle(w)}>{w.sellable ? "Stop selling from here" : "Sell from here"}</button></td>}</tr>)}</tbody>
        </table></div>
      )}
    </Page>
  );
}
