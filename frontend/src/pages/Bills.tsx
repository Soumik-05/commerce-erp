import { type ChangeEvent, useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { DateInput } from "../DateInput";
import { day } from "../dates";
import { compare, isMoney, isPositive, isQty, isZero, orderTotal, remaining } from "../decimal";
import { inr, qty } from "../format";
import { toId } from "../ids";
import type { Bill, BillStatus, PO } from "../types";
import { ErrorBox, Page, StatusBadge, type Tone, useAction, useLoad } from "../ui";

export const BILL_STATUS_LABEL: Record<BillStatus, string> = {
  held: "Held for approval", posted: "Posted", rejected: "Rejected", reversed: "Reversed",
};
const BILL_TONE: Record<BillStatus, Tone> = { held: "due", posted: "done", rejected: "refused", reversed: "refused" };
export const BillBadge = ({ status }: { status: BillStatus }) =>
  <StatusBadge label={BILL_STATUS_LABEL[status] ?? status} tone={BILL_TONE[status] ?? "waiting"} />;

/** Supplier bills of every PO, newest first, filtered by status; bills held for approval are pointed out first. */
export function BillList() {
  const { can } = useAuth();
  const [params, setParams] = useSearchParams();
  const status = (params.get("status") ?? "") as BillStatus | "";
  const list = useLoad(() => api.bills(status || undefined), [status]);
  const held = useLoad(api.heldBills, []);
  const waiting = held.data?.length ?? 0;
  return (
    <Page title="Supplier bills">
      {waiting > 0 && status !== "held" && (
        <p className="notice" role="note">{waiting === 1 ? "1 bill is" : `${waiting} bills are`} held for approval.{" "}
          {can("purchase.approve") ? <Link to="/bills/held">Decide on them</Link>
            : <button className="link" onClick={() => setParams({ status: "held" })}>Show them</button>}</p>
      )}
      <div className="chips" role="group" aria-label="Filter by status">
        {(["", "held", "posted", "rejected", "reversed"] as const).map((s) => (
          <button key={s} className={`chip ${s === status ? "on" : ""}`} aria-pressed={s === status}
                  onClick={() => setParams(s ? { status: s } : {})}>{s ? BILL_STATUS_LABEL[s] : "All"}</button>
        ))}
      </div>
      <ErrorBox error={list.error} />
      {list.loading && !list.data && <p>Loading…</p>}
      {list.data?.length === 0 && (
        <p className="empty">No supplier bills here.{" "}
          {can("finance.write") && can("reports.read") && <>Bills are entered against received goods: see <Link to="/reports/grni">Goods to bill</Link>.</>}</p>
      )}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Supplier bills">
          <thead><tr><th>Bill</th><th>Order</th><th>Supplier</th><th>Invoice</th><th>Bill date</th><th>Due</th>
            <th className="num">Value</th><th>Status</th></tr></thead>
          <tbody>{list.data.map((b) => (
            <tr key={b.id}><td>{b.number}</td><td><Link to={`/purchase/${b.po_id}`}>{b.po_number}</Link></td><td>{b.vendor}</td>
              <td>{b.vendor_ref}</td><td>{day(b.bill_date)}</td><td>{day(b.due_date)}</td><td className="num">{inr(b.value)}</td>
              <td><BillBadge status={b.status} /></td></tr>
          ))}</tbody>
        </table></div>
      )}
      {list.data?.length === 200 && <p className="muted">The latest 200 are shown.</p>}
    </Page>
  );
}
const HELD_REASON: Record<string, string> = {
  price_pct: "the price is further from the order price than the allowed percentage",
  price_amount: "the price difference on this line is more than the allowed amount",
};

/** A held bill's lines that are outside the company's limits, each with why (and, given the order, its price). */
export function HeldReasons({ bill, po, itemName }: { bill: Bill; po?: PO | null; itemName: (id: number) => string }) {
  return (
    <ul className="reasons">
      {bill.lines.filter((l) => l.held_for.length).map((l) => {
        const ordered = po?.lines.find((x) => x.id === l.po_line_id)?.unit_price;
        return <li key={l.po_line_id}>{itemName(l.item_id)}: {qty(l.qty)} at {inr(l.unit_price)}{ordered ? `, ordered at ${inr(ordered)}` : ""}: {l.held_for.map((r) => HELD_REASON[r] ?? r).join("; ")}</li>;
      })}
    </ul>
  );
}

/** Approve or reject a held bill: purchase.approve, never a bill one entered oneself unless an admin. */
export function BillDecision({ bill, onDone }: { bill: Bill; onDone: () => void }) {
  const { me, can } = useAuth();
  const act = useAction();
  const [rejecting, setRejecting] = useState(false), [reason, setReason] = useState("");
  if (bill.status !== "held" || !can("purchase.approve")) return null;
  if (bill.created_by === me?.id && !can("*")) return <p className="muted">You entered this bill, so another approver must approve it.</p>;
  return (
    <div>
      <ErrorBox error={act.error} />
      <div className="actions">
        <button className="primary" disabled={act.busy} onClick={async () => {
          if (await act.run((k) => api.approveBill(bill.po_id, bill.id, k), `bill-approve-${bill.id}`)) onDone();
        }}>Approve bill</button>
        <button disabled={act.busy} onClick={() => setRejecting(true)}>Reject bill…</button>
      </div>
      {rejecting && (
        <form className="inline" onSubmit={async (e) => {
          e.preventDefault();
          const why = reason.trim();
          if (await act.run((k) => api.rejectBill(bill.po_id, bill.id, why, k), `bill-reject-${bill.id}-${why}`)) { setRejecting(false); onDone(); }
        }}>
          <label>Reason (kept in the audit trail)
            <textarea value={reason} onChange={(e) => setReason(e.target.value)} minLength={3} maxLength={500} required />
          </label>
          <button className="danger" disabled={act.busy || reason.trim().length < 3}>Confirm rejection</button>
          <button type="button" onClick={() => setRejecting(false)}>Never mind</button>
        </form>
      )}
    </div>
  );
}

/** A supplier's invoice against the order's received, unbilled lines, prefilled at the order price. */
export function NewBill() {
  const id = toId(useParams().id);
  const po = useLoad(() => api.getPO(id), [id]);
  const items = useLoad(api.items, []), vendors = useLoad(api.vendors, []), periods = useLoad(api.periods, []);
  const act = useAction();
  const [ref, setRef] = useState(""), [billDate, setBillDate] = useState<string | null>(""), [dueDate, setDueDate] = useState<string | null>("");
  const [lines, setLines] = useState<Record<number, { qty: string; price: string }>>({});
  const [done, setDone] = useState<Bill | null>(null);
  const p = po.data, today = periods.data?.today;
  useEffect(() => { if (today) setBillDate((d) => d || today); }, [today]);
  useEffect(() => {
    if (p) setLines(Object.fromEntries(p.lines.map((l) => [l.id, { qty: remaining(l.received_qty, l.billed_qty), price: l.unit_price }])));
  }, [p]);
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;

  if (!p) return <Page title="Supplier bill"><ErrorBox error={po.error} />{po.loading && <p>Loading…</p>}</Page>;
  const open = p.lines.filter((l) => !isZero(remaining(l.received_qty, l.billed_qty)) && lines[l.id]);
  const problem = (l: (typeof open)[number]) => {
    const { qty: n, price } = lines[l.id], unbilled = remaining(l.received_qty, l.billed_qty);
    if (n.trim() !== "" && !isQty(n)) return "Enter a quantity, like 2 or 2.5.";
    if (isQty(n) && compare(n, unbilled) === 1) return `Only ${qty(unbilled)} received and not billed.`;
    if (!isMoney(price)) return "Enter a price in rupees, like 10 or 10.50.";
    return null;
  };
  const billed = open.filter((l) => isPositive(lines[l.id].qty, 4));
  const terms = vendors.data?.find((v) => v.id === p.vendor_id)?.payment_terms_days ?? 30;
  const dateProblem = today && billDate && billDate > today ? `The bill date can't be after today (${day(today)}).`
    : dueDate && billDate && dueDate < billDate ? "The due date can't be before the bill date." : null;
  const ready = ref.trim() !== "" && !!billDate && dueDate !== null && !dateProblem && billed.length > 0 && open.every((l) => !problem(l));
  const total = orderTotal(billed.map((l) => ({ qty: lines[l.id].qty, price: lines[l.id].price })));
  const back = <Link to={`/purchase/${p.id}`}>Back to {p.number}</Link>;

  const trail = [{ label: p.number, to: `/purchase/${p.id}` }];
  if (done) return (
    <Page title={`Supplier bill for ${p.number}`} trail={trail}>
      {done.status === "held" ? <>
        <p className="error" role="status">Bill {done.number} is held for approval: a price is outside the company's limits.</p>
        <HeldReasons bill={done} po={p} itemName={itemName} />
        <p className="muted">An approver decides. Until then nothing is owed to the supplier for it.</p>
      </> : <p className="success" role="status">Bill {done.number} is posted.</p>}
      <p>{back}</p>
    </Page>
  );
  return (
    <Page title={`Supplier bill for ${p.number}`} trail={trail}>
      <p>{vendors.data?.find((v) => v.id === p.vendor_id)?.name}</p>
      {open.length === 0 ? <p className="muted">Nothing received is waiting for its bill.</p> : (
        <form onSubmit={async (e) => {
          e.preventDefault();
          const body = { vendor_ref: ref.trim(), bill_date: billDate ?? "", ...(dueDate ? { due_date: dueDate } : {}),
                         lines: billed.map((l) => ({ line_id: l.id, qty: lines[l.id].qty.trim(), unit_price: lines[l.id].price.trim() })) };
          const b = await act.run((k) => api.createBill(p.id, body, k), `bill-${p.id}-${JSON.stringify(body)}`);
          if (b) setDone(b);
        }}>
          <label>Supplier's invoice number<input value={ref} onChange={(e) => setRef(e.target.value)} maxLength={50} required /></label>
          <DateInput label="Bill date" value={billDate} onChange={setBillDate} required max={today} today={today} />
          <DateInput label="Due date (optional)" value={dueDate} onChange={setDueDate} min={billDate || undefined} today={billDate || today} />
          <p className="muted">Leave the due date empty: {terms} days after the bill date (the supplier's payment terms).</p>
          {dateProblem && <p className="field-error">{dateProblem}</p>}
          {open.map((l) => {
            const name = itemName(l.item_id), err = problem(l);
            const set = (k: "qty" | "price") => (e: ChangeEvent<HTMLInputElement>) => setLines({ ...lines, [l.id]: { ...lines[l.id], [k]: e.target.value } });
            return (
              <div className="row" key={l.id}>
                <b>{name}</b> <span className="muted">received {qty(l.received_qty)}, billed {qty(l.billed_qty)}, ordered at {inr(l.unit_price)}</span>
                <label>Quantity of {name}<input inputMode="decimal" value={lines[l.id].qty} onChange={set("qty")} aria-invalid={!!err} /></label>
                <label>Price per unit of {name} (₹)<input inputMode="decimal" value={lines[l.id].price} onChange={set("price")} aria-invalid={!!err} /></label>
                {err && <p className="field-error">{err}</p>}
              </div>
            );
          })}
          <p className="total">Bill total <b>{total ? inr(total) : "—"}</b></p>
          <ErrorBox error={act.error} />
          <button className="primary" disabled={act.busy || !ready}>Record bill</button>
        </form>
      )}
    </Page>
  );
}

/** The approvers' queue: held bills of every order, newest first. */
export function HeldBills() {
  const list = useLoad(api.heldBills, []), items = useLoad(api.items, []);
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  return (
    <Page title="Bills to approve">
      <ErrorBox error={list.error} />
      {list.loading && !list.data && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="muted">No bills are waiting for approval.</p>}
      {list.data?.map((b) => (
        <article className="entry" key={b.id}>
          <p><b>{b.number}</b> on <Link to={`/purchase/${b.po_id}`}>{b.po_number}</Link></p>
          <p>{b.vendor} · invoice {b.vendor_ref} of {day(b.bill_date)} · {inr(b.value)}</p>
          <HeldReasons bill={b} itemName={itemName} />
          <BillDecision bill={b} onDone={list.reload} />
        </article>
      ))}
    </Page>
  );
}
