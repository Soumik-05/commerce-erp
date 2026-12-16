import { Link, useParams } from "react-router-dom";
import { useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { compare, isPositive, isZero, plain } from "../decimal";
import { stockShortage } from "../errors";
import { qty as shown } from "../format";
import { toId } from "../ids";
import type { SO, SOLine } from "../types";
import { ErrorBox, Page, SOBadge, useAction, useLoad } from "../ui";

/** Orders with something to ship (roadmap 1.3): partly shipped first, then confirmed ones. */
export function ShipList() {
  const confirmed = useLoad(() => api.listSOs("confirmed"), []);
  const partial = useLoad(() => api.listSOs("partially_shipped"), []);
  const customers = useLoad(api.customers, []);
  const rows = [...(partial.data ?? []), ...(confirmed.data ?? [])];
  const loading = confirmed.loading || partial.loading;
  return (
    <Page title="Ship orders">
      <ErrorBox error={confirmed.error ?? partial.error} />
      {loading && <p>Loading…</p>}
      {!loading && rows.length === 0 && <p className="empty">No order is waiting to be shipped.</p>}
      <ul className="cards">
        {rows.map((o) => (
          <li key={o.id}><Link className="card big" to={`/sales/${o.id}/ship`}>
            <b>{o.number}</b> <SOBadge status={o.status} />
            <span>{customers.data?.find((c) => c.id === o.customer_id)?.name}</span>
            <span>{o.lines.filter((l) => !isZero(l.to_ship)).length} line(s) to ship</span>
          </Link></li>
        ))}
      </ul>
    </Page>
  );
}

const SHIPPABLE: SO["status"][] = ["confirmed", "partially_shipped"];

/** A shipment of an order: each line pre-filled with what is still to ship (from the API); the person only changes
 *  what differs. It ships from the warehouse the order's stock is reserved at, the order's. */
export function ShipForm() {
  const id = toId(useParams().id);
  const { can } = useAuth();
  const so = useLoad(() => api.getSO(id), [id]);
  const items = useLoad(api.items, []), wh = useLoad(api.warehouses, []);
  const [qty, setQty] = useState<Record<number, string>>({});
  const [done, setDone] = useState<string | null>(null);
  const act = useAction();
  const s = so.data;
  if (!s) return <Page title="Ship order"><ErrorBox error={so.error} />{so.loading && <p>Loading…</p>}</Page>;
  const trail = [{ label: s.number, to: `/sales/${s.id}` }];
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  if (done) return (
    <Page title={`Shipped from ${s.number}`} trail={trail}>
      <p className="success" role="status">{done}</p>
      <Link className="primary button" to="/ship">Back to orders to ship</Link> <Link to={`/sales/${s.id}`}>Open {s.number}</Link>
    </Page>
  );
  const warehouse = wh.data?.find((w) => w.id === s.warehouse_id);
  if (!SHIPPABLE.includes(s.status) || !can("sales.write")) return (
    <Page title={`Ship ${s.number}`} trail={trail}>
      <p><SOBadge status={s.status} /></p>
      <p className="muted">{!can("sales.write") ? "The sales team ships orders."
        : s.status === "draft" ? "Confirm this order before shipping it." : "Nothing is left to ship on this order."}</p>
      <Link to={`/sales/${s.id}`}>Open {s.number}</Link>
    </Page>
  );
  const open = s.lines.filter((l) => !isZero(l.to_ship));
  // What the person sees: their edit if any, otherwise what is still to ship (so there is no empty first frame).
  const value = (l: SOLine) => qty[l.id] ?? plain(l.to_ship);
  const entries = open.map((l) => ({ l, q: value(l).trim() })).filter((e) => e.q !== "" && !isZero(e.q));
  const bad = entries.some((e) => !isPositive(e.q, 4));
  const over = entries.some((e) => compare(e.q, e.l.to_ship) === 1);
  const ok = entries.length > 0 && !bad && !over;
  const ship = async () => {
    const lines = entries.map((e) => ({ line_id: e.l.id, qty: e.q }));
    const key = `ship-${s.id}-${JSON.stringify(lines)}`;   // same content => same idempotency key on retry
    const r = await act.run((k) => api.createShipment(s.id, lines, k), key, (e) => stockShortage(e, itemName));
    if (r) setDone(r.order.status === "shipped" ? `${r.number} posted: ${s.number} is fully shipped.`
                                                : `${r.number} posted: ${s.number} is partly shipped, the rest is still to ship.`);
  };
  return (
    <Page title={`Ship ${s.number}`} trail={trail}>
      <p><SOBadge status={s.status} />{warehouse && <span className="muted"> · ships from {warehouse.code} — {warehouse.name}</span>}</p>
      {s.lines.map((l) => {
        const v = value(l).trim(), left = !isZero(l.to_ship);
        const invalid = left && v !== "" && ((!isPositive(v, 4) && !isZero(v)) || compare(v, l.to_ship) === 1);
        return (
          <div className="receive-line" key={l.id}>
            <b>{itemName(l.item_id)}</b>
            <span className="muted">Ordered {shown(l.qty)} · Already shipped {shown(l.shipped_qty)} · To ship {shown(l.to_ship)}</span>
            {left ? <>
              <label>Ship now
                <input inputMode="decimal" value={value(l)} aria-invalid={invalid}
                       onChange={(e) => setQty({ ...qty, [l.id]: e.target.value })} />
              </label>
              {invalid && <span className="field-error">Enter a number up to {plain(l.to_ship)}.</span>}
            </> : <span>Fully shipped.</span>}
          </div>
        );
      })}
      <ErrorBox error={act.error} />
      <button className="primary big" disabled={!ok || act.busy} onClick={ship}>{act.busy ? "Saving…" : "Ship"}</button>
      <p className="muted">Leave a line at 0 to ship it later. What is not shipped now stays reserved for this order.</p>
    </Page>
  );
}
