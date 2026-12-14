import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { isMoney, isPositive, orderTotal } from "../decimal";
import { inr } from "../format";
import { toId } from "../ids";
import { ErrorBox, Page, useAction, useLoad } from "../ui";

interface Row { item_id: string; qty: string; price: string }
const blank = (): Row => ({ item_id: "", qty: "", price: "" });

/** A new sales order: each line starts at the item's sale price; the server adds GST when it is saved. */
export default function NewSO() {
  const nav = useNavigate(), { can } = useAuth();
  const customers = useLoad(api.customers, []), items = useLoad(api.items, []), wh = useLoad(api.warehouses, []);
  const [customer, setCustomer] = useState(""), [warehouse, setWarehouse] = useState(""), [rows, setRows] = useState<Row[]>([blank()]);
  const act = useAction();
  useEffect(() => { if (wh.data?.length === 1) setWarehouse(String(wh.data[0].id)); }, [wh.data]);
  const set = (i: number, patch: Partial<Row>) => setRows(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const pick = (i: number, id: string) => set(i, { item_id: id, price: items.data?.find((x) => String(x.id) === id)?.sale_price ?? "" });
  const valid = customer !== "" && warehouse !== "" && rows.every((r) => r.item_id && isPositive(r.qty, 4) && isMoney(r.price));
  const net = orderTotal(rows.map((r) => ({ qty: r.qty || "0", price: r.price || "0" })));
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!valid) return;
    const lines = rows.map((r) => ({ item_id: toId(r.item_id), qty: r.qty.trim(), unit_price: r.price.trim() }));
    // The same order sent again (a retry) has the same key; a changed one gets a new key.
    const so = await act.run((k) => api.createSO(toId(customer), toId(warehouse), lines, k), `so-new-${customer}-${warehouse}-${JSON.stringify(lines)}`);
    if (so) nav(`/sales/${so.id}`);
  };
  return (
    <Page title="New sales order">
      <form onSubmit={submit}>
        <label>Customer
          <select value={customer} onChange={(e) => setCustomer(e.target.value)} required>
            <option value="">Choose a customer…</option>
            {customers.data?.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
        {customers.data?.length === 0 && <p className="empty">No customers yet. {can("master.write")
          ? <><Link to="/partners?kind=customer">Add one</Link> first.</> : "An administrator needs to add one first."}</p>}
        <label>Ship from
          <select value={warehouse} onChange={(e) => setWarehouse(e.target.value)} required>
            <option value="">Choose a warehouse…</option>
            {wh.data?.map((w) => <option key={w.id} value={w.id}>{w.code} — {w.name}</option>)}
          </select>
        </label>
        {rows.map((r, i) => (
          <fieldset key={i} className="row">
            <legend>Item {i + 1}</legend>
            <label>Item
              <select value={r.item_id} onChange={(e) => pick(i, e.target.value)}>
                <option value="">Choose an item…</option>
                {items.data?.map((x) => <option key={x.id} value={x.id}>{x.sku} — {x.name}</option>)}
              </select>
            </label>
            <label>Quantity<input inputMode="decimal" value={r.qty} onChange={(e) => set(i, { qty: e.target.value })} aria-invalid={r.qty !== "" && !isPositive(r.qty, 4)} /></label>
            <label>Price per unit (₹)<input inputMode="decimal" value={r.price} onChange={(e) => set(i, { price: e.target.value })} aria-invalid={r.price !== "" && !isMoney(r.price)} /></label>
            {rows.length > 1 && <button type="button" onClick={() => setRows(rows.filter((_, j) => j !== i))}>Remove</button>}
          </fieldset>
        ))}
        <button type="button" onClick={() => setRows([...rows, blank()])}>+ Add another item</button>
        <p className="total">Before GST: <b>{net ? inr(net) : "—"}</b></p>
        <ErrorBox error={act.error} />
        <button className="primary" disabled={!valid || act.busy}>{act.busy ? "Saving…" : "Create sales order"}</button>
        <p className="muted">GST is added when the order is saved. Confirm it next, then ship it.</p>
      </form>
    </Page>
  );
}
