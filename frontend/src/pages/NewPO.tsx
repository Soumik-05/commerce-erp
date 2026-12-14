import { useRef, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, newIdempotencyKey } from "../api";
import { useAuth } from "../auth";
import { toId } from "../ids";
import { isPositive, isMoney, orderTotal } from "../decimal";
import { inr } from "../format";
import { ErrorBox, Page, msg, useLoad } from "../ui";

interface Row { item_id: string; qty: string; price: string }
const blank = (): Row => ({ item_id: "", qty: "", price: "" });

export default function NewPO() {
  const nav = useNavigate(), { can } = useAuth();
  const vendors = useLoad(api.vendors, []), items = useLoad(api.items, []);
  const [vendor, setVendor] = useState(""), [rows, setRows] = useState<Row[]>([blank()]);
  const [error, setError] = useState<string | null>(null), [busy, setBusy] = useState(false);
  const key = useRef(newIdempotencyKey());
  const set = (i: number, patch: Partial<Row>) => { key.current = newIdempotencyKey(); setRows(rows.map((r, j) => (j === i ? { ...r, ...patch } : r))); };
  const valid = vendor !== "" && rows.every((r) => r.item_id && isPositive(r.qty, 4) && isMoney(r.price));
  const total = orderTotal(rows.map((r) => ({ qty: r.qty || "0", price: r.price || "0" })));
  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (!valid) return; setBusy(true); setError(null);
    try {
      const po = await api.createPO(toId(vendor), rows.map((r) => ({ item_id: toId(r.item_id), qty: r.qty.trim(), unit_price: r.price.trim() })), key.current);
      nav(`/purchase/${po.id}`);
    } catch (err) { setError(msg(err)); } finally { setBusy(false); }
  };
  return (
    <Page title="New purchase order">
      <form onSubmit={submit}>
        <label>Vendor
          <select value={vendor} onChange={(e) => setVendor(e.target.value)} required>
            <option value="">Choose a vendor…</option>
            {vendors.data?.map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}
          </select>
        </label>
        {vendors.data?.length === 0 && <p className="empty">No suppliers yet. {can("master.write")
          ? <><Link to="/partners?kind=vendor">Add one</Link> first.</> : "An administrator needs to add one first."}</p>}
        {rows.map((r, i) => (
          <fieldset key={i} className="row">
            <legend>Item {i + 1}</legend>
            <label>Item
              <select value={r.item_id} onChange={(e) => set(i, { item_id: e.target.value })}>
                <option value="">Choose an item…</option>
                {items.data?.filter((x) => x.kind === "raw").map((x) => <option key={x.id} value={x.id}>{x.sku} — {x.name}</option>)}
              </select>
            </label>
            <label>Quantity<input inputMode="decimal" value={r.qty} onChange={(e) => set(i, { qty: e.target.value })} aria-invalid={r.qty !== "" && !isPositive(r.qty, 4)} /></label>
            <label>Price per unit (₹)<input inputMode="decimal" value={r.price} onChange={(e) => set(i, { price: e.target.value })} aria-invalid={r.price !== "" && !isMoney(r.price)} /></label>
            {rows.length > 1 && <button type="button" onClick={() => setRows(rows.filter((_, j) => j !== i))}>Remove</button>}
          </fieldset>
        ))}
        <button type="button" onClick={() => setRows([...rows, blank()])}>+ Add another item</button>
        <p className="total">Total: <b>{total ? inr(total) : "—"}</b></p>
        <ErrorBox error={error} />
        <button className="primary" disabled={!valid || busy}>{busy ? "Saving…" : "Create purchase order"}</button>
        <p className="muted">The order is sent for approval after you create it.</p>
      </form>
    </Page>
  );
}
