import { type FormEvent, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { DateInput } from "../DateInput";
import { day } from "../dates";
import { compare, isMoney, isPositive, isZero, minus, sameMoney, sumMoney } from "../decimal";
import { inr } from "../format";
import { toId } from "../ids";
import { useReversal, WHAT } from "../ReverseDialog";
import { oldestFirst } from "../receipts";
import type { Invoice, PaymentStatus, Receipt, ReceiptMethod, ReceiptStatus } from "../types";
import { ErrorBox, Money, Page, StatusBadge, type Tone, useAction, useLoad } from "../ui";

export const METHOD_LABEL: Record<ReceiptMethod, string> = {
  bank: "Bank transfer", upi: "UPI", cash: "Cash", cheque: "Cheque", card: "Card", other: "Other",
};
const RECEIPT_STATUS_LABEL: Record<ReceiptStatus, string> = { posted: "Posted", reversed: "Reversed" };
const RECEIPT_TONE: Record<ReceiptStatus, Tone> = { posted: "done", reversed: "refused" };
export const ReceiptBadge = ({ status }: { status: ReceiptStatus }) =>
  <StatusBadge label={RECEIPT_STATUS_LABEL[status] ?? status} tone={RECEIPT_TONE[status] ?? "waiting"} />;
export const PAYMENT_STATUS_LABEL: Record<PaymentStatus, string> = {
  unpaid: "Unpaid", partly_paid: "Partly paid", paid: "Paid", credited: "Credited",
};
const PAYMENT_TONE: Record<PaymentStatus, Tone> = { unpaid: "due", partly_paid: "progress", paid: "done", credited: "done" };
export const PaymentBadge = ({ status }: { status: PaymentStatus }) =>
  <StatusBadge label={PAYMENT_STATUS_LABEL[status] ?? status} tone={PAYMENT_TONE[status] ?? "waiting"} />;
const KIND_LABEL = {
  allocation: "Applied", unallocation: "Taken off", receipt_reversal: "Receipt reversed", credit_note: "Given back by a credit note",
} as const;

/** The company's customer receipts, newest first (roadmap 1.6), posted or reversed: what each applied and what it
 *  keeps as the customer's advance. */
export function ReceiptList() {
  const { can } = useAuth();
  const [params, setParams] = useSearchParams();
  const status = (params.get("status") ?? "") as ReceiptStatus | "";
  const list = useLoad(() => api.receipts(status || undefined), [status]);
  const customers = useLoad(api.customers, []);
  const name = (id: number) => customers.data?.find((c) => c.id === id)?.name ?? `#${id}`;
  return (
    <Page title="Customer receipts">
      {can("finance.write") && <div className="actions"><Link className="button primary" to="/receipts/new">New receipt</Link></div>}
      <div className="chips" role="group" aria-label="Filter by status">
        {(["", "posted", "reversed"] as const).map((s) => (
          <button key={s} className={`chip ${s === status ? "on" : ""}`} aria-pressed={s === status}
                  onClick={() => setParams(s ? { status: s } : {})}>{s ? RECEIPT_STATUS_LABEL[s] : "All"}</button>
        ))}
      </div>
      <ErrorBox error={list.error} />
      {list.loading && !list.data && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="empty">No receipts here.</p>}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Customer receipts">
          <thead><tr><th>Receipt</th><th>Date</th><th>Customer</th><th>Method</th><th>Reference</th>
            <th className="num">Amount</th><th className="num">Applied</th><th className="num">Advance</th><th>Status</th></tr></thead>
          <tbody>{list.data.map((r) => (
            <tr key={r.id}><td className="nowrap"><Link to={`/receipts/${r.id}`}>{r.number}</Link></td>
              <td className="nowrap">{day(r.receipt_date)}</td><td>{name(r.customer_id)}</td><td>{METHOD_LABEL[r.method] ?? r.method}</td>
              <td>{r.reference ?? ""}</td><td className="num">{inr(r.amount)}</td><td className="num">{inr(r.allocated)}</td>
              <td className="num">{inr(r.unallocated)}</td><td><ReceiptBadge status={r.status} /></td></tr>
          ))}</tbody>
        </table></div>
      )}
      {list.data?.length === 200 && <p className="muted">The latest 200 are shown.</p>}
    </Page>
  );
}

/** Money received from a customer: the amount, how and when, applied to their open invoices (filled oldest first,
 *  each changeable); what no invoice takes is kept as their advance. The server checks it all again. */
export function NewReceipt() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const customers = useLoad(api.customers, []);
  const periods = useLoad(api.periods, []);
  const today = periods.data?.today;
  const [customer, setCustomer] = useState<number | null>(toId(params.get("customer")) || null);
  const [amount, setAmount] = useState(""), [method, setMethod] = useState<ReceiptMethod>("bank");
  const [reference, setReference] = useState(""), [date, setDate] = useState<string | null>("");
  const [applied, setApplied] = useState<Record<number, string>>({});
  const open = useLoad(() => (customer ? api.openInvoices(customer) : Promise.resolve([] as Invoice[])), [customer]);
  const act = useAction();
  const when = date || today || "";
  const payable = useMemo(() => (open.data ?? []).filter((i) => !when || i.invoice_date <= when), [open.data, when]);
  const fill = (value: string) => setApplied(oldestFirst(isMoney(value) ? value : "0", payable.map((i) => ({ id: i.id, balance: i.balance }))));
  useEffect(() => { fill(amount); }, [open.data, when]);          // eslint-disable-line react-hooks/exhaustive-deps
  const values = Object.values(applied).filter((v) => v !== "");
  const total = sumMoney(values.length ? values : ["0"]);
  const advance = isMoney(amount) && total !== null ? minus(amount, total) : null;
  const over = (open.data ?? []).find((i) => applied[i.id] && compare(applied[i.id], i.balance, 2) === 1);
  const problem = !customer ? "Choose the customer." : !isPositive(amount, 2) ? "Enter the amount received, up to 2 decimals."
    : total === null ? "Each amount applied needs up to 2 decimals." : over ? `${over.number} has only ${inr(over.balance)} open.`
    : advance !== null && advance.startsWith("-") ? "The amounts applied come to more than the receipt." : date === null ? "Enter a valid date." : null;
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (problem) return;
    const allocations = Object.entries(applied).filter(([, v]) => v !== "" && !isZero(v, 2))
      .map(([id, v]) => ({ invoice_id: toId(id), amount: v }));
    const r = await act.run((k) => api.createReceipt({ customer_id: customer!, amount, method, allocations,
      ...(reference.trim() ? { reference: reference.trim() } : {}), ...(date ? { receipt_date: date } : {}) }, k),
      `receipt-${customer}-${amount}-${date}-${JSON.stringify(allocations)}`);
    if (r) navigate(`/receipts/${r.id}`);
  };
  return (
    <Page title="New receipt">
      <form onSubmit={submit} className="form">
        <label>Customer
          <select value={customer ?? ""} onChange={(e) => setCustomer(toId(e.target.value) || null)} required>
            <option value="">Choose…</option>
            {customers.data?.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
        <label>Amount received
          <input inputMode="decimal" value={amount} onChange={(e) => { setAmount(e.target.value); fill(e.target.value); }} required />
        </label>
        <label>Method
          <select value={method} onChange={(e) => setMethod(e.target.value as ReceiptMethod)}>
            {Object.entries(METHOD_LABEL).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
          </select>
        </label>
        <label>Reference (optional)
          <input value={reference} maxLength={50} onChange={(e) => setReference(e.target.value)} placeholder="UTR or cheque number" />
        </label>
        <DateInput label="Date received (optional)" value={date} onChange={setDate} max={today} today={today} />
        <p className="muted">Leave the date empty: today in the company's time.</p>
        <ErrorBox error={open.error ?? customers.error} />
        {customer && open.data?.length === 0 && <p className="muted">This customer has no open invoices: the whole receipt is kept as their advance.</p>}
        {!!open.data?.length && <>
          <div className="table-wrap"><table aria-label="Open invoices">
            <thead><tr><th>Invoice</th><th>Date</th><th>Due</th><th className="num">Total</th><th className="num">Open</th><th className="num">Apply</th></tr></thead>
            <tbody>{open.data.map((i) => (
              <tr key={i.id}><td className="nowrap">{i.number}</td><td className="nowrap">{day(i.invoice_date)}</td>
                <td className="nowrap">{day(i.due_date)}</td><td className="num">{inr(i.total)}</td><td className="num">{inr(i.balance)}</td>
                <td className="num">{when && i.invoice_date > when ? <span className="muted">Dated after the receipt</span>
                  : <input aria-label={`Apply to ${i.number}`} inputMode="decimal" value={applied[i.id] ?? ""}
                           onChange={(e) => setApplied({ ...applied, [i.id]: e.target.value })} />}</td></tr>
            ))}</tbody>
          </table></div>
          <div className="actions"><button type="button" onClick={() => fill(amount)}>Fill oldest first</button></div>
        </>}
        {total !== null && advance !== null && !advance.startsWith("-") && (
          <p className="total" role="status">Applied <b>{inr(total)}</b>
            {!sameMoney(advance, "0") && <>; kept as an advance <b>{inr(advance)}</b></>}</p>
        )}
        {problem && amount && <p className="field-error">{problem}</p>}
        <ErrorBox error={act.error} />
        <button className="primary" disabled={act.busy || !!problem}>Record receipt</button>
      </form>
    </Page>
  );
}

/** One receipt: what it applied to which invoice, what was taken off or reversed, and what it keeps as an advance,
 *  which accounts can apply to the customer's open invoices, oldest first, or give back to the customer (a refund,
 *  roadmap 1.7: never by who posted the receipt, unless an admin). */
export function ReceiptDetail() {
  const id = toId(useParams().id);
  const { can } = useAuth();
  const receipt = useLoad(() => api.getReceipt(id), [id]);
  const customers = useLoad(api.customers, []);
  const act = useAction();
  const [refunding, setRefunding] = useState(false);
  const [back, setBack] = useState({ amount: "", method: "bank" as ReceiptMethod, reference: "", reason: "" });
  const r: Receipt | null = receipt.data;
  const rev = useReversal(() => receipt.reload());
  if (!r) return <Page title="Receipt"><ErrorBox error={receipt.error} />{receipt.loading && <p>Loading…</p>}</Page>;
  const customer = customers.data?.find((c) => c.id === r.customer_id)?.name ?? `#${r.customer_id}`;
  const allocate = async () => {
    const done = await act.run((k) => api.allocateReceipt(r.id, k), `receipt-allocate-${r.id}-${r.unallocated}`);
    if (done) receipt.reload();
  };
  const refund = async (e: FormEvent) => {
    e.preventDefault();
    const body = { amount: back.amount.trim(), method: back.method, reason: back.reason.trim(),
                   ...(back.reference.trim() ? { reference: back.reference.trim() } : {}) };
    if (await act.run((k) => api.refundReceipt(r.id, body, k), `receipt-refund-${r.id}-${JSON.stringify(body)}`)) {
      setRefunding(false); setBack({ amount: "", method: "bank", reference: "", reason: "" }); receipt.reload();
    }
  };
  const takesOff = r.allocations.some((a) => a.can_take_off);
  const refundProblem = !isPositive(back.amount, 2) ? "Enter the amount given back, up to 2 decimals."
    : compare(back.amount, r.unallocated, 2) === 1 ? `The advance is only ${inr(r.unallocated)}.`
    : back.reason.trim().length < 3 ? "Say why the money goes back." : null;
  return (
    <Page title={r.number}>
      <dl className="figures">
        <dt>Customer</dt><dd>{customer}</dd>
        <dt>Date</dt><dd>{day(r.receipt_date)}</dd>
        <dt>Method</dt><dd>{METHOD_LABEL[r.method] ?? r.method}{r.reference ? ` · ${r.reference}` : ""}</dd>
        <dt>Status</dt><dd><ReceiptBadge status={r.status} /></dd>
        <dt>Amount</dt><dd>{inr(r.amount)}</dd>
        <dt>Applied to invoices</dt><dd>{inr(r.allocated)}</dd>
        {isPositive(r.refunded ?? "0", 2) && <><dt>Given back</dt><dd>{inr(r.refunded ?? "0")}</dd></>}
        <dt>Kept as an advance</dt><dd><b>{inr(r.unallocated)}</b></dd>
      </dl>
      {r.status === "posted" && isPositive(r.unallocated, 2) && can("finance.write") && (
        <div className="actions">
          <button className="primary" disabled={act.busy} onClick={allocate}>Allocate the advance</button>
          <span className="muted">to {customer}'s open invoices, oldest first</span>
          {!refunding && <button disabled={act.busy} onClick={() => setRefunding(true)}>Refund…</button>}
        </div>
      )}
      {refunding && r.status === "posted" && (
        <form className="form" aria-label="Refund the advance" onSubmit={refund}>
          <label>Amount given back<input inputMode="decimal" value={back.amount} onChange={(e) => setBack({ ...back, amount: e.target.value })} /></label>
          <label>Method
            <select value={back.method} onChange={(e) => setBack({ ...back, method: e.target.value as ReceiptMethod })}>
              {Object.entries(METHOD_LABEL).filter(([k]) => k !== "other").map(([k, label]) => <option key={k} value={k}>{label}</option>)}
            </select>
          </label>
          <label>Reference (optional)<input value={back.reference} maxLength={50} onChange={(e) => setBack({ ...back, reference: e.target.value })} /></label>
          <label>Reason (kept on the refund)
            <textarea value={back.reason} minLength={3} maxLength={200} onChange={(e) => setBack({ ...back, reason: e.target.value })} />
          </label>
          {back.amount && refundProblem && <p className="field-error">{refundProblem}</p>}
          <button className="primary" disabled={act.busy || !!refundProblem}>Give the money back</button>
          <button type="button" onClick={() => setRefunding(false)}>Never mind</button>
        </form>
      )}
      <ErrorBox error={act.error} />
      {r.can_reverse && !rev.showing && <p><button disabled={act.busy} onClick={() => rev.open({
        title: `Reverse ${r.number}`, what: WHAT.receipt, keyName: `receipt-reverse-${r.id}`, confirm: "Reverse the receipt",
        send: (b, k) => api.reverseReceipt(r.id, b, k) })}>Reverse this receipt…</button></p>}
      {rev.dialog}
      {r.allocations.length === 0 ? <p className="muted">Nothing applied to invoices yet.</p> : (
        <div className="table-wrap"><table aria-label="Allocations">
          <thead><tr><th>Date</th><th>Invoice</th><th>Order</th><th>What</th><th className="num">Amount</th>
            {takesOff && <th></th>}</tr></thead>
          <tbody>{r.allocations.map((a) => (
            <tr key={a.id} className={a.standing || a.kind !== "allocation" ? undefined : "muted"}>
              <td className="nowrap">{day(a.allocation_date)}</td>
              <td className="nowrap"><Link to={`/invoices/${a.invoice_id}`}>{a.invoice_number}</Link></td>
              <td>{a.so_id && <Link to={`/sales/${a.so_id}`}>Order</Link>}</td>
              <td>{KIND_LABEL[a.kind] ?? a.kind}{a.kind === "allocation" && !a.standing ? " (undone)" : ""}</td>
              <td className="num"><Money value={a.amount} /></td>
              {takesOff && <td>{a.can_take_off && <button className="small" disabled={rev.showing}
                aria-label={`Take off ${inr(a.amount)} from ${a.invoice_number}`}
                onClick={() => rev.open({ title: `Take ${inr(a.amount)} off ${a.invoice_number}`, what: WHAT.receiptAllocation,
                                          keyName: `receipt-take-off-${a.id}`, confirm: "Take the allocation off",
                                          send: (b, k) => api.takeOffReceiptAllocation(r.id, a.id, b, k) })}>Take off…</button>}</td>}</tr>
          ))}</tbody>
        </table></div>
      )}
      {!!r.refunds?.length && (
        <div className="table-wrap"><table aria-label="Refunds">
          <thead><tr><th>Refund</th><th>Date</th><th>Method</th><th>Reason</th><th className="num">Amount</th></tr></thead>
          <tbody>{r.refunds.map((f) => (
            <tr key={f.id}><td className="nowrap">{f.number}</td><td className="nowrap">{day(f.refund_date)}</td>
              <td>{METHOD_LABEL[f.method] ?? f.method}{f.reference ? ` · ${f.reference}` : ""}</td><td>{f.reason}</td>
              <td className="num">{inr(f.amount)}</td></tr>
          ))}</tbody>
        </table></div>
      )}
    </Page>
  );
}

/** What customers' receipts keep unallocated, per customer: its total equals the customer advances account (2300). */
export function CustomerAdvances() {
  const r = useLoad(api.customerAdvances, []);
  return (
    <Page title="Customer advances">
      <ErrorBox error={r.error} />
      {r.loading && <p>Loading…</p>}
      {r.data && <>
        {r.data.customers.length === 0 && <p className="muted">No customer has an advance.</p>}
        {!!r.data.customers.length && (
          <div className="table-wrap"><table aria-label="Customer advances">
            <thead><tr><th>Customer</th><th>Receipt</th><th>Date</th><th className="num">Amount</th><th className="num">Advance</th></tr></thead>
            <tbody>{r.data.customers.flatMap((c) => c.receipts.map((x, n) => (
              <tr key={x.id}><td>{n === 0 ? c.customer : ""}</td>
                <td className="nowrap"><Link to={`/receipts/${x.id}`}>{x.number}</Link></td>
                <td className="nowrap">{day(x.receipt_date)}</td><td className="num">{inr(x.amount)}</td><td className="num">{inr(x.unallocated)}</td></tr>
            )))}</tbody>
          </table></div>
        )}
        <p className="total">Total <b><Money value={r.data.total} /></b></p>
        {sameMoney(r.data.total, r.data.account_balance)
          ? <p className="success" role="status">Equals the customer advances account (2300).</p>
          : <p className="error" role="alert">The total does not equal the customer advances account (2300): {inr(r.data.account_balance)}. Tell your administrator.</p>}
      </>}
    </Page>
  );
}
