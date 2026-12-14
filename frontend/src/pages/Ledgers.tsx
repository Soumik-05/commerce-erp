import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { sameMoney } from "../decimal";
import type { Ledger } from "../types";
import { ErrorBox, Page, useLoad } from "../ui";

const KINDS: Record<string, string> = {
  PO_RECEIPT: "Goods received", SUPPLIER_BILL: "Supplier bill", SUPPLIER_PAYMENT: "Supplier payment",
  SO_SHIP: "Shipment (cost of goods)", INVOICE: "Sales invoice", PAYMENT: "Customer payment", OPENING: "Opening stock",
};
const PAGE = 50;

const Overdue = ({ days }: { days: number }) =>
  days > 0 ? <span className="overdue">{days === 1 ? "1 day overdue" : `${days} days overdue`}</span> : <span className="muted">Not overdue</span>;

/** A list's total, and whether it equals its ledger account (the server checks both from the books). */
function AccountCheck({ ledger, account }: { ledger: Ledger<unknown>; account: string }) {
  return <>
    <p className="total">Total <b>₹ {ledger.total}</b></p>
    {sameMoney(ledger.total, ledger.account_balance)
      ? <p className="success" role="status">Equals the {account}.</p>
      : <p className="error" role="alert">The total does not equal the {account}: ₹ {ledger.account_balance}. Tell your administrator.</p>}
  </>;
}

export function Journals() {
  const [from, setFrom] = useState(""), [to, setTo] = useState(""), [kind, setKind] = useState(""), [offset, setOffset] = useState(0);
  const list = useLoad(() => api.journals({ from, to, ref_type: kind, limit: PAGE, offset }), [from, to, kind, offset]);
  const filter = (set: (v: string) => void) => (v: string) => { set(v); setOffset(0); };
  return (
    <Page title="Journals" back="/reports">
      <div className="filters">
        <label>From<input type="date" value={from} onChange={(e) => filter(setFrom)(e.target.value)} /></label>
        <label>To<input type="date" value={to} onChange={(e) => filter(setTo)(e.target.value)} /></label>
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
          <p><b>{e.posting_date}</b> {KINDS[e.ref_type] ?? e.ref_type} · <span>{e.memo}</span></p>
          <p className="muted">by {e.posted_by ?? "someone before authors were recorded"} · entry {e.id}</p>
          {e.reverses_id && <p className="muted">Reverses entry {e.reverses_id}</p>}
          {e.reversed_by_id && <p className="muted">Reversed by entry {e.reversed_by_id}</p>}
          <table aria-label={`Entry ${e.id}`}>
            <thead><tr><th>Account</th><th>Debit</th><th>Credit</th></tr></thead>
            <tbody>{e.lines.map((l, i) => <tr key={i}><td>{l.account} {l.name}</td><td>{l.debit}</td><td>{l.credit}</td></tr>)}</tbody>
          </table>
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
    <Page title="Receivables" back="/reports">
      <ErrorBox error={r.error} />
      {r.loading && <p>Loading…</p>}
      {r.data && <>
        {r.data.lines.length === 0 && <p className="muted">No customer owes anything.</p>}
        <table aria-label="Receivables">
          <thead><tr><th>Customer</th><th>Order</th><th>Invoiced</th><th>Due</th><th /><th>Total</th><th>Paid</th><th>Open</th></tr></thead>
          <tbody>{r.data.lines.map((l) => (
            <tr key={l.so_id}><td>{l.customer}</td><td><Link to={`/sales/${l.so_id}`}>{l.so_number}</Link></td>
              <td>{l.invoice_date}</td><td>{l.due_date}</td><td><Overdue days={l.days_overdue} /></td>
              <td>{l.total}</td><td>{l.paid}</td><td><b>{l.open}</b></td></tr>
          ))}</tbody>
        </table>
        <AccountCheck ledger={r.data} account="receivables account (1100)" />
      </>}
    </Page>
  );
}

export function Payables() {
  const r = useLoad(api.payables, []);
  return (
    <Page title="Payables" back="/reports">
      <ErrorBox error={r.error} />
      {r.loading && <p>Loading…</p>}
      {r.data && <>
        {r.data.lines.length === 0 && <p className="muted">Nothing is owed to suppliers.</p>}
        <table aria-label="Payables">
          <thead><tr><th>Supplier</th><th>Order</th><th>Document</th><th>Dated</th><th>Due</th><th /><th>Amount</th><th>Paid</th><th>Open</th></tr></thead>
          <tbody>{r.data.lines.map((l) => (
            <tr key={`${l.po_id}-${l.bill_id ?? "before"}`}><td>{l.vendor}</td><td><Link to={`/purchase/${l.po_id}`}>{l.po_number}</Link></td>
              <td>{l.kind === "bill" ? `${l.number} (${l.vendor_ref})` : "Received before supplier bills"}</td>
              <td>{l.date}</td><td>{l.due_date}</td><td><Overdue days={l.days_overdue} /></td>
              <td>{l.amount}</td><td>{l.paid}</td><td><b>{l.open}</b></td></tr>
          ))}</tbody>
        </table>
        <p className="muted">A payment is recorded against its purchase order, so it counts against that order's oldest-due bills first.</p>
        <AccountCheck ledger={r.data} account="payables account (2000)" />
      </>}
    </Page>
  );
}

export function Grni() {
  const r = useLoad(api.grni, []), items = useLoad(api.items, []);
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  return (
    <Page title="Goods received, not billed" back="/reports">
      <ErrorBox error={r.error} />
      {r.loading && <p>Loading…</p>}
      {r.data && <>
        {r.data.lines.length === 0 && <p className="muted">Every receipt has its bill.</p>}
        <table aria-label="Goods received, not billed">
          <thead><tr><th>Supplier</th><th>Order</th><th>Item</th><th>Quantity</th><th>Value</th></tr></thead>
          <tbody>{r.data.lines.map((l) => (
            <tr key={l.po_line_id}><td>{l.vendor}</td><td><Link to={`/purchase/${l.po_id}`}>{l.po_number}</Link></td>
              <td>{itemName(l.item_id)}</td><td>{l.qty}</td><td>{l.value}</td></tr>
          ))}</tbody>
        </table>
        <AccountCheck ledger={r.data} account="GRNI account (2200)" />
      </>}
    </Page>
  );
}
