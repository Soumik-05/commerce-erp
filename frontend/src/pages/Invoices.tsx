import { Link, useParams } from "react-router-dom";
import { api } from "../api";
import { day } from "../dates";
import { inr, qty } from "../format";
import { rate } from "../gst";
import { toId } from "../ids";
import type { GstState, InvoiceParty } from "../types";
import { ErrorBox, Page, useLoad } from "../ui";
import { PaymentBadge } from "./Receipts";

/** The company's tax invoices, newest first (roadmap 1.5): number, date, order, customer, due date, total, and what is
 *  paid on each (1.6). */
export function InvoiceList() {
  const list = useLoad(() => api.listInvoices(), []);
  return (
    <Page title="Invoices">
      <ErrorBox error={list.error} />
      {list.loading && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="empty">No invoices yet. A shipment is invoiced from its sales order.</p>}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Invoices">
          <thead><tr><th>Invoice</th><th>Date</th><th>Order</th><th>Customer</th><th>Due</th><th className="num">Total</th>
            <th className="num">Open</th><th>Payment</th></tr></thead>
          <tbody>{list.data.map((i) => (
            <tr key={i.id}><td className="nowrap"><Link to={`/invoices/${i.id}`}>{i.number}</Link></td>
              <td className="nowrap">{day(i.invoice_date)}</td>
              <td className="nowrap"><Link to={`/sales/${i.so_id}`}>{i.so_number ?? `#${i.so_id}`}</Link></td>
              <td>{i.buyer.name}</td><td className="nowrap">{day(i.due_date)}</td><td className="num">{inr(i.total)}</td>
              <td className="num">{inr(i.balance)}</td><td><PaymentBadge status={i.payment_status} /></td></tr>
          ))}</tbody>
        </table></div>
      )}
    </Page>
  );
}

const stateName = (states: GstState[] | null, code: string | null | undefined) => {
  if (!code) return null;
  const name = states?.find((s) => s.code === code)?.name;
  return name ? `${name} (${code})` : code;
};

/** A seller or buyer block of the printed invoice, as frozen on it; warns when the address is missing (rule 46). */
function Party({ title, party, states, consumer }: { title: string; party: InvoiceParty; states: GstState[] | null; consumer?: boolean }) {
  return (
    <div className="party">
      <h2>{title}</h2>
      <p><b>{party.name}</b></p>
      {party.address ? <p className="address">{party.address}</p> : <p className="warning">Address missing</p>}
      <p>GSTIN: {party.gstin ?? (consumer ? "Unregistered (consumer)" : "—")}</p>
      {party.state && <p>State: {stateName(states, party.state)}</p>}
    </div>
  );
}

/** A printable tax invoice (roadmap 1.5, rule 46): seller and buyer as they were, number and dates, place of supply,
 *  reverse charge, the lines with HSN, rate and the GST split, totals per type, and the signatory line. The Print
 *  button prints only the invoice (styles.css @media print). */
export function InvoicePrint() {
  const id = toId(useParams().id);
  const inv = useLoad(() => api.getInvoice(id), [id]);
  const states = useLoad(api.gstStates, []);
  const i = inv.data;
  if (!i) return <Page title="Invoice"><ErrorBox error={inv.error} />{inv.loading && <p>Loading…</p>}</Page>;
  const flat = i.tax_mode === "flat", intra = i.supply === "intra";
  const taxHeads = flat ? ["GST"] : intra ? ["CGST", "SGST"] : ["IGST"];
  return (
    <Page title={i.number}>
      <div className="actions no-print">
        <button className="primary" onClick={() => window.print()}>Print</button>
        <Link className="button" to={`/sales/${i.so_id}`}>Open {i.so_number ?? "the order"}</Link>
        <PaymentBadge status={i.payment_status} />
        {i.payment_status !== "unpaid" && <span className="muted">{inr(i.paid)} paid, {inr(i.balance)} open</span>}
      </div>
      {!!i.credit_notes?.length && (
        <p className="no-print">Credited {inr(i.credited ?? "0")} by {i.credit_notes.map((n, k) => (
          <span key={n.id}>{k ? ", " : ""}<Link to={`/credit-notes/${n.id}`}>{n.number}</Link> of {day(n.note_date)} ({inr(n.total)})</span>
        ))}; {inr(i.balance)} open.</p>
      )}
      <article className="invoice" aria-label="Tax invoice">
        <header className="invoice-head">
          <h2 className="invoice-title">Tax invoice</h2>
          <dl className="invoice-facts">
            <dt>Invoice number</dt><dd>{i.number}</dd>
            <dt>Invoice date</dt><dd>{day(i.invoice_date)}</dd>
            <dt>Due date</dt><dd>{day(i.due_date)}</dd>
            {i.so_number && <><dt>Order</dt><dd>{i.so_number}</dd></>}
            <dt>Place of supply</dt><dd>{stateName(states.data, i.place_of_supply) ?? "—"}</dd>
            <dt>Reverse charge</dt><dd>No</dd>
          </dl>
        </header>
        <div className="parties">
          <Party title="Seller" party={i.seller} states={states.data} />
          <Party title="Bill to" party={i.buyer} states={states.data} consumer />
        </div>
        <div className="table-wrap"><table aria-label="Invoice lines">
          <thead><tr><th>#</th><th>Description</th><th>HSN</th><th className="num">Qty</th><th>Unit</th><th className="num">Rate</th>
            <th className="num">Taxable value</th>{!flat && <th className="num">GST rate</th>}
            {taxHeads.map((h) => <th key={h} className="num">{h}</th>)}<th className="num">Total</th></tr></thead>
          <tbody>{i.lines.map((l, n) => (
            <tr key={l.id}><td>{n + 1}</td><td>{l.description}</td><td>{l.hsn_code ?? ""}</td><td className="num">{qty(l.qty)}</td>
              <td>{l.uom}</td><td className="num">{inr(l.unit_price)}</td><td className="num">{inr(l.taxable_value)}</td>
              {!flat && <td className="num">{rate(l.gst_rate ?? "0")}</td>}
              {flat ? <td className="num">{inr(l.tax)}</td> : intra
                ? <><td className="num">{inr(l.cgst ?? "0")}</td><td className="num">{inr(l.sgst ?? "0")}</td></>
                : <td className="num">{inr(l.igst ?? "0")}</td>}
              <td className="num">{inr(l.total)}</td></tr>
          ))}</tbody>
          <tfoot><tr><th colSpan={6}>Total</th><th className="num">{inr(i.net_total)}</th>{!flat && <th></th>}
            {flat ? <th className="num">{inr(i.tax_total)}</th> : intra
              ? <><th className="num">{inr(i.cgst_total)}</th><th className="num">{inr(i.sgst_total)}</th></>
              : <th className="num">{inr(i.igst_total)}</th>}
            <th className="num">{inr(i.total)}</th></tr></tfoot>
        </table></div>
        <dl className="invoice-totals" aria-label="Totals">
          <dt>Taxable value</dt><dd className="num">{inr(i.net_total)}</dd>
          {flat ? <><dt>GST</dt><dd className="num">{inr(i.tax_total)}</dd></> : intra
            ? <><dt>CGST</dt><dd className="num">{inr(i.cgst_total)}</dd><dt>SGST</dt><dd className="num">{inr(i.sgst_total)}</dd></>
            : <><dt>IGST</dt><dd className="num">{inr(i.igst_total)}</dd></>}
          <dt>Invoice total</dt><dd className="num"><b>{inr(i.total)}</b></dd>
        </dl>
        <footer className="signatory">
          <p>For {i.seller.name}</p>
          <p className="sign-line">Authorised signatory</p>
        </footer>
      </article>
    </Page>
  );
}
