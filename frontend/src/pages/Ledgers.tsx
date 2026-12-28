import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { DateInput } from "../DateInput";
import { day } from "../dates";
import { isZero, sameMoney } from "../decimal";
import { inr, qty } from "../format";
import type { SupplierPaymentStatus } from "../types";
import { ErrorBox, Money, Page, StatusBadge, type Tone, useLoad } from "../ui";

export const SUPPLIER_PAYMENT_STATUS_LABEL: Record<SupplierPaymentStatus, string> = {
  unpaid: "Unpaid", partly_paid: "Partly paid", paid: "Paid", debited: "Debited",
};
const TONE: Record<SupplierPaymentStatus, Tone> = { unpaid: "due", partly_paid: "progress", paid: "done", debited: "done" };
/** A supplier bill's own payment state (roadmap 1.10). */
export const SupplierPaymentBadge = ({ status }: { status: SupplierPaymentStatus }) =>
  <StatusBadge label={SUPPLIER_PAYMENT_STATUS_LABEL[status] ?? status} tone={TONE[status] ?? "waiting"} />;


/** Every journal kind the API writes (finance JOURNAL_REF_TYPES; tests/core/test_journal_kind_labels.py checks). */
const KINDS: Record<string, string> = {
  PO_RECEIPT: "Goods received", SUPPLIER_BILL: "Supplier bill", VENDOR_PAYMENT: "Supplier payment",
  SUPPLIER_PAYMENT: "Supplier payment (per order, before payment documents)", VENDOR_RETURN: "Return to vendor",
  DEBIT_NOTE: "Debit note", SO_SHIP: "Shipment (cost of goods)", INVOICE: "Sales invoice", PAYMENT: "Customer payment",
  RECEIPT: "Customer receipt", SO_RETURN: "Sales return (goods back)", CREDIT_NOTE: "Credit note", REFUND: "Customer refund",
  OPENING: "Opening stock",
};
const PAGE = 50;

const Overdue = ({ days }: { days: number }) =>
  days > 0 ? <span className="overdue">{days === 1 ? "1 day overdue" : `${days} days overdue`}</span> : <span className="muted">Not overdue</span>;

/** A list's total, and whether it equals its ledger account (the server checks both from the books). */
export function AccountCheck({ ledger, account }: { ledger: { total: string; account_balance: string }; account: string }) {
  return <>
    <p className="total">Total <b><Money value={ledger.total} /></b></p>
    {sameMoney(ledger.total, ledger.account_balance)
      ? <p className="success" role="status">Equals the {account}.</p>
      : <p className="error" role="alert">The total does not equal the {account}: {inr(ledger.account_balance)}. Tell your administrator.</p>}
  </>;
}

export function Journals() {
  const [from, setFrom] = useState(""), [to, setTo] = useState(""), [kind, setKind] = useState(""), [offset, setOffset] = useState(0);
  const list = useLoad(() => api.journals({ from, to, ref_type: kind, limit: PAGE, offset }), [from, to, kind, offset]);
  const periods = useLoad(api.periods, []);                            // the company's today, for the calendars
  const filter = (set: (v: string) => void) => (v: string | null) => { if (v !== null) { set(v); setOffset(0); } };
  return (
    <Page title="Journals">
      <div className="filters">
        <DateInput label="From" value={from} onChange={filter(setFrom)} today={periods.data?.today} />
        <DateInput label="To" value={to} onChange={filter(setTo)} today={periods.data?.today} />
        <label>Kind
          <select value={kind} onChange={(e) => filter(setKind)(e.target.value)}>
            <option value="">All kinds</option>
            {Object.entries(KINDS).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
          </select>
        </label>
      </div>
      <ErrorBox error={list.error} />
      {list.loading && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="muted">No entries here.</p>}
      {list.data?.map((e) => (
        <article className="entry" key={e.id}>
          <p><b>{day(e.posting_date)}</b> {KINDS[e.ref_type] ?? e.ref_type} · <span>{e.memo}</span></p>
          <p className="muted">by {e.posted_by ?? "someone before authors were recorded"} · entry {e.id}</p>
          {e.reverses_id && <p className="muted">Reverses entry {e.reverses_id}</p>}
          {e.reversed_by_id && <p className="muted">Reversed by entry {e.reversed_by_id}</p>}
          {e.lines.length === 0                     // a zero-value posting: the record of it, no amounts (R10)
            ? <p className="muted">Zero value: nothing was posted to the accounts.</p>
            : <div className="table-wrap"><table aria-label={`Entry ${e.id}`}>
              <thead><tr><th>Account</th><th className="num">Debit</th><th className="num">Credit</th></tr></thead>
              <tbody>{e.lines.map((l, i) => <tr key={i}><td>{l.account} {l.name}</td>
                <td className="num">{isZero(l.debit, 2) ? "" : inr(l.debit)}</td><td className="num">{isZero(l.credit, 2) ? "" : inr(l.credit)}</td></tr>)}</tbody>
            </table></div>}
        </article>
      ))}
      <div className="actions">
        {offset > 0 && <button onClick={() => setOffset(offset - PAGE)}>Newer entries</button>}
        {list.data?.length === PAGE && <button onClick={() => setOffset(offset + PAGE)}>Older entries</button>}
      </div>
    </Page>
  );
}

export function Receivables() {
  const r = useLoad(api.receivables, []);
  return (
    <Page title="Receivables">
      <ErrorBox error={r.error} />
      {r.loading && <p>Loading…</p>}
      {r.data && <>
        {r.data.lines.length === 0 && <p className="muted">No customer owes anything.</p>}
        <div className="table-wrap"><table aria-label="Receivables">
          <thead><tr><th>Customer</th><th>Order</th><th>Invoiced</th><th>Due</th><th /><th className="num">Total</th><th className="num">Paid</th><th className="num">Open</th></tr></thead>
          <tbody>{r.data.lines.map((l) => (
            <tr key={l.so_id}><td>{l.customer}</td><td><Link to={`/sales/${l.so_id}`}>{l.so_number}</Link></td>
              <td>{day(l.invoice_date)}</td><td>{day(l.due_date)}</td><td><Overdue days={l.days_overdue} /></td>
              <td className="num">{inr(l.total)}</td><td className="num">{inr(l.paid)}</td><td className="num"><b>{inr(l.open)}</b></td></tr>
          ))}</tbody>
        </table></div>
        <AccountCheck ledger={r.data} account="receivables account (1100)" />
        {!isZero(r.data.advances, 2) && <>
          <p className="total">Less customer advances <b><Link to="/reports/customer-advances">{inr(r.data.advances)}</Link></b></p>
          <p className="total">Net owed <b><Money value={r.data.net} /></b></p>
        </>}
      </>}
    </Page>
  );
}

export function Payables() {
  const r = useLoad(api.payables, []);
  return (
    <Page title="Payables">
      <ErrorBox error={r.error} />
      {r.loading && <p>Loading…</p>}
      {r.data && <>
        {r.data.lines.length === 0 && <p className="muted">Nothing is owed to suppliers.</p>}
        <div className="table-wrap"><table aria-label="Payables">
          <thead><tr><th>Supplier</th><th>Order</th><th>Document</th><th>Dated</th><th>Due</th><th /><th className="num">Amount</th><th className="num">Debit notes</th><th className="num">Paid</th><th className="num">Open</th><th>Payment</th></tr></thead>
          <tbody>{r.data.lines.map((l) => (
            <tr key={`${l.po_id}-${l.bill_id ?? "before"}`}><td>{l.vendor}</td><td><Link to={`/purchase/${l.po_id}`}>{l.po_number}</Link></td>
              <td>{l.kind === "bill" ? `${l.number} (${l.vendor_ref})` : "Received before supplier bills"}</td>
              <td>{day(l.date)}</td><td>{day(l.due_date)}</td><td><Overdue days={l.days_overdue} /></td>
              <td className="num">{inr(l.amount)}</td><td className="num">{inr(l.debited ?? "0.00")}</td><td className="num">{inr(l.paid)}</td>
              <td className="num"><b>{inr(l.open)}</b></td><td><SupplierPaymentBadge status={l.payment_status} /></td></tr>
          ))}</tbody>
        </table></div>
        <p className="muted">Each document shows what supplier payments applied to it and what debit notes took off it.</p>
        <AccountCheck ledger={r.data} account="payables account (2000)" />
      </>}
    </Page>
  );
}

export function Grni() {
  const { can } = useAuth();
  const r = useLoad(api.grni, []), items = useLoad(api.items, []);
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  return (
    <Page title="Goods received, not billed">
      <ErrorBox error={r.error} />
      {r.loading && <p>Loading…</p>}
      {r.data && <>
        {r.data.lines.length === 0 && <p className="muted">Every receipt has its bill.</p>}
        <div className="table-wrap"><table aria-label="Goods received, not billed">
          <thead><tr><th>Supplier</th><th>Order</th><th>Item</th><th className="num">Quantity</th><th className="num">Value</th><th /></tr></thead>
          <tbody>{r.data.lines.map((l) => (
            <tr key={l.po_line_id}><td>{l.vendor}</td><td><Link to={`/purchase/${l.po_id}`}>{l.po_number}</Link></td>
              <td>{itemName(l.item_id)}</td><td className="num">{qty(l.qty)}</td><td className="num">{inr(l.value)}</td>
              <td>{can("finance.write") && <Link className="button small" to={`/purchase/${l.po_id}/bill`}>Enter bill</Link>}</td></tr>
          ))}</tbody>
        </table></div>
        <AccountCheck ledger={r.data} account="GRNI account (2200)" />
      </>}
    </Page>
  );
}
