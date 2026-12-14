import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { sameMoney, sumMoney } from "../decimal";
import { ErrorBox, Page, useLoad } from "../ui";

const REPORTS = [
  { to: "/reports/trial-balance", name: "Trial balance", note: "Every account's debits, credits and balance", perm: "reports.read" },
  { to: "/reports/profit-and-loss", name: "Profit and loss", note: "Income, expenses and net profit", perm: "reports.read" },
  { to: "/reports/journals", name: "Journals", note: "Every posting, with its lines", perm: "reports.read" },
  { to: "/reports/stock", name: "Stock valuation", note: "Quantity and value of each item", perm: "inventory.read" },
  { to: "/reports/receivables", name: "Receivables", note: "What customers owe, most overdue first", perm: "reports.read" },
  { to: "/reports/payables", name: "Payables", note: "What we owe suppliers, most overdue first", perm: "reports.read" },
  { to: "/reports/grni", name: "Goods received, not billed", note: "Received from suppliers, their bill awaited", perm: "reports.read" },
];

/** The reports a person's role may read. */
export default function Reports() {
  const { can } = useAuth();
  return (
    <Page title="Reports" back="/">
      <div className="tiles">
        {REPORTS.filter((r) => can(r.perm)).map((r) => <Link key={r.to} className="tile" to={r.to}><b>{r.name}</b><span>{r.note}</span></Link>)}
      </div>
    </Page>
  );
}

export const AsOf = ({ value, onChange }: { value: string; onChange: (v: string) => void }) => (
  <label>As of (leave empty for all)<input type="date" value={value} onChange={(e) => onChange(e.target.value)} /></label>
);

export function TrialBalance() {
  const [day, setDay] = useState("");
  const tb = useLoad(() => api.trialBalance(day || undefined), [day]);
  const t = tb.data;
  return (
    <Page title="Trial balance" back="/reports">
      <AsOf value={day} onChange={setDay} />
      <ErrorBox error={tb.error} />
      {tb.loading && <p>Loading…</p>}
      {t && <>
        <table aria-label="Trial balance">
          <thead><tr><th>Account</th><th>Name</th><th>Debit</th><th>Credit</th><th>Balance</th></tr></thead>
          <tbody>{t.accounts.map((a) => <tr key={a.code}><td>{a.code}</td><td>{a.name}</td><td>{a.debit}</td><td>{a.credit}</td><td>{a.balance}</td></tr>)}</tbody>
          <tfoot><tr><th colSpan={2}>Total</th><th>{t.total_debit}</th><th>{t.total_credit}</th><th /></tr></tfoot>
        </table>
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
    <Page title="Profit and loss" back="/reports">
      <AsOf value={day} onChange={setDay} />
      <ErrorBox error={pl.error} />
      {pl.data && (
        <dl className="figures">
          <dt>Income</dt><dd>₹ {pl.data.income}</dd>
          <dt>Expenses</dt><dd>₹ {pl.data.expense}</dd>
          <dt>Net profit</dt><dd><b>₹ {pl.data.net_profit}</b></dd>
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
    <Page title="Stock valuation" back={finance ? "/reports" : "/"}>
      <ErrorBox error={stock.error ?? tb.error} />
      {stock.loading && <p>Loading…</p>}
      {stock.data && <>
        <table aria-label="Stock">
          <thead><tr><th>SKU</th><th>Item</th><th>Quantity</th><th>Value</th><th /></tr></thead>
          <tbody>{stock.data.map((r) => (
            <tr key={r.item_id}><td>{r.sku}</td><td>{r.name}</td><td>{r.qty}</td><td>{r.value}</td>
              <td>{r.below_reorder && <span className="overdue">Below reorder level</span>}</td></tr>
          ))}</tbody>
        </table>
        <p className="total">Total stock value <b>₹ {total ?? "—"}</b></p>
        {total && gl !== undefined && (sameMoney(total, gl)
          ? <p className="success" role="status">Equals the inventory account (1200): ₹ {gl}.</p>
          : <p className="error" role="alert">Does not equal the inventory account (1200): ₹ {gl}. Tell your administrator.</p>)}
      </>}
    </Page>
  );
}
