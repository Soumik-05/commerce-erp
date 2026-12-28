import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { compare, isPositive, isZero, minus, remaining } from "../decimal";
import { day } from "../dates";
import { inr, qty } from "../format";
import { stockShortage } from "../errors";
import { toId } from "../ids";
import { CycleBadge, ErrorBox, Page, StatusBadge, useAction, useLoad } from "../ui";
import { BillBadge, BillDecision, HeldReasons } from "./Bills";
import { SupplierPaymentBadge } from "./Ledgers";
import { POReturns } from "./VendorReturns";
import { useReversal, WHAT } from "../ReverseDialog";

export default function PODetail() {
  const id = toId(useParams().id);
  const { me, can } = useAuth();
  const po = useLoad(() => api.getPO(id), [id]), bills = useLoad(() => api.poBills(id), [id]);
  const returns = useLoad(() => api.poVendorReturns(id), [id]), receipts = useLoad(() => api.poReceipts(id), [id]);
  const items = useLoad(api.items, []), vendors = useLoad(api.vendors, []), wh = useLoad(api.warehouses, []);
  const act = useAction();
  const [reason, setReason] = useState(""), [mode, setMode] = useState<"reject" | "cancel" | null>(null), [amount, setAmount] = useState("");
  const p = po.data;
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  const refresh = () => { setMode(null); setReason(""); setAmount(""); po.reload(); bills.reload(); returns.reload(); receipts.reload(); };
  const rev = useReversal(refresh);
  const isOwn = p?.created_by === me?.id, admin = can("*");
  const nothingReceived = p?.lines.every((l) => isZero(l.received_qty));
  // what is kept (received less sent back) beyond what is billed (less what debit notes took back): to bill (roadmap 1.9)
  const kept = (l: { received_qty: string; returned_qty: string }) => remaining(l.received_qty, l.returned_qty ?? "0");
  const toBill = p?.lines.some((l) => compare(kept(l), remaining(l.billed_qty, l.debited_qty ?? "0")) === 1);
  const mayReturn = p?.lines.some((l) => isPositive(kept(l), 4));
  const due = p ? minus(minus(p.billed, p.debited ?? "0.00") ?? "0.00", p.paid) ?? "0.00" : "0.00", owing = compare(due, "0", 2) === 1;
  const debited = p && !isZero(p.debited ?? "0", 2), owedBack = p && !isZero(p.advanced ?? "0", 2);
  const receiving = p?.status === "partially_received" || p?.status === "received";

  if (!p) return <Page title="Purchase order"><ErrorBox error={po.error} />{po.loading && <p>Loading…</p>}</Page>;
  return (
    <Page title={p.number}>
      <p><CycleBadge cycle={p.cycle} /> {vendors.data?.find((v) => v.id === p.vendor_id)?.name}</p>
      <div className="table-wrap"><table>
        <thead><tr><th>Item</th><th className="num">Ordered</th><th className="num">Received</th><th className="num">Billed</th><th className="num">Sent back</th><th className="num">Price</th></tr></thead>
        <tbody>{p.lines.map((l) => <tr key={l.id}><td>{itemName(l.item_id)}</td><td className="num">{qty(l.qty)}</td><td className="num">{qty(l.received_qty)}</td>
          <td className="num">{qty(l.billed_qty)}</td><td className="num">{qty(l.returned_qty ?? "0")}</td><td className="num">{inr(l.unit_price)}</td></tr>)}</tbody>
      </table></div>
      <p className="total">Total <b>{inr(p.total)}</b> · Billed <b>{inr(p.billed)}</b>{debited && <> · Debit notes <b>{inr(p.debited)}</b></>}
        {" "}· Paid <b>{inr(p.paid)}</b>{owing && <> · Due <b>{inr(due)}</b></>}</p>
      {owedBack && <p className="muted">Debit notes took {inr(p.advanced)} more than this order owed: the supplier owes it back
        (<Link to="/reports/supplier-advances">supplier advances</Link>).</p>}
      <ErrorBox error={act.error} />

      {p.status === "draft" && can("purchase.approve") && (
        <div className="actions">
          {isOwn && !admin
            ? <p className="muted">You created this order, so another approver must approve it.</p>
            : <button className="primary" disabled={act.busy} onClick={async () => { if (await act.run((k) => api.approvePO(p.id, k), `approve-${p.id}`)) refresh(); }}>Approve</button>}
          <button disabled={act.busy} onClick={() => setMode("reject")}>Reject…</button>
        </div>
      )}
      {(p.status === "draft" || (p.status === "approved" && nothingReceived)) && can("purchase.write") && (isOwn || admin) && (
        <button disabled={act.busy} onClick={() => setMode("cancel")}>Cancel this order…</button>
      )}
      {mode && (
        <form className="inline" onSubmit={async (e) => {
          e.preventDefault();
          const call = mode === "reject" ? api.rejectPO : api.cancelPO;
          if (await act.run((k) => call(p.id, reason.trim(), k), `${mode}-${p.id}`)) refresh();
        }}>
          <label>Reason ({mode === "reject" ? "shown to the buyer" : "kept in the audit trail"})
            <textarea value={reason} onChange={(e) => setReason(e.target.value)} minLength={3} maxLength={500} required />
          </label>
          <button className="danger" disabled={act.busy || reason.trim().length < 3}>Confirm {mode}</button>
          <button type="button" onClick={() => setMode(null)}>Never mind</button>
        </form>
      )}

      {(p.status === "approved" || p.status === "partially_received") && can("purchase.receive") && (
        <Link className="primary button" to={`/receive/${p.id}`}>Receive goods</Link>
      )}

      {can("finance.write") && toBill && <p><Link className="button" to={`/purchase/${p.id}/bill`}>Enter supplier bill</Link></p>}
      {can("purchase.write") && mayReturn && <p><Link className="button" to={`/purchase/${p.id}/return`}>Return goods to the supplier</Link></p>}

      {receiving && (owing ? (can("finance.write") ? (
        <form className="inline" aria-label="Pay the supplier" onSubmit={async (e) => {
          e.preventDefault();
          if (await act.run((k) => api.payPO(p.id, amount.trim(), k), `pay-${p.id}-${amount.trim()}`)) refresh();
        }}>
          <label>Pay supplier (₹)<input inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} /></label>
          <button className="primary" disabled={act.busy || !isPositive(amount, 2)}>Record payment</button>
          <p className="muted">{inr(due)} is billed and not paid yet: you can pay up to that.</p>
          <p className="muted">It is recorded as a supplier payment applied to this order's oldest-due bills. To pay bills
            of several orders at once, record <Link to={`/supplier-payments/new?vendor=${p.vendor_id}`}>a supplier payment</Link>.</p>
        </form>
      ) : <p className="muted">{inr(due)} is billed and not paid yet. Accounts records the payment.</p>)
        : p.cycle === "paid" ? <p className="success" role="status">Fully paid</p>
        : isZero(p.billed, 2) ? <p className="muted">Nothing to pay yet: no supplier bill has been entered.</p>
        : <p className="muted">Everything billed so far is paid.</p>)}
      <ErrorBox error={receipts.error} />
      {receipts.data && receipts.data.length > 0 && <>
        <h2>Goods receipts</h2>
        <div className="table-wrap"><table aria-label="Goods receipts">
          <thead><tr><th>Receipt</th><th>Date</th><th>Into</th><th className="num">Value</th><th>Status</th><th></th></tr></thead>
          <tbody>{receipts.data.map((g) => (
            <tr key={g.id}><td className="nowrap">{g.number}</td><td className="nowrap">{day(g.posting_date)}</td>
              <td>{wh.data?.find((w) => w.id === g.warehouse_id)?.code ?? `#${g.warehouse_id}`}</td>
              <td className="num">{inr(g.value)}</td>
              <td>{g.status === "posted" ? <StatusBadge label="Posted" tone="done" /> : <StatusBadge label="Reversed" tone="refused" />}</td>
              <td>{g.can_reverse && <button className="small" disabled={rev.showing} aria-label={`Reverse ${g.number}`}
                onClick={() => rev.open({ title: `Reverse ${g.number}`, what: WHAT.goodsReceipt, keyName: `receipt-reverse-${g.id}`,
                                          confirm: "Reverse the goods receipt", send: (b, k) => api.reverseGoodsReceipt(p.id, g.id, b, k),
                                          describe: (e) => stockShortage(e, itemName) })}>
                Reverse…</button>}</td></tr>
          ))}</tbody>
        </table></div>
      </>}
      <ErrorBox error={returns.error} />
      {returns.data && <POReturns poId={p.id} returns={returns.data} warehouses={wh.data ?? []} itemName={itemName} onChange={refresh} />}
      <ErrorBox error={bills.error} />
      {bills.data && bills.data.length > 0 && <>
        <h2>Supplier bills</h2>
        <div className="table-wrap"><table aria-label="Supplier bills">
          <thead><tr><th>Bill</th><th>Supplier's invoice</th><th>Dated</th><th>Due</th><th className="num">Amount</th>
            <th className="num">Paid</th><th className="num">Open</th><th>Status</th><th>Payment</th><th></th></tr></thead>
          <tbody>{bills.data.map((b) => (
            <tr key={b.id}><td>{b.number}</td><td>{b.vendor_ref}</td><td>{day(b.bill_date)}</td><td>{day(b.due_date)}</td><td className="num">{inr(b.value)}</td>
              <td className="num">{b.paid != null ? inr(b.paid) : ""}</td><td className="num">{b.balance != null ? inr(b.balance) : ""}</td>
              <td><BillBadge status={b.status} /></td>
              <td>{b.payment_status && b.status === "posted" ? <SupplierPaymentBadge status={b.payment_status} /> : ""}</td>
              <td>{b.can_reverse && <button className="small" disabled={rev.showing} aria-label={`Reverse ${b.number}`}
                onClick={() => rev.open({ title: `Reverse ${b.number}`, what: WHAT.bill, keyName: `bill-reverse-${b.id}`,
                                          confirm: "Reverse the supplier bill", send: (x, k) => api.reverseBill(p.id, b.id, x, k) })}>
                Reverse…</button>}</td></tr>
          ))}</tbody>
        </table></div>
        {bills.data.filter((b) => b.status === "held").map((b) => (
          <div className="inline" key={b.id}>
            <p><b>{b.number}</b> is held for approval because:</p>
            <HeldReasons bill={b} po={p} itemName={itemName} />
            <BillDecision bill={b} onDone={refresh} />
          </div>
        ))}
      </>}
      {rev.dialog}
    </Page>
  );
}
