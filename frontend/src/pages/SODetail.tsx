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
import { OrderReturns } from "./Returns";
import { useReversal, WHAT } from "../ReverseDialog";

/** One sales order and its next step: confirm, ship (on the Ship screen, in one or more shipments), invoice each
 *  shipment (sales), then the customer's payment (accounts), which an order takes once it has invoices (payable, from
 *  the API). Sales cancels a draft or confirmed order whole, or the unshipped rest of a partly shipped one (roadmap
 *  1.5). An invoiced shipment's goods come back with a return, and each return's credit note gives its value back
 *  (roadmap 1.7). What has shipped, what is left, what is invoiced and credited come from the API. */
export default function SODetail() {
  const id = toId(useParams().id);
  const { can } = useAuth();
  const so = useLoad(() => api.getSO(id), [id]);
  const payments = useLoad(() => api.soPayments(id), [id]);
  const shipments = useLoad(() => api.soShipments(id), [id]);
  const invoices = useLoad(() => api.soInvoices(id), [id]);
  const returns = useLoad(() => api.soReturns(id), [id]);
  const states = useLoad(api.gstStates, []);           // names for the place of supply; the code alone without them
  const items = useLoad(api.items, []), customers = useLoad(api.customers, []), wh = useLoad(api.warehouses, []);
  const act = useAction();
  const [amount, setAmount] = useState<string | null>(null);     // null: what the order takes now
  const [done, setDone] = useState<string | null>(null);          // what the last cancel did, in words
  const s = so.data;
  const reload = () => { setAmount(null); so.reload(); payments.reload(); shipments.reload(); invoices.reload(); returns.reload(); };
  const cancelling = useReversal(reload), rev = useReversal(reload);     // the cancel dialog up here, reversals by their table
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  if (!s) return <Page title="Sales order"><ErrorBox error={so.error} />{so.loading && <p>Loading…</p>}</Page>;
  const refresh = () => {
    setAmount(null); so.reload(); payments.reload(); shipments.reload(); invoices.reload(); returns.reload();
  };
  const step = async (name: string, call: (id: number, key: string) => Promise<unknown>) => {
    setDone(null);
    if (await act.run((k) => call(s.id, k), `so-${name}-${s.id}`, (e) => stockShortage(e, itemName))) refresh();
  };
  const payable = s.payable ?? "0.00";                             // what a payment can take now (the API)
  const pay = (amount ?? payable).trim();
  const warehouse = wh.data?.find((w) => w.id === s.warehouse_id);
  const sells = can("sales.write");
  const cancelledSome = s.lines.some((l) => isPositive(l.cancelled_qty ?? "0", 4));
  const invoicedSome = s.lines.some((l) => isPositive(l.invoiced_qty ?? "0", 4));
  const rest = s.status === "partially_shipped";
  const cancellable = s.can_cancel === true;                     // the server's answer (roadmap 1.11)
  const left = s.lines.filter((l) => isPositive(l.to_ship, 4)).map((l) => `${itemName(l.item_id)} ${qty(l.to_ship)}`).join(", ");
  return (
    <Page title={s.number}>
      <p><SOBadge status={s.status} /> {customers.data?.find((c) => c.id === s.customer_id)?.name}
        {warehouse && <span className="muted"> · ships from {warehouse.code}</span>}</p>
      <div className="table-wrap"><table aria-label="Lines">
        <thead><tr><th>Item</th><th className="num">Ordered</th>{cancelledSome && <th className="num">Cancelled</th>}
          <th className="num">Shipped</th><th className="num">To ship</th>{invoicedSome && <th className="num">Invoiced</th>}
          <th className="num">Price</th></tr></thead>
        <tbody>{s.lines.map((l) => <tr key={l.id}><td>{itemName(l.item_id)}</td><td className="num">{qty(l.qty)}</td>
          {cancelledSome && <td className="num">{qty(l.cancelled_qty ?? "0")}</td>}
          <td className="num">{qty(l.shipped_qty)}</td><td className="num">{qty(l.to_ship)}</td>
          {invoicedSome && <td className="num">{qty(l.invoiced_qty ?? "0")}</td>}
          <td className="num">{inr(l.unit_price)}</td></tr>)}</tbody>
      </table></div>
      {s.tax_mode === "line" && <GstLines so={s} itemName={itemName} states={states.data} />}
      <p className="total">Before GST {inr(s.net_total)} · {s.tax_mode === "line" ? <TaxParts so={s} /> : <>GST {inr(s.tax_total)}</>}
        {" "}· Total <b>{inr(s.ordered_total ?? s.total)}</b>
        {invoicedSome && <> · Invoiced <b>{inr(s.invoiced_total ?? s.total)}</b></>}
        {isPositive(s.credited ?? "0", 2) && <> · Credited <b>{inr(s.credited ?? "0")}</b></>} · Paid <b>{inr(s.paid)}</b></p>
      {s.tax_mode === "flat" && <p className="muted">GST at the company's former flat rate (an order from before GST per item).</p>}
      {cancelledSome && <p className="muted">The unshipped rest was cancelled: the order is priced for what it shipped.</p>}
      <ErrorBox error={act.error} />
      {done && <p className="success" role="status">{done}</p>}

      {s.status === "draft" && sells && <button className="primary" disabled={act.busy} onClick={() => step("confirm", api.confirmSO)}>Confirm order</button>}
      {(s.status === "confirmed" || rest) && sells && <Link className="primary button" to={`/sales/${s.id}/ship`}>Ship…</Link>}
      {rest && <p className="muted">Invoice each shipment below as it leaves; the order is invoiced once nothing is left to ship.</p>}
      {s.status === "shipped" && sells && <button className="primary" disabled={act.busy} onClick={() => step("invoice", api.invoiceSO)}>Create invoice</button>}
      {!["paid", "invoiced", "cancelled"].includes(s.status) && !sells && <p className="muted">The sales team takes this order to its next step.</p>}

      {cancellable && !cancelling.showing && (
        <button disabled={act.busy} onClick={() => {
          setDone(null);
          cancelling.open({ title: rest ? "Cancel the rest" : "Cancel this order", withDate: false, keyName: `so-cancel-${s.id}`,
                     what: rest ? `Only what is left to ship is cancelled: ${left}. What has shipped stays on the order and is invoiced.`
                       : "The whole order is cancelled and its reserved stock is released.",
                     confirm: rest ? "Cancel what is left to ship" : "Cancel the whole order",
                     send: (b, k) => api.cancelSO(s.id, b.reason, k),
                     after: () => setDone(rest ? `The unshipped rest of ${s.number} is cancelled (${left}); what has shipped stays on the order.`
                       : `${s.number} is cancelled.`) });
        }}>{rest ? "Cancel the rest…" : "Cancel this order…"}</button>
      )}
      {cancelling.dialog}

      {isPositive(payable, 2) && (can("finance.write") ? (
        <form className="inline" onSubmit={async (e) => {
          e.preventDefault();
          setDone(null);
          if (await act.run((k) => api.paySO(s.id, pay, k), `so-pay-${s.id}-${pay}`)) refresh();
        }}>
          <label>Payment received (₹)<input inputMode="decimal" value={amount ?? payable} onChange={(e) => setAmount(e.target.value)} /></label>
          <button className="primary" disabled={act.busy || !isPositive(pay, 2)}>Record payment</button>
          <p className="muted">{inr(payable)} is still to be paid{s.status !== "invoiced" ? " on the invoices so far" : ""}.</p>
        </form>
      ) : <p className="muted">{inr(payable)} is still to be paid. Accounts records the customer's payment.</p>)}

      <ErrorBox error={invoices.error} />
      {!!invoices.data?.length && (<>
        <h2>Invoices</h2>
        <div className="table-wrap"><table aria-label="Invoices">
          <thead><tr><th>Invoice</th><th>Date</th><th>Due</th><th className="num">Total</th></tr></thead>
          <tbody>{invoices.data.map((i) => <tr key={i.id}><td className="nowrap"><Link to={`/invoices/${i.id}`}>{i.number}</Link></td>
            <td className="nowrap">{day(i.invoice_date)}</td><td className="nowrap">{day(i.due_date)}</td>
            <td className="num">{inr(i.total)}</td></tr>)}</tbody>
        </table></div>
      </>)}

      <ErrorBox error={shipments.error} />
      {!!shipments.data?.length && (
        <div className="table-wrap"><table aria-label="Shipments">
          <thead><tr><th>Shipment</th><th>Date</th><th>Warehouse</th><th>Items</th><th>Status</th><th>Invoice</th></tr></thead>
          <tbody>{shipments.data.map((sh) => <tr key={sh.id}><td className="nowrap">{sh.number}</td><td className="nowrap">{day(sh.posting_date)}</td>
            <td>{wh.data?.find((w) => w.id === sh.warehouse_id)?.code ?? `#${sh.warehouse_id}`}</td>
            <td>{sh.lines.map((l) => `${itemName(l.item_id)} ${qty(l.qty)}`).join(", ")}</td>
            <td>{sh.status === "posted" ? <StatusBadge label="Posted" tone="done" /> : <StatusBadge label="Reversed" tone="refused" />}</td>
            <td className="nowrap">{sh.invoice_id ? <><Link to={`/invoices/${sh.invoice_id}`}>{sh.invoice_number}</Link>
                {sh.status === "posted" && sells && <> <Link className="button small" aria-label={`Return goods of ${sh.number}`}
                  to={`/sales/${s.id}/shipments/${sh.id}/return`}>Return…</Link></>}</>
              : sh.status === "posted" && sells
                ? <button className="small" disabled={act.busy} aria-label={`Invoice ${sh.number}`}
                    onClick={() => step(`invoice-${sh.id}`, (o, k) => api.invoiceShipment(o, sh.id, k))}>Invoice</button>
                : ""}
              {sh.can_reverse && <> <button className="small" disabled={rev.showing} aria-label={`Reverse ${sh.number}`}
                onClick={() => rev.open({ title: `Reverse ${sh.number}`, what: WHAT.shipment, keyName: `shipment-reverse-${sh.id}`,
                                          confirm: "Reverse the shipment", send: (b, k) => api.reverseShipment(s.id, sh.id, b, k) })}>
                Reverse…</button></>}</td></tr>)}</tbody>
        </table></div>
      )}
      {rev.dialog}

      <ErrorBox error={returns.error} />
      {returns.data && <OrderReturns soId={s.id} returns={returns.data} warehouses={wh.data ?? []} itemName={itemName}
                                     onChange={refresh} />}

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

/** Each line's GST as frozen when the order was made (roadmap 1.4; for its final quantity once a rest is cancelled,
 *  1.5): HSN, rate, taxable value and tax. */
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
            : <th className="num">{inr(so.igst_total ?? "0")}</th>}<th className="num">{inr(so.ordered_total ?? so.total)}</th></tr></tfoot>
      </table></div>
    </>
  );
}
