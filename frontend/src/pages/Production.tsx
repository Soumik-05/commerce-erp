import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { isPositive, isZero } from "../decimal";
import { inr, qty } from "../format";
import { materialShortage } from "../errors";
import { toId } from "../ids";
import { useReversal, WHAT } from "../ReverseDialog";
import type { MOStatus } from "../types";
import { ErrorBox, MO_STATUS_LABEL, MOBadge, Page, useAction, useLoad } from "../ui";

const useNames = () => {
  const items = useLoad(api.items, []), wh = useLoad(api.warehouses, []);
  return {
    items, wh,
    itemName: (id: number) => items.data?.find((x) => x.id === id)?.name ?? `Item #${id}`,
    whName: (id: number) => wh.data?.find((x) => x.id === id)?.name ?? `Warehouse #${id}`,
  };
};

/** Production orders, by status: what each makes, where, how many, and (once completed) its cost. */
export function MOList() {
  const [params, setParams] = useSearchParams();
  const status = params.get("status") ?? "";
  const { can } = useAuth();
  const list = useLoad(() => api.listMOs(status || undefined), [status]);
  const { itemName, whName } = useNames();
  return (
    <Page title="Production orders">
      <div className="chips" role="group" aria-label="Filter by status">
        {["", ...Object.keys(MO_STATUS_LABEL)].map((s) => (
          <button key={s} className={`chip ${s === status ? "on" : ""}`} aria-pressed={s === status} onClick={() => setParams(s ? { status: s } : {})}>
            {s ? MO_STATUS_LABEL[s as MOStatus] : "All"}
          </button>
        ))}
      </div>
      {can("production.write") && <Link className="primary button" to="/production/new">New production order</Link>}
      <ErrorBox error={list.error} />
      {list.loading && <p>Loading…</p>}
      {list.data?.length === 0 && (status
        ? <p className="empty">No production orders with this status. <button className="link" onClick={() => setParams({})}>Show all</button></p>
        : <p className="empty">No production orders yet.{can("production.write") && <> <Link to="/production/new">Plan the first one</Link>.</>}</p>)}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Production orders">
          <thead><tr><th>Order</th><th>Makes</th><th className="num">Quantity</th><th>Warehouse</th><th>Status</th><th className="num">Cost</th></tr></thead>
          <tbody>{list.data.map((o) => (
            <tr key={o.id}><td><Link to={`/production/${o.id}`}>{o.number}</Link></td><td>{itemName(o.item_id)}</td>
              <td className="num">{qty(o.qty)}</td><td>{whName(o.warehouse_id)}</td><td><MOBadge status={o.status} /></td>
              <td className="num">{o.status === "completed" ? inr(o.cost) : ""}</td></tr>
          ))}</tbody>
        </table></div>
      )}
    </Page>
  );
}

/** A new production order: a finished item (one with a bill of materials), the warehouse, and how many. */
export function NewMO() {
  const nav = useNavigate(), { can } = useAuth();
  const { items, wh } = useNames();
  const [item, setItem] = useState(""), [warehouse, setWarehouse] = useState(""), [qty, setQty] = useState("");
  const act = useAction();
  useEffect(() => { if (wh.data?.length === 1) setWarehouse(String(wh.data[0].id)); }, [wh.data]);
  const finished = items.data?.filter((i) => i.kind === "finished") ?? [];
  const valid = item !== "" && warehouse !== "" && isPositive(qty, 4);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!valid) return;
    const body = { item_id: toId(item), warehouse_id: toId(warehouse), qty: qty.trim() };
    const mo = await act.run((k) => api.createMO(body.item_id, body.warehouse_id, body.qty, k), `mo-new-${JSON.stringify(body)}`);
    if (mo) nav(`/production/${mo.id}`);
  };
  return (
    <Page title="New production order">
      <form onSubmit={submit}>
        <label>Make
          <select value={item} onChange={(e) => setItem(e.target.value)} required>
            <option value="">Choose…</option>
            {finished.map((i) => <option key={i.id} value={i.id}>{i.name}</option>)}
          </select>
        </label>
        {items.data && finished.length === 0 && <p className="empty">No finished items yet. {can("import.write")
          ? <>Add them with their bills of materials in <Link to="/import">Import from Excel</Link>.</>
          : "An administrator adds them, with a bill of materials."}</p>}
        <label>At warehouse
          <select value={warehouse} onChange={(e) => setWarehouse(e.target.value)} required>
            <option value="">Choose…</option>
            {wh.data?.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        </label>
        <label>Quantity<input inputMode="decimal" value={qty} onChange={(e) => setQty(e.target.value)} required /></label>
        <p className="muted">Materials are taken from this warehouse and the finished goods go into it.</p>
        <ErrorBox error={act.error} />
        <button className="primary" disabled={act.busy || !valid}>Create production order</button>
      </form>
    </Page>
  );
}

/** One order: what it needs against what is on hand (anyone who reads production), release and complete (who makes it). */
export function MODetail() {
  const id = toId(useParams().id);
  const { can } = useAuth();
  const writer = can("production.write");
  const mo = useLoad(() => api.getMO(id), [id]);
  const { itemName, whName } = useNames();
  const status = mo.data?.status;
  const needs = useLoad(() => (status && status !== "completed" ? api.moRequirements(id) : Promise.resolve(null)), [id, status]);
  const act = useAction();
  const o = mo.data;
  const rev = useReversal(() => { mo.reload(); needs.reload(); });
  const step = async (kind: "release" | "complete") => {
    const call = kind === "release" ? api.releaseMO : api.completeMO;
    if (await act.run((k) => call(id, k), `mo-${kind}-${id}`, (e) => materialShortage(e, itemName))) { mo.reload(); needs.reload(); }
  };

  if (!o) return <Page title="Production order"><ErrorBox error={mo.error} />{mo.loading && <p>Loading…</p>}</Page>;
  return (
    <Page title={o.number}>
      <p><MOBadge status={o.status} /></p>
      <dl className="figures">
        <dt>Makes</dt><dd>{itemName(o.item_id)}</dd>
        <dt>Quantity</dt><dd>{qty(o.qty)}</dd>
        <dt>Warehouse</dt><dd>{whName(o.warehouse_id)}</dd>
        {o.status === "completed" && <><dt>Cost</dt><dd>{inr(o.cost)}</dd></>}
      </dl>
      <ErrorBox error={act.error ?? needs.error} />
      {needs.data && (
        <div className="table-wrap"><table aria-label="Materials">
          <thead><tr><th>Material</th><th className="num">Needed</th><th className="num">On hand</th><th className="num">Available</th><th /></tr></thead>
          <tbody>{needs.data.map((r) => (
            <tr key={r.item_id}><td>{itemName(r.item_id)}</td><td className="num">{qty(r.required)}</td><td className="num">{qty(r.on_hand)}</td><td className="num">{qty(r.available)}</td>
              <td>{isZero(r.shortage) ? <span className="muted">Enough</span> : <span className="overdue">{qty(r.shortage)} short</span>}</td></tr>
          ))}</tbody>
        </table></div>
      )}
      {writer && (
        <div className="actions">
          {o.status === "draft" && <button className="primary" disabled={act.busy} onClick={() => step("release")}>Release</button>}
          {o.status === "released" && <button className="primary" disabled={act.busy} onClick={() => step("complete")}>Complete</button>}
        </div>
      )}
      {o.status === "released" && writer && <p className="muted">Completing takes the materials from stock at their average cost and puts the finished goods in at that cost.</p>}
      {o.can_reverse && !rev.showing && <p><button disabled={act.busy} onClick={() => rev.open({
        title: `Reverse the completion of ${o.number}`, what: WHAT.completion, keyName: `mo-complete-reverse-${o.id}`,
        confirm: "Reverse the completion", send: (b, k) => api.reverseCompletion(o.id, b, k) })}>Reverse the completion…</button></p>}
      {rev.dialog}
    </Page>
  );
}
