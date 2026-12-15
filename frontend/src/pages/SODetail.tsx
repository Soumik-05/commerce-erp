import { useState } from "react";
import { useParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { isPositive } from "../decimal";
import { stockShortage } from "../errors";
import { day } from "../dates";
import { inr, qty } from "../format";
import { toId } from "../ids";
import { ErrorBox, Page, SOBadge, useAction, useLoad } from "../ui";

/** One sales order and its next step: confirm, ship, invoice (sales), then the customer's payment (accounts). */
export default function SODetail() {
  const id = toId(useParams().id);
  const { can } = useAuth();
  const so = useLoad(() => api.getSO(id), [id]);
  const payments = useLoad(() => api.soPayments(id), [id]);
  const items = useLoad(api.items, []), customers = useLoad(api.customers, []), wh = useLoad(api.warehouses, []);
  const act = useAction();
  const [amount, setAmount] = useState<string | null>(null);     // null: what is due
  const s = so.data;
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  if (!s) return <Page title="Sales order"><ErrorBox error={so.error} />{so.loading && <p>Loading…</p>}</Page>;
  const refresh = () => { setAmount(null); so.reload(); payments.reload(); };
  const step = async (name: string, call: (id: number, key: string) => Promise<unknown>) => {
    if (await act.run((k) => call(s.id, k), `so-${name}-${s.id}`, (e) => stockShortage(e, itemName))) refresh();
  };
  const pay = (amount ?? s.due).trim();
  const warehouse = wh.data?.find((w) => w.id === s.warehouse_id);
  const sells = can("sales.write");
  return (
    <Page title={s.number}>
      <p><SOBadge status={s.status} /> {customers.data?.find((c) => c.id === s.customer_id)?.name}
        {warehouse && <span className="muted"> · ships from {warehouse.code}</span>}</p>
      <div className="table-wrap"><table>
        <thead><tr><th>Item</th><th className="num">Quantity</th><th className="num">Price</th></tr></thead>
        <tbody>{s.lines.map((l, i) => <tr key={i}><td>{itemName(l.item_id)}</td><td className="num">{qty(l.qty)}</td><td className="num">{inr(l.unit_price)}</td></tr>)}</tbody>
      </table></div>
      <p className="total">Before GST {inr(s.net_total)} · GST {inr(s.tax_total)} · Total <b>{inr(s.total)}</b> · Paid <b>{inr(s.paid)}</b></p>
      <ErrorBox error={act.error} />

      {s.status === "draft" && sells && <button className="primary" disabled={act.busy} onClick={() => step("confirm", api.confirmSO)}>Confirm order</button>}
      {s.status === "confirmed" && sells && <button className="primary" disabled={act.busy} onClick={() => step("ship", api.shipSO)}>Ship order</button>}
      {s.status === "shipped" && sells && <button className="primary" disabled={act.busy} onClick={() => step("invoice", api.invoiceSO)}>Create invoice</button>}
      {!["paid", "invoiced", "cancelled"].includes(s.status) && !sells && <p className="muted">The sales team takes this order to its next step.</p>}

      {s.status === "invoiced" && (can("finance.write") ? (
        <form className="inline" onSubmit={async (e) => {
          e.preventDefault();
          if (await act.run((k) => api.paySO(s.id, pay, k), `so-pay-${s.id}-${pay}`)) refresh();
        }}>
          <label>Payment received (₹)<input inputMode="decimal" value={amount ?? s.due} onChange={(e) => setAmount(e.target.value)} /></label>
          <button className="primary" disabled={act.busy || !isPositive(pay, 2)}>Record payment</button>
          <p className="muted">{inr(s.due)} is still to be paid.</p>
        </form>
      ) : <p className="muted">{inr(s.due)} is still to be paid. Accounts records the customer's payment.</p>)}

      {!!payments.data?.length && (
        <div className="table-wrap"><table aria-label="Payments">
          <thead><tr><th>Date</th><th className="num">Amount</th><th></th></tr></thead>
          <tbody>{payments.data.map((p) => <tr key={p.id}><td>{day(p.posting_date)}</td><td className="num">{inr(p.amount)}</td><td>{p.reversed ? "Reversed" : ""}</td></tr>)}</tbody>
        </table></div>
      )}
    </Page>
  );
}
