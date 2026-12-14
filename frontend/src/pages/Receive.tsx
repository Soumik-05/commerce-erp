import { Link, useNavigate, useParams } from "react-router-dom";
import { useEffect, useState } from "react";
import { api } from "../api";
import { compare, isPositive, isZero, remaining } from "../decimal";
import { qty as shown } from "../format";
import { toId } from "../ids";
import { Badge, ErrorBox, Page, useAction, useLoad } from "../ui";

/** Stores home: orders that are waiting for goods. */
export function ReceiveList() {
  const approved = useLoad(() => api.listPOs("approved"), []);
  const partial = useLoad(() => api.listPOs("partially_received"), []);
  const vendors = useLoad(api.vendors, []);
  const rows = [...(partial.data ?? []), ...(approved.data ?? [])];
  return (
    <Page title="Receive goods" back="/">
      <ErrorBox error={approved.error ?? partial.error} />
      {(approved.loading || partial.loading) && <p>Loading…</p>}
      {!approved.loading && !partial.loading && rows.length === 0 && <p className="muted">Nothing is waiting to be received.</p>}
      <ul className="cards">
        {rows.map((p) => (
          <li key={p.id}><Link className="card big" to={`/receive/${p.id}`}>
            <b>{p.number}</b> <Badge status={p.status} />
            <span>{vendors.data?.find((v) => v.id === p.vendor_id)?.name}</span>
            <span>{p.lines.length} item line(s)</span>
          </Link></li>
        ))}
      </ul>
    </Page>
  );
}

/** Goods receipt: quantities are pre-filled with what is still due; the storekeeper only changes what differs. */
export function ReceiveForm() {
  const id = toId(useParams().id), nav = useNavigate();
  const po = useLoad(() => api.getPO(id), [id]);
  const items = useLoad(api.items, []), wh = useLoad(api.warehouses, []);
  const [qty, setQty] = useState<Record<number, string>>({}), [warehouse, setWarehouse] = useState("");
  const [done, setDone] = useState<string | null>(null);
  const act = useAction();
  useEffect(() => { if (wh.data?.length === 1) setWarehouse(String(wh.data[0].id)); }, [wh.data]);

  const p = po.data;
  if (!p) return <Page title="Receive goods" back="/receive"><ErrorBox error={po.error} />{po.loading && <p>Loading…</p>}</Page>;
  if (done) return (
    <Page title="Goods received" back="/receive">
      <p className="success" role="status">{done}</p>
      <Link className="primary button" to="/receive">Back to waiting orders</Link>
    </Page>
  );
  // What the storekeeper sees: their edit if any, otherwise what is still due (derived, so there is no empty first frame).
  const value = (l: (typeof p.lines)[number]) => qty[l.id] ?? remaining(l.qty, l.received_qty);
  const entries = p.lines.map((l) => ({ l, q: value(l).trim() })).filter((e) => e.q !== "" && !isZero(e.q));
  const bad = entries.some((e) => !isPositive(e.q, 4));
  const over = entries.some((e) => compare(e.q, remaining(e.l.qty, e.l.received_qty)) === 1);
  const ok = entries.length > 0 && !bad && !over && warehouse !== "";
  const confirm = async () => {
    const lines = entries.map((e) => ({ line_id: e.l.id, qty: e.q }));
    const key = `receive-${p.id}-${warehouse}-${JSON.stringify(lines)}`;  // same content => same idempotency key on retry
    const r = await act.run((k) => api.receivePO(p.id, toId(warehouse), lines, k), key);
    if (r) setDone(r.status === "received" ? `${r.number} is fully received.` : `${r.number} is partly received. The rest is still awaited.`);
  };
  void nav;
  return (
    <Page title={`Receive ${p.number}`} back="/receive">
      <p><Badge status={p.status} /></p>
      <label>Receiving into
        <select value={warehouse} onChange={(e) => setWarehouse(e.target.value)}>
          <option value="">Choose a warehouse…</option>
          {wh.data?.map((w) => <option key={w.id} value={w.id}>{w.code} — {w.name}</option>)}
        </select>
      </label>
      {p.lines.map((l) => {
        const rem = remaining(l.qty, l.received_qty), v = value(l).trim();
        const invalid = v !== "" && ((!isPositive(v, 4) && !isZero(v)) || compare(v, rem) === 1);
        return (
          <div className="receive-line" key={l.id}>
            <b>{items.data?.find((x) => x.id === l.item_id)?.name ?? `Item #${l.item_id}`}</b>
            <span className="muted">Ordered {shown(l.qty)} · Already received {shown(l.received_qty)} · Still due {shown(rem)}</span>
            <label>Received now
              <input inputMode="decimal" value={value(l)} aria-invalid={invalid}
                     onChange={(e) => setQty({ ...qty, [l.id]: e.target.value })} />
            </label>
            {invalid && <span className="field-error">Enter a number up to {rem}.</span>}
          </div>
        );
      })}
      <ErrorBox error={act.error} />
      <button className="primary big" disabled={!ok || act.busy} onClick={confirm}>{act.busy ? "Saving…" : "Confirm receipt"}</button>
      <p className="muted">Leave a line at 0 if nothing arrived for it.</p>
    </Page>
  );
}
