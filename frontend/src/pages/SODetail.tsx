import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { isPositive } from "../decimal";
import { stockShortage } from "../errors";
import { day } from "../dates";
import { inr, qty } from "../format";
import { rate } from "../gst";
import type { GstState, SO } from "../types";
import { toId } from "../ids";
import { ErrorBox, Page, SOBadge, StatusBadge, useAction, useLoad } from "../ui";

/** One sales order and its next step: confirm, ship (on the Ship screen, in one or more shipments), invoice (sales),
 *  then the customer's payment (accounts). What has shipped and what is left come from the API. */
export default function SODetail() {
  const id = toId(useParams().id);
  const { can } = useAuth();
  const so = useLoad(() => api.getSO(id), [id]);
  const payments = useLoad(() => api.soPayments(id), [id]);
  const shipments = useLoad(() => api.soShipments(id), [id]);
  const states = useLoad(api.gstStates, []);           // names for the place of supply; the code alone without them
  const items = useLoad(api.items, []), customers = useLoad(api.customers, []), wh = useLoad(api.warehouses, []);
  const act = useAction();
  const [amount, setAmount] = useState<string | null>(null);     // null: what is due
  const s = so.data;
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  if (!s) return <Page title="Sales order"><ErrorBox error={so.error} />{so.loading && <p>Loading…</p>}</Page>;
  const refresh = () => { setAmount(null); so.reload(); payments.reload(); shipments.reload(); };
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
      <div className="table-wrap"><table aria-label="Lines">
        <thead><tr><th>Item</th><th className="num">Ordered</th><th className="num">Shipped</th><th className="num">To ship</th><th className="num">Price</th></tr></thead>
        <tbody>{s.lines.map((l) => <tr key={l.id}><td>{itemName(l.item_id)}</td><td className="num">{qty(l.qty)}</td>
          <td className="num">{qty(l.shipped_qty)}</td><td className="num">{qty(l.to_ship)}</td><td className="num">{inr(l.unit_price)}</td></tr>)}</tbody>
      </table></div>
      {s.tax_mode === "line" && <GstLines so={s} itemName={itemName} states={states.data} />}
      <p className="total">Before GST {inr(s.net_total)} · {s.tax_mode === "line" ? <TaxParts so={s} /> : <>GST {inr(s.tax_total)}</>}
        {" "}· Total <b>{inr(s.total)}</b> · Paid <b>{inr(s.paid)}</b></p>
      {s.tax_mode === "flat" && <p className="muted">GST at the company's former flat rate (an order from before GST per item).</p>}
      <ErrorBox error={act.error} />

      {s.status === "draft" && sells && <button className="primary" disabled={act.busy} onClick={() => step("confirm", api.confirmSO)}>Confirm order</button>}
      {(s.status === "confirmed" || s.status === "partially_shipped") && sells && <Link className="primary button" to={`/sales/${s.id}/ship`}>Ship…</Link>}
      {s.status === "partially_shipped" && <p className="muted">Invoice once everything has shipped.</p>}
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

      <ErrorBox error={shipments.error} />
      {!!shipments.data?.length && (
        <div className="table-wrap"><table aria-label="Shipments">
          <thead><tr><th>Shipment</th><th>Date</th><th>Warehouse</th><th>Items</th><th>Status</th></tr></thead>
          <tbody>{shipments.data.map((sh) => <tr key={sh.id}><td className="nowrap">{sh.number}</td><td className="nowrap">{day(sh.posting_date)}</td>
            <td>{wh.data?.find((w) => w.id === sh.warehouse_id)?.code ?? `#${sh.warehouse_id}`}</td>
            <td>{sh.lines.map((l) => `${itemName(l.item_id)} ${qty(l.qty)}`).join(", ")}</td>
            <td>{sh.status === "posted" ? <StatusBadge label="Posted" tone="done" /> : <StatusBadge label="Reversed" tone="refused" />}</td></tr>)}</tbody>
        </table></div>
      )}

      {!!payments.data?.length && (
        <div className="table-wrap"><table aria-label="Payments">
          <thead><tr><th>Date</th><th className="num">Amount</th><th></th></tr></thead>
          <tbody>{payments.data.map((p) => <tr key={p.id}><td>{day(p.posting_date)}</td><td className="num">{inr(p.amount)}</td><td>{p.reversed ? "Reversed" : ""}</td></tr>)}</tbody>
        </table></div>
      )}
    </Page>
  );
}

/** CGST and SGST, or IGST, of an order with GST per line. */
function TaxParts({ so }: { so: SO }) {
  return so.supply === "intra" ? <>CGST {inr(so.cgst_total ?? "0")} · SGST {inr(so.sgst_total ?? "0")}</> : <>IGST {inr(so.igst_total ?? "0")}</>;
}

/** Each line's GST as frozen when the order was made (roadmap 1.4): HSN, rate, taxable value and tax. */
function GstLines({ so, itemName, states }: { so: SO; itemName: (id: number) => string; states: GstState[] | null }) {
  const intra = so.supply === "intra";
  const where = states?.find((x) => x.code === so.place_of_supply)?.name;
  return (
    <>
      <p className="muted">Place of supply {where ? `${where} (${so.place_of_supply})` : so.place_of_supply}
        {" "}· {intra ? "within the state: CGST and SGST" : "between states: IGST"}
        {" "}· {so.b2b ? `business customer, GSTIN ${so.customer_gstin}` : "consumer (no GSTIN)"}</p>
      <div className="table-wrap"><table aria-label="GST">
        <thead><tr><th>Item</th><th>HSN</th><th className="num">GST rate</th><th className="num">Taxable value</th>
          {intra ? <><th className="num">CGST</th><th className="num">SGST</th></> : <th className="num">IGST</th>}<th className="num">Total</th></tr></thead>
        <tbody>{so.lines.map((l) => (
          <tr key={l.id}><td>{itemName(l.item_id)}</td><td>{l.hsn_code ?? ""}</td><td className="num">{rate(l.gst_rate ?? "0")}</td>
            <td className="num">{inr(l.taxable_value ?? "0")}</td>
            {intra ? <><td className="num">{inr(l.cgst ?? "0")}</td><td className="num">{inr(l.sgst ?? "0")}</td></> : <td className="num">{inr(l.igst ?? "0")}</td>}
            <td className="num">{inr(l.line_total ?? "0")}</td></tr>
        ))}</tbody>
        <tfoot><tr><th colSpan={3}>Total</th><th className="num">{inr(so.net_total)}</th>
          {intra ? <><th className="num">{inr(so.cgst_total ?? "0")}</th><th className="num">{inr(so.sgst_total ?? "0")}</th></>
            : <th className="num">{inr(so.igst_total ?? "0")}</th>}<th className="num">{inr(so.total)}</th></tr></tfoot>
      </table></div>
    </>
  );
}
