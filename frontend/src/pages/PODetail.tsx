import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { isPositive, isZero } from "../decimal";
import { toId } from "../ids";
import { Badge, ErrorBox, Page, useAction, useLoad } from "../ui";

export default function PODetail() {
  const id = toId(useParams().id);
  const { me, can } = useAuth();
  const po = useLoad(() => api.getPO(id), [id]);
  const items = useLoad(api.items, []), vendors = useLoad(api.vendors, []);
  const act = useAction();
  const [reason, setReason] = useState(""), [mode, setMode] = useState<"reject" | "cancel" | null>(null), [amount, setAmount] = useState("");
  const p = po.data;
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  const refresh = () => { setMode(null); setReason(""); setAmount(""); po.reload(); };
  const isOwn = p?.created_by === me?.id, admin = can("*");
  const nothingReceived = p?.lines.every((l) => isZero(l.received_qty));

  if (!p) return <Page title="Purchase order" back="/purchase"><ErrorBox error={po.error} />{po.loading && <p>Loading…</p>}</Page>;
  return (
    <Page title={p.number} back="/purchase">
      <p><Badge status={p.status} /> {vendors.data?.find((v) => v.id === p.vendor_id)?.name}</p>
      <table>
        <thead><tr><th>Item</th><th>Ordered</th><th>Received</th><th>Billed</th><th>Price</th></tr></thead>
        <tbody>{p.lines.map((l) => <tr key={l.id}><td>{itemName(l.item_id)}</td><td>{l.qty}</td><td>{l.received_qty}</td><td>{l.billed_qty}</td><td>₹ {l.unit_price}</td></tr>)}</tbody>
      </table>
      <p className="total">Total <b>₹ {p.total}</b> · Billed <b>₹ {p.billed}</b> · Paid <b>₹ {p.paid}</b></p>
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

      {(p.status === "partially_received" || p.status === "received") && can("finance.write") && (
        <form className="inline" onSubmit={async (e) => {
          e.preventDefault();
          if (await act.run((k) => api.payPO(p.id, amount.trim(), k), `pay-${p.id}-${amount.trim()}`)) refresh();
        }}>
          <label>Pay supplier (₹)<input inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} /></label>
          <button className="primary" disabled={act.busy || !isPositive(amount, 2)}>Record payment</button>
          <p className="muted">You can pay up to what the supplier has billed and is not paid yet.</p>
        </form>
      )}
    </Page>
  );
}
