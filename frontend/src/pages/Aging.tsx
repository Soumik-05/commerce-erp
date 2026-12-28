import { Fragment, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { DateInput } from "../DateInput";
import { day } from "../dates";
import { toId } from "../ids";
import { isZero } from "../decimal";
import { inr } from "../format";
import type { AgingBucket, AgingSums } from "../types";
import { ErrorBox, Money, Page, StatusBadge, msg, useLoad } from "../ui";

export const BUCKET_LABEL: Record<AgingBucket, string> = {
  not_due: "Not due", "0_30": "0-30", "31_60": "31-60", "61_90": "61-90", over_90: "Over 90",
};
const BUCKETS = Object.keys(BUCKET_LABEL) as AgingBucket[];

const pastDue = (days: number) =>
  days < 0 ? <span className="muted">Due in {-days === 1 ? "1 day" : `${-days} days`}</span>
    : days === 0 ? <span>Due today</span> : <span className="overdue">{days === 1 ? "1 day" : `${days} days`} past due</span>;

const Sums = ({ s }: { s: AgingSums }) => <>
  {BUCKETS.map((b) => <td key={b} className="num">{isZero(s[b], 2) ? <span className="muted">-</span> : inr(s[b])}</td>)}
  <td className="num"><b>{inr(s.total)}</b></td><td className="num">{inr(s.advances)}</td>
  <td className="num"><Money value={s.net} /></td>
</>;

/** AR aging (roadmap 1.8): what customers owe as of a day, by customer (each opens its invoices) or by invoice, in
 *  buckets of days past the invoice's due date; advances beside the buckets. The server says whether the totals equal
 *  the receivables (1100) and advances (2300) accounts. Prints on its own; downloads as CSV. */
export function ArAging() {
  const [asOf, setAsOf] = useState(""), [customer, setCustomer] = useState("");
  const [view, setView] = useState<"customer" | "invoice">("customer");
  const [open, setOpen] = useState<Set<number>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const periods = useLoad(api.periods, []), customers = useLoad(api.customers, []);
  const cid = customer ? toId(customer) : undefined;
  const r = useLoad(() => api.arAging(asOf || undefined, cid), [asOf, customer]);
  const toggle = (id: number) => setOpen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const download = async () => {
    setError(null);
    try {
      const blob = await api.arAgingCsv(asOf || undefined, cid);
      const a = document.createElement("a"); a.href = URL.createObjectURL(blob);
      a.download = `ar-aging-${r.data?.as_of ?? asOf}.csv`; a.click(); URL.revokeObjectURL(a.href);
    } catch (e) { setError(msg(e)); }
  };
  const data = r.data;
  return (
    <Page title="AR aging">
      <div className="filters no-print">
        <DateInput label="As of (leave empty for today)" value={asOf} today={periods.data?.today} max={periods.data?.today}
                   onChange={(v) => { if (v !== null) setAsOf(v); }} />
        <label>Customer
          <select value={customer} onChange={(e) => setCustomer(e.target.value)}>
            <option value="">All customers</option>
            {(customers.data ?? []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
        <label className="check"><input type="radio" name="view" checked={view === "customer"} onChange={() => setView("customer")} /> By customer</label>
        <label className="check"><input type="radio" name="view" checked={view === "invoice"} onChange={() => setView("invoice")} /> By invoice</label>
      </div>
      <div className="actions no-print">
        <button onClick={() => window.print()}>Print</button>
        <button onClick={download}>Download CSV</button>
      </div>
      <ErrorBox error={r.error ?? error} />
      {r.loading && <p>Loading…</p>}
      {data && <>
        <p>As of <b>{day(data.as_of)}</b>{cid && data.customers[0] ? <>, {data.customers[0].customer}</> : null}. Days past the due date on each invoice.</p>
        {data.customers.length === 0 && <p className="muted">No customer owed anything on this day.</p>}
        {data.customers.length > 0 && view === "customer" && <div className="table-wrap"><table aria-label="AR aging by customer">
          <thead><tr><th>Customer</th>{BUCKETS.map((b) => <th key={b} className="num">{BUCKET_LABEL[b]}</th>)}
            <th className="num">Total</th><th className="num">Advances</th><th className="num">Net</th></tr></thead>
          <tbody>{data.customers.map((c) => <Fragment key={c.customer_id}>
            <tr><td><button className="link" aria-expanded={open.has(c.customer_id)} onClick={() => toggle(c.customer_id)}>
              {c.customer ?? `Customer #${c.customer_id}`}</button> <span className="muted">({c.invoices.length === 1 ? "1 invoice" : `${c.invoices.length} invoices`})</span></td>
              <Sums s={c} /></tr>
            {open.has(c.customer_id) && c.invoices.map((i) => <tr key={i.invoice_id}>
              <td><Link to={`/invoices/${i.invoice_id}`}>{i.number}</Link> <span className="muted">due {day(i.due_date)}</span> {pastDue(i.days_past_due)}</td>
              {BUCKETS.map((b) => <td key={b} className="num">{b === i.bucket ? inr(i.open) : ""}</td>)}
              <td className="num">{inr(i.open)}</td><td /><td /></tr>)}
          </Fragment>)}</tbody>
          <tfoot><tr><th>Total</th><Sums s={data.totals} /></tr></tfoot>
        </table></div>}
        {data.customers.length > 0 && view === "invoice" && <div className="table-wrap"><table aria-label="AR aging by invoice">
          <thead><tr><th>Customer</th><th>Invoice</th><th>Order</th><th>Invoiced</th><th>Due</th><th>Past due</th><th>Bucket</th>
            <th className="num">Total</th><th className="num">Paid</th><th className="num">Credited</th><th className="num">Open</th></tr></thead>
          <tbody>{data.customers.flatMap((c) => c.invoices.map((i) => (
            <tr key={i.invoice_id}><td>{c.customer}</td><td><Link to={`/invoices/${i.invoice_id}`}>{i.number}</Link></td>
              <td><Link to={`/sales/${i.so_id}`}>{i.so_number}</Link></td><td>{day(i.invoice_date)}</td><td>{day(i.due_date)}</td>
              <td>{pastDue(i.days_past_due)}</td><td>{BUCKET_LABEL[i.bucket]}</td>
              <td className="num">{inr(i.total)}</td><td className="num">{inr(i.paid)}</td><td className="num">{inr(i.credited)}</td>
              <td className="num"><b>{inr(i.open)}</b></td></tr>)))}</tbody>
          <tfoot><tr><th colSpan={10}>Total</th><td className="num"><b>{inr(data.totals.total)}</b></td></tr></tfoot>
        </table></div>}
        {!isZero(data.totals.advances, 2) && <p className="total">Less customer advances <b>{inr(data.totals.advances)}</b>; net owed <b><Money value={data.totals.net} /></b></p>}
        {data.matches !== undefined && <p role="status">
          {data.matches
            ? <StatusBadge tone="done" label="Equals Receivables (1100) and Customer advances (2300)" />
            : <StatusBadge tone="refused" label={`Does not equal the accounts: 1100 ${inr(data.account_balance ?? "0")}, 2300 ${inr(data.advances_balance ?? "0")}. Tell your administrator.`} />}
        </p>}
      </>}
    </Page>
  );
}
