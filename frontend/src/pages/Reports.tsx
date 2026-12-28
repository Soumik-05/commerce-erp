import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { DateInput } from "../DateInput";
import { sameMoney, sumMoney } from "../decimal";
import { drcr, inr, qty } from "../format";
import { ErrorBox, Money, Page, useLoad } from "../ui";

const REPORTS = [
  { to: "/reports/trial-balance", name: "Trial balance", note: "Every account's debits, credits and balance", perm: "reports.read" },
  { to: "/reports/profit-and-loss", name: "Profit and loss", note: "Income, expenses and net profit", perm: "reports.read" },
  { to: "/reports/journals", name: "Journals", note: "Every posting, with its lines", perm: "reports.read" },
  { to: "/reports/stock", name: "Stock valuation", note: "On hand, reserved, available and value of each item", perm: "inventory.read" },
  { to: "/reports/receivables", name: "Receivables", note: "What customers owe, most overdue first", perm: "reports.read" },
  { to: "/reports/ar-aging", name: "AR aging", note: "Open invoices by days past due, as of any day", perm: "reports.read" },
  { to: "/reports/customer-advances", name: "Customer advances", note: "What customers paid that no invoice has taken yet", perm: "reports.read" },
  { to: "/reports/payables", name: "Payables", note: "What we owe suppliers, most overdue first", perm: "reports.read" },
  { to: "/reports/supplier-advances", name: "Supplier advances", note: "What suppliers owe back after debit notes", perm: "reports.read" },
  { to: "/reports/grni", name: "Goods received, not billed", note: "Received from suppliers, their bill awaited", perm: "reports.read" },
  { to: "/reports/gst", name: "GST summary", note: "Output and input GST by rate, and the net", perm: "reports.read" },
];

/** The reports a person's role may read. */
export default function Reports() {
  const { can } = useAuth();
  return (
    <Page title="Reports">
      <div className="tiles">
        {REPORTS.filter((r) => can(r.perm)).map((r) => <Link key={r.to} className="tile" to={r.to}><b>{r.name}</b><span>{r.note}</span></Link>)}
      </div>
    </Page>
  );
}

/** The day a report is as of; empty for every entry. The calendar opens at the company's today. */
export function AsOf({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const periods = useLoad(api.periods, []);
  return <DateInput label="As of (leave empty for all)" value={value} today={periods.data?.today}
                    onChange={(v) => { if (v !== null) onChange(v); }} />;
}

export function TrialBalance() {
  const [day, setDay] = useState("");
  const tb = useLoad(() => api.trialBalance(day || undefined), [day]);
  const t = tb.data;
  return (
    <Page title="Trial balance">
      <AsOf value={day} onChange={setDay} />
      <ErrorBox error={tb.error} />
      {tb.loading && <p>Loading…</p>}
      {t && <>
        <div className="table-wrap"><table aria-label="Trial balance">
          <thead><tr><th>Account</th><th>Name</th><th className="num">Debit</th><th className="num">Credit</th><th className="num">Balance</th></tr></thead>
          <tbody>{t.accounts.map((a) => <tr key={a.code}><td>{a.code}</td><td>{a.name}</td><td className="num">{inr(a.debit)}</td>
            <td className="num">{inr(a.credit)}</td><td className="num">{drcr(a.balance)}</td></tr>)}</tbody>
          <tfoot><tr><th colSpan={2}>Total</th><th className="num">{inr(t.total_debit)}</th><th className="num">{inr(t.total_credit)}</th><th /></tr></tfoot>
        </table></div>
        {sameMoney(t.total_debit, t.total_credit)
          ? <p className="success" role="status">Debits equal credits.</p>
          : <p className="error" role="alert">Debits and credits differ. Tell your administrator.</p>}
      </>}
    </Page>
  );
}

export function ProfitAndLoss() {
  const [day, setDay] = useState("");
  const pl = useLoad(() => api.profitAndLoss(day || undefined), [day]);
  return (
    <Page title="Profit and loss">
      <AsOf value={day} onChange={setDay} />
      <ErrorBox error={pl.error} />
      {pl.data && (
        <dl className="figures">
          <dt>Income</dt><dd className="num"><Money value={pl.data.income} /></dd>
          <dt>Expenses</dt><dd className="num"><Money value={pl.data.expense} /></dd>
          <dt>Net profit</dt><dd className="num"><b><Money value={pl.data.net_profit} /></b></dd>
        </dl>
      )}
    </Page>
  );
}

/** Stock per item, its exact total, and (for finance) whether it equals the inventory account. */
export function StockValuation() {
  const { can } = useAuth();
  const finance = can("reports.read");
  const stock = useLoad(api.stock, []);
  const tb = useLoad(() => (finance ? api.trialBalance() : Promise.resolve(null)), [finance]);
  const total = stock.data ? sumMoney(stock.data.map((r) => r.value)) : null;
  const gl = tb.data?.accounts.find((a) => a.code === "1200")?.balance;
  return (
    <Page title="Stock valuation">
      <ErrorBox error={stock.error ?? tb.error} />
      {stock.loading && <p>Loading…</p>}
      {stock.data && <>
        <div className="table-wrap"><table aria-label="Stock">
          <thead><tr><th>SKU</th><th>Item</th><th className="num">On hand</th><th className="num">Reserved</th><th className="num">Available</th><th className="num">Value</th><th /></tr></thead>
          <tbody>{stock.data.map((r) => (
            <tr key={r.item_id}><td>{r.sku}</td><td>{r.name}</td><td className="num">{qty(r.qty)}</td><td className="num">{qty(r.reserved)}</td><td className="num">{qty(r.available)}</td><td className="num">{inr(r.value)}</td>
              <td>{r.below_reorder && <span className="overdue">Below reorder level</span>}</td></tr>
          ))}</tbody>
        </table></div>
        <p className="total">Total stock value <b>{total ? inr(total) : "—"}</b></p>
        {total && gl !== undefined && (sameMoney(total, gl)
          ? <p className="success" role="status">Equals the inventory account (1200): {drcr(gl)}.</p>
          : <p className="error" role="alert">Does not equal the inventory account (1200): {drcr(gl)}. Tell your administrator.</p>)}
      </>}
    </Page>
  );
}
