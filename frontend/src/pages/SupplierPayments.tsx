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
import type { OpenDocument, ReceiptMethod, ReceiptStatus, SupplierPayment } from "../types";
import { ErrorBox, Money, Page, useAction, useLoad } from "../ui";
import { AccountCheck } from "./Ledgers";
import { METHOD_LABEL, ReceiptBadge } from "./Receipts";

const KIND_LABEL = {
  allocation: "Applied", unallocation: "Taken off", payment_reversal: "Payment reversed",
  debit_note: "Taken back by a debit note",
} as const;
/** What a document is called on screen: its bill number, or what a PO's receipts from before bills left payable. */
export const documentName = (d: { number: string | null; po_number: string | null }) =>
  d.number ?? `${d.po_number ?? "PO"}: received before bills`;

/** The company's supplier payments, newest first (roadmap 1.10), posted or reversed: what each applied and what it
 *  keeps as the supplier's advance. */
export function SupplierPaymentList() {
  const { can } = useAuth();
  const [params, setParams] = useSearchParams();
  const status = (params.get("status") ?? "") as ReceiptStatus | "";
  const list = useLoad(() => api.supplierPayments(status || undefined), [status]);
  const vendors = useLoad(api.vendors, []);
  const name = (id: number) => vendors.data?.find((v) => v.id === id)?.name ?? `#${id}`;
  return (
    <Page title="Supplier payments">
      {can("finance.write") && <div className="actions"><Link className="button primary" to="/supplier-payments/new">New payment</Link></div>}
      <div className="chips" role="group" aria-label="Filter by status">
        {(["", "posted", "reversed"] as const).map((s) => (
          <button key={s} className={`chip ${s === status ? "on" : ""}`} aria-pressed={s === status}
                  onClick={() => setParams(s ? { status: s } : {})}>{s ? (s === "posted" ? "Posted" : "Reversed") : "All"}</button>
        ))}
      </div>
      <ErrorBox error={list.error} />
      {list.loading && !list.data && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="empty">No supplier payments here.</p>}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Supplier payments">
          <thead><tr><th>Payment</th><th>Date</th><th>Supplier</th><th>Method</th><th>Reference</th>
            <th className="num">Amount</th><th className="num">Applied</th><th className="num">Advance</th><th>Status</th></tr></thead>
          <tbody>{list.data.map((p) => (
            <tr key={p.id}><td className="nowrap"><Link to={`/supplier-payments/${p.id}`}>{p.number}</Link></td>
              <td className="nowrap">{day(p.payment_date)}</td><td>{name(p.vendor_id)}</td><td>{METHOD_LABEL[p.method] ?? p.method}</td>
              <td>{p.reference ?? ""}</td><td className="num">{inr(p.amount)}</td><td className="num">{inr(p.allocated)}</td>
              <td className="num">{inr(p.unallocated)}</td><td><ReceiptBadge status={p.status} /></td></tr>
          ))}</tbody>
        </table></div>
      )}
      {list.data?.length === 200 && <p className="muted">The latest 200 are shown.</p>}
    </Page>
  );
}

/** Money paid to a supplier: the amount, how and when, applied to their open bills (filled oldest due first, each
 *  changeable); what no bill takes is kept as their advance. The server checks it all again. Documents from before
 *  bills (no bill number) are paid only oldest first, by leaving the list as filled with none changed. */
export function NewSupplierPayment() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const vendors = useLoad(api.vendors, []);
  const periods = useLoad(api.periods, []);
  const today = periods.data?.today;
  const [vendor, setVendor] = useState<number | null>(toId(params.get("vendor")) || null);
  const [amount, setAmount] = useState(""), [method, setMethod] = useState<ReceiptMethod>("bank");
  const [reference, setReference] = useState(""), [date, setDate] = useState<string | null>("");
  const [applied, setApplied] = useState<Record<number, string>>({});
  const open = useLoad(() => (vendor ? api.openBills(vendor) : Promise.resolve([] as OpenDocument[])), [vendor]);
  const act = useAction();
  const when = date || today || "";
  const payable = useMemo(() => (open.data ?? []).filter((d) => !when || d.posting_date <= when), [open.data, when]);
  const fill = (value: string) => setApplied(oldestFirst(isMoney(value) ? value : "0",
    payable.map((d) => ({ id: d.balance_id, balance: d.balance }))));
  useEffect(() => { fill(amount); }, [open.data, when]);          // eslint-disable-line react-hooks/exhaustive-deps
  const values = Object.values(applied).filter((v) => v !== "");
  const total = sumMoney(values.length ? values : ["0"]);
  const advance = isMoney(amount) && total !== null ? minus(amount, total) : null;
  const over = (open.data ?? []).find((d) => applied[d.balance_id] && compare(applied[d.balance_id], d.balance, 2) === 1);
  const asFilled = useMemo(() => JSON.stringify(oldestFirst(isMoney(amount) ? amount : "0",
    payable.map((d) => ({ id: d.balance_id, balance: d.balance })))) === JSON.stringify(applied), [amount, payable, applied]);
  const early = (open.data ?? []).some((d) => d.bill_id === null && applied[d.balance_id] && !isZero(applied[d.balance_id], 2));
  const problem = !vendor ? "Choose the supplier." : !isPositive(amount, 2) ? "Enter the amount paid, up to 2 decimals."
    : total === null ? "Each amount applied needs up to 2 decimals." : over ? `${documentName(over)} has only ${inr(over.balance)} open.`
    : advance !== null && advance.startsWith("-") ? "The amounts applied come to more than the payment."
    : early && !asFilled ? "Receipts from before bills are paid oldest due first only: use Fill oldest first."
    : date === null ? "Enter a valid date." : null;
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (problem) return;
    const byBill = (open.data ?? []).filter((d) => d.bill_id !== null && applied[d.balance_id] && !isZero(applied[d.balance_id], 2))
      .map((d) => ({ bill_id: d.bill_id as number, amount: applied[d.balance_id] }));
    const body = { vendor_id: vendor!, amount, method, ...(early ? {} : { allocations: byBill }),
      ...(reference.trim() ? { reference: reference.trim() } : {}), ...(date ? { payment_date: date } : {}) };
    const r = await act.run((k) => api.createSupplierPayment(body, k), `supplier-payment-${JSON.stringify(body)}`);
    if (r) navigate(`/supplier-payments/${r.id}`);
  };
  return (
    <Page title="New supplier payment">
      <form onSubmit={submit} className="form">
        <label>Supplier
          <select value={vendor ?? ""} onChange={(e) => setVendor(toId(e.target.value) || null)} required>
            <option value="">Choose…</option>
            {vendors.data?.map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}
          </select>
        </label>
        <label>Amount paid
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
        <DateInput label="Date paid (optional)" value={date} onChange={setDate} max={today} today={today} />
        <p className="muted">Leave the date empty: today in the company's time.</p>
        <ErrorBox error={open.error ?? vendors.error} />
        {vendor && open.data?.length === 0 && <p className="muted">Nothing of this supplier is open: the whole payment is kept as their advance.</p>}
        {!!open.data?.length && <>
          <div className="table-wrap"><table aria-label="Open bills">
            <thead><tr><th>Bill</th><th>Supplier's number</th><th>Order</th><th>Due</th><th className="num">Amount</th>
              <th className="num">Open</th><th className="num">Apply</th></tr></thead>
            <tbody>{open.data.map((d) => (
              <tr key={d.balance_id}><td className="nowrap">{documentName(d)}</td><td>{d.vendor_ref ?? ""}</td>
                <td className="nowrap"><Link to={`/purchase/${d.po_id}`}>{d.po_number}</Link></td>
                <td className="nowrap">{day(d.due_date)}</td><td className="num">{inr(d.amount)}</td><td className="num">{inr(d.balance)}</td>
                <td className="num">{when && d.posting_date > when ? <span className="muted">Posted after the payment</span>
                  : <input aria-label={`Apply to ${documentName(d)}`} inputMode="decimal" value={applied[d.balance_id] ?? ""}
                           readOnly={d.bill_id === null}
                           onChange={(e) => setApplied({ ...applied, [d.balance_id]: e.target.value })} />}</td></tr>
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
        <button className="primary" disabled={act.busy || !!problem}>Record payment</button>
      </form>
    </Page>
  );
}

/** One supplier payment: what it applied to which bill, what was taken off, taken back by a debit note or reversed,
 *  and what it keeps as an advance, which accounts can apply to the supplier's open bills, oldest due first. */
export function SupplierPaymentDetail() {
  const id = toId(useParams().id);
  const { can } = useAuth();
  const payment = useLoad(() => api.getSupplierPayment(id), [id]);
  const vendors = useLoad(api.vendors, []);
  const act = useAction();
  const p: SupplierPayment | null = payment.data;
  const rev = useReversal(() => payment.reload());
  if (!p) return <Page title="Supplier payment"><ErrorBox error={payment.error} />{payment.loading && <p>Loading…</p>}</Page>;
  const vendor = vendors.data?.find((v) => v.id === p.vendor_id)?.name ?? `#${p.vendor_id}`;
  const takesOff = p.allocations.some((a) => a.can_take_off);
  const allocate = async () => {
    const done = await act.run((k) => api.allocateSupplierPayment(p.id, k), `supplier-payment-allocate-${p.id}-${p.unallocated}`);
    if (done) payment.reload();
  };
  return (
    <Page title={p.number}>
      <dl className="figures">
        <dt>Supplier</dt><dd>{vendor}</dd>
        <dt>Date</dt><dd>{day(p.payment_date)}</dd>
        <dt>Method</dt><dd>{METHOD_LABEL[p.method] ?? p.method}{p.reference ? ` · ${p.reference}` : ""}</dd>
        <dt>Status</dt><dd><ReceiptBadge status={p.status} /></dd>
        <dt>Amount</dt><dd>{inr(p.amount)}</dd>
        <dt>Applied to bills</dt><dd>{inr(p.allocated)}</dd>
        <dt>Kept as an advance</dt><dd><b>{inr(p.unallocated)}</b></dd>
      </dl>
      {p.status === "posted" && isPositive(p.unallocated, 2) && can("finance.write") && (
        <div className="actions">
          <button className="primary" disabled={act.busy} onClick={allocate}>Allocate the advance</button>
          <span className="muted">to {vendor}'s open bills, oldest due first</span>
        </div>
      )}
      <ErrorBox error={act.error} />
      {p.can_reverse && !rev.showing && <p><button disabled={act.busy} onClick={() => rev.open({
        title: `Reverse ${p.number}`, what: WHAT.supplierPayment, keyName: `supplier-payment-reverse-${p.id}`,
        confirm: "Reverse the payment", send: (b, k) => api.reverseSupplierPayment(p.id, b, k) })}>Reverse this payment…</button></p>}
      {rev.dialog}
      {p.allocations.length === 0 ? <p className="muted">Nothing applied to bills yet.</p> : (
        <div className="table-wrap"><table aria-label="Allocations">
          <thead><tr><th>Date</th><th>Bill</th><th>Order</th><th>What</th><th className="num">Amount</th>
            {takesOff && <th></th>}</tr></thead>
          <tbody>{p.allocations.map((a) => (
            <tr key={a.id} className={a.standing || a.kind !== "allocation" ? undefined : "muted"}>
              <td className="nowrap">{day(a.allocation_date)}</td>
              <td className="nowrap">{documentName(a)}{a.vendor_ref ? ` · ${a.vendor_ref}` : ""}</td>
              <td className="nowrap"><Link to={`/purchase/${a.po_id}`}>{a.po_number}</Link></td>
              <td>{KIND_LABEL[a.kind] ?? a.kind}{a.kind === "allocation" && !a.standing ? " (undone)" : ""}</td>
              <td className="num"><Money value={a.amount} /></td>
              {takesOff && <td>{a.can_take_off && <button className="small" disabled={rev.showing}
                aria-label={`Take off ${inr(a.amount)} from ${documentName(a)}`}
                onClick={() => rev.open({ title: `Take ${inr(a.amount)} off ${documentName(a)}`, what: WHAT.supplierAllocation,
                                          keyName: `supplier-take-off-${a.id}`, confirm: "Take the allocation off",
                                          send: (b, k) => api.takeOffSupplierAllocation(p.id, a.id, b, k) })}>Take off…</button>}</td>}</tr>
          ))}</tbody>
        </table></div>
      )}
    </Page>
  );
}

/** What supplier payments keep unallocated, per supplier (debit notes on paid bills give to it, roadmap 1.9): its total
 *  equals the supplier advances account (1500). */
export function SupplierAdvancesReport() {
  const r = useLoad(api.supplierAdvances, []);
  return (
    <Page title="Supplier advances">
      <ErrorBox error={r.error} />
      {r.loading && <p>Loading…</p>}
      {r.data && <>
        {r.data.vendors.length === 0 && <p className="muted">No supplier has an advance.</p>}
        {!!r.data.vendors.length && (
          <div className="table-wrap"><table aria-label="Supplier advances">
            <thead><tr><th>Supplier</th><th>Payment</th><th>Date</th><th className="num">Amount</th><th className="num">Advance</th></tr></thead>
            <tbody>{r.data.vendors.flatMap((v) => v.payments.map((x, n) => (
              <tr key={x.id}><td>{n === 0 ? v.vendor : ""}</td>
                <td className="nowrap"><Link to={`/supplier-payments/${x.id}`}>{x.number}</Link></td>
                <td className="nowrap">{day(x.payment_date)}</td><td className="num">{inr(x.amount)}</td><td className="num">{inr(x.unallocated)}</td></tr>
            )))}</tbody>
          </table></div>
        )}
        <AccountCheck ledger={r.data} account="supplier advances account (1500)" />
      </>}
    </Page>
  );
}
