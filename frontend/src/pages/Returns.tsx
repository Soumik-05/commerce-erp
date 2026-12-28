import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { DateInput } from "../DateInput";
import { day } from "../dates";
import { compare, isPositive, isZero, plain, remaining } from "../decimal";
import { inr, qty as shown } from "../format";
import { rate } from "../gst";
import { toId } from "../ids";
import type { CreditNote, GstState, InvoiceParty, SalesReturn } from "../types";
import { ErrorBox, Page, StatusBadge, useAction, useLoad } from "../ui";

export const ReturnBadge = ({ status }: { status: SalesReturn["status"] }) =>
  status === "posted" ? <StatusBadge label="Posted" tone="done" /> : <StatusBadge label="Reversed" tone="refused" />;

/** Goods back from a customer against one invoiced shipment (roadmap 1.7): per line, up to what it shipped less earlier
 *  returns (from the API); into the shipment's warehouse by default, or another of the company's, such as a returns
 *  quarantine whose stock is not for sale (packaged food that cannot be resold). Each line starts at 0: the person
 *  enters what came back. */
export function ReturnForm() {
  const id = toId(useParams().id), shipmentId = toId(useParams().shipment);
  const { can } = useAuth();
  const so = useLoad(() => api.getSO(id), [id]);
  const shipments = useLoad(() => api.soShipments(id), [id]);
  const items = useLoad(api.items, []), wh = useLoad(api.warehouses, []);
  const periods = useLoad(api.periods, []);
  const [qty, setQty] = useState<Record<number, string>>({});
  const [warehouse, setWarehouse] = useState<number | null>(null);
  const [reason, setReason] = useState(""), [date, setDate] = useState<string | null>("");
  const [done, setDone] = useState<SalesReturn | null>(null);
  const act = useAction();
  const s = so.data, sh = shipments.data?.find((x) => x.id === shipmentId);
  if (!s || !sh) return <Page title="Return goods"><ErrorBox error={so.error ?? shipments.error} />
    {(so.loading || shipments.loading) && <p>Loading…</p>}
    {s && shipments.data && !sh && <p className="muted">This shipment is not on {s.number}.</p>}</Page>;
  const trail = [{ label: s.number, to: `/sales/${s.id}` }];
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  if (done) return (
    <Page title={`Returned to ${s.number}`} trail={trail}>
      <p className="success" role="status">{done.number} posted: the goods are back in stock at {inr(done.value)}.
        {" "}Issue its credit note from the order.</p>
      <Link className="primary button" to={`/sales/${s.id}`}>Open {s.number}</Link>
    </Page>
  );
  if (!can("sales.write") || sh.status !== "posted" || !sh.invoice_id) return (
    <Page title={`Return goods of ${sh.number}`} trail={trail}>
      <p className="muted">{!can("sales.write") ? "The sales team records returns."
        : sh.status !== "posted" ? "This shipment is reversed: nothing came back from it."
        : "This shipment is not invoiced yet: reverse it instead of returning its goods."}</p>
      <Link to={`/sales/${s.id}`}>Open {s.number}</Link>
    </Page>
  );
  const into = warehouse ?? sh.warehouse_id;
  const target = wh.data?.find((w) => w.id === into);
  const returnable = (l: typeof sh.lines[number]) => remaining(l.qty, l.returned_qty ?? "0");
  const entries = sh.lines.map((l) => ({ l, q: (qty[l.id] ?? "").trim() })).filter((e) => e.q !== "" && !isZero(e.q));
  const bad = entries.some((e) => !isPositive(e.q, 4) || compare(e.q, returnable(e.l)) === 1);
  const ok = entries.length > 0 && !bad && reason.trim().length >= 3 && date !== null;
  const submit = async () => {
    const lines = entries.map((e) => ({ line_id: e.l.id, qty: e.q }));
    const body = { lines, reason: reason.trim(), ...(into !== sh.warehouse_id ? { warehouse_id: into } : {}),
                   ...(date ? { posting_date: date } : {}) };
    const r = await act.run((k) => api.createReturn(s.id, sh.id, body, k), `return-${sh.id}-${JSON.stringify(body)}`);
    if (r) setDone(r);
  };
  return (
    <Page title={`Return goods of ${sh.number}`} trail={trail}>
      <p className="muted">Shipped {day(sh.posting_date)} · invoice {sh.invoice_number}</p>
      {sh.lines.map((l) => {
        const left = returnable(l), v = (qty[l.id] ?? "").trim();
        const invalid = v !== "" && ((!isPositive(v, 4) && !isZero(v)) || compare(v, left) === 1);
        return (
          <div className="receive-line" key={l.id}>
            <b>{itemName(l.item_id)}</b>
            <span className="muted">Shipped {shown(l.qty)} · Already returned {shown(l.returned_qty ?? "0")} · Can come back {shown(left)}</span>
            {isPositive(left, 4) ? <>
              <label>Came back
                <input inputMode="decimal" value={qty[l.id] ?? ""} aria-invalid={invalid} placeholder="0"
                       onChange={(e) => setQty({ ...qty, [l.id]: e.target.value })} />
              </label>
              {invalid && <span className="field-error">Enter a number up to {plain(left)}.</span>}
            </> : <span>All of it came back.</span>}
          </div>
        );
      })}
      <div className="form">
        <label>Into warehouse
          <select value={into} onChange={(e) => setWarehouse(toId(e.target.value))}>
            {wh.data?.map((w) => <option key={w.id} value={w.id}>{w.code} — {w.name}{w.id === sh.warehouse_id ? " (shipped from)" : ""}{w.sellable ? "" : " (not for sale)"}</option>)}
          </select>
        </label>
        {target && !target.sellable && <p className="muted">Stock in {target.code} is not for sale: no order takes it from there.</p>}
        <label>Reason (kept on the return and its credit note)
          <textarea value={reason} onChange={(e) => setReason(e.target.value)} minLength={3} maxLength={200} required />
        </label>
        <DateInput label="Date received back (optional)" value={date} onChange={setDate} max={periods.data?.today}
                   today={periods.data?.today} />
      </div>
      <ErrorBox error={act.error} />
      <button className="primary big" disabled={!ok || act.busy} onClick={submit}>{act.busy ? "Saving…" : "Record the return"}</button>
      <p className="muted">The goods come back at the cost they left with. The customer's credit note is issued next, from the order.</p>
    </Page>
  );
}

/** The order's returns (roadmap 1.7): each with its credit note, or a button to issue it (sales), or to reverse a
 *  return keyed by mistake (accounts, never one's own, and never once its credit note exists). */
export function OrderReturns({ soId, returns, warehouses, itemName, onChange }: {
  soId: number; returns: SalesReturn[]; warehouses: { id: number; code: string }[]; itemName: (id: number) => string;
  onChange: () => void;
}) {
  const { can } = useAuth();
  const act = useAction();
  const [reversing, setReversing] = useState<number | null>(null), [why, setWhy] = useState("");
  if (!returns.length) return null;
  const issue = async (r: SalesReturn) => {
    if (await act.run((k) => api.issueCreditNote(soId, r.id, k), `credit-note-${r.id}`)) onChange();
  };
  const reverse = async (r: SalesReturn) => {
    if (await act.run((k) => api.reverseReturn(soId, r.id, why.trim(), k), `return-reverse-${r.id}`)) {
      setReversing(null); setWhy(""); onChange();
    }
  };
  return (<>
    <h2>Returns</h2>
    <ErrorBox error={act.error} />
    <div className="table-wrap"><table aria-label="Returns">
      <thead><tr><th>Return</th><th>Date</th><th>Into</th><th>Items</th><th className="num">Value</th><th>Status</th><th>Credit note</th></tr></thead>
      <tbody>{returns.map((r) => (
        <tr key={r.id}><td className="nowrap">{r.number}</td><td className="nowrap">{day(r.posting_date)}</td>
          <td>{warehouses.find((w) => w.id === r.warehouse_id)?.code ?? `#${r.warehouse_id}`}</td>
          <td>{r.lines.map((l) => `${itemName(l.item_id)} ${shown(l.qty)}`).join(", ")}</td>
          <td className="num">{inr(r.value)}</td><td><ReturnBadge status={r.status} /></td>
          <td className="nowrap">{r.credit_note_id ? <Link to={`/credit-notes/${r.credit_note_id}`}>{r.credit_note_number}</Link>
            : r.status === "posted" && <>
              {can("sales.write") && <button className="small primary" disabled={act.busy} aria-label={`Credit note for ${r.number}`}
                                             onClick={() => issue(r)}>Credit note</button>}
              {" "}{can("posting.reverse") && reversing !== r.id &&
                <button className="small" disabled={act.busy} aria-label={`Reverse ${r.number}`} onClick={() => setReversing(r.id)}>Reverse…</button>}
            </>}</td></tr>
      ))}</tbody>
    </table></div>
    {reversing !== null && (
      <form className="inline" aria-label="Reverse the return" onSubmit={(e) => {
        e.preventDefault(); const r = returns.find((x) => x.id === reversing); if (r) void reverse(r);
      }}>
        <p>The goods leave the warehouse again at the value they came back with.</p>
        <label>Reason (kept in the audit trail)
          <textarea value={why} onChange={(e) => setWhy(e.target.value)} minLength={3} maxLength={500} required />
        </label>
        <button className="danger" disabled={act.busy || why.trim().length < 3}>Reverse the return</button>
        <button type="button" onClick={() => setReversing(null)}>Never mind</button>
      </form>
    )}
  </>);
}

/** The company's credit notes, newest first (roadmap 1.7). */
export function CreditNoteList() {
  const list = useLoad(() => api.listCreditNotes(), []);
  return (
    <Page title="Credit notes">
      <ErrorBox error={list.error} />
      {list.loading && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="empty">No credit notes yet. A return's credit note is issued from its sales order.</p>}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Credit notes">
          <thead><tr><th>Credit note</th><th>Date</th><th>Invoice</th><th>Order</th><th>Customer</th><th className="num">Total</th></tr></thead>
          <tbody>{list.data.map((n) => (
            <tr key={n.id}><td className="nowrap"><Link to={`/credit-notes/${n.id}`}>{n.number}</Link></td>
              <td className="nowrap">{day(n.note_date)}</td>
              <td className="nowrap"><Link to={`/invoices/${n.invoice_id}`}>{n.invoice_number ?? `#${n.invoice_id}`}</Link></td>
              <td className="nowrap"><Link to={`/sales/${n.so_id}`}>{n.so_number ?? `#${n.so_id}`}</Link></td>
              <td>{n.buyer.name}</td><td className="num">{inr(n.total)}</td></tr>
          ))}</tbody>
        </table></div>
      )}
      {list.data?.length === 200 && <p className="muted">The latest 200 are shown.</p>}
    </Page>
  );
}

const stateName = (states: GstState[] | null, code: string | null | undefined) => {
  if (!code) return null;
  const name = states?.find((s) => s.code === code)?.name;
  return name ? `${name} (${code})` : code;
};

function Party({ title, party, states }: { title: string; party: InvoiceParty; states: GstState[] | null }) {
  return (
    <div className="party">
      <h2>{title}</h2>
      <p><b>{party.name}</b></p>
      {party.address ? <p className="address">{party.address}</p> : <p className="warning">Address missing</p>}
      <p>GSTIN: {party.gstin ?? "Unregistered (consumer)"}</p>
      {party.state && <p>State: {stateName(states, party.state)}</p>}
    </div>
  );
}

/** A printable credit note (roadmap 1.7, CGST rules 53): number and date, the original invoice's number and date,
 *  seller and buyer as on it, place of supply, the reason, the lines with HSN, rate and the GST split. */
export function CreditNotePrint() {
  const id = toId(useParams().id);
  const note = useLoad(() => api.getCreditNote(id), [id]);
  const states = useLoad(api.gstStates, []);
  const n: CreditNote | null = note.data;
  if (!n) return <Page title="Credit note"><ErrorBox error={note.error} />{note.loading && <p>Loading…</p>}</Page>;
  const flat = n.tax_mode === "flat", intra = n.supply === "intra";
  const taxHeads = flat ? ["GST"] : intra ? ["CGST", "SGST"] : ["IGST"];
  return (
    <Page title={n.number}>
      <div className="actions no-print">
        <button className="primary" onClick={() => window.print()}>Print</button>
        <Link className="button" to={`/invoices/${n.invoice_id}`}>Open {n.invoice_number ?? "the invoice"}</Link>
        <Link className="button" to={`/sales/${n.so_id}`}>Open {n.so_number ?? "the order"}</Link>
      </div>
      <article className="invoice" aria-label="Credit note">
        <header className="invoice-head">
          <h2 className="invoice-title">Credit note</h2>
          <dl className="invoice-facts">
            <dt>Credit note number</dt><dd>{n.number}</dd>
            <dt>Date</dt><dd>{day(n.note_date)}</dd>
            <dt>Against invoice</dt><dd>{n.invoice_number}{n.invoice_date ? ` of ${day(n.invoice_date)}` : ""}</dd>
            <dt>Place of supply</dt><dd>{stateName(states.data, n.place_of_supply) ?? "—"}</dd>
            <dt>Reason</dt><dd>{n.reason}</dd>
          </dl>
        </header>
        <div className="parties">
          <Party title="Seller" party={n.seller} states={states.data} />
          <Party title="Customer" party={n.buyer} states={states.data} />
        </div>
        <div className="table-wrap"><table aria-label="Credit note lines">
          <thead><tr><th>#</th><th>Description</th><th>HSN</th><th className="num">Qty</th><th>Unit</th><th className="num">Rate</th>
            <th className="num">Taxable value</th>{!flat && <th className="num">GST rate</th>}
            {taxHeads.map((h) => <th key={h} className="num">{h}</th>)}<th className="num">Total</th></tr></thead>
          <tbody>{n.lines.map((l, i) => (
            <tr key={l.id}><td>{i + 1}</td><td>{l.description}</td><td>{l.hsn_code ?? ""}</td><td className="num">{shown(l.qty)}</td>
              <td>{l.uom}</td><td className="num">{inr(l.unit_price)}</td><td className="num">{inr(l.taxable_value)}</td>
              {!flat && <td className="num">{rate(l.gst_rate ?? "0")}</td>}
              {flat ? <td className="num">{inr(l.tax)}</td> : intra
                ? <><td className="num">{inr(l.cgst ?? "0")}</td><td className="num">{inr(l.sgst ?? "0")}</td></>
                : <td className="num">{inr(l.igst ?? "0")}</td>}
              <td className="num">{inr(l.total)}</td></tr>
          ))}</tbody>
          <tfoot><tr><th colSpan={6}>Total</th><th className="num">{inr(n.net_total)}</th>{!flat && <th></th>}
            {flat ? <th className="num">{inr(n.tax_total)}</th> : intra
              ? <><th className="num">{inr(n.cgst_total)}</th><th className="num">{inr(n.sgst_total)}</th></>
              : <th className="num">{inr(n.igst_total)}</th>}
            <th className="num">{inr(n.total)}</th></tr></tfoot>
        </table></div>
        <dl className="invoice-totals" aria-label="Totals">
          <dt>Taxable value</dt><dd className="num">{inr(n.net_total)}</dd>
          {flat ? <><dt>GST</dt><dd className="num">{inr(n.tax_total)}</dd></> : intra
            ? <><dt>CGST</dt><dd className="num">{inr(n.cgst_total)}</dd><dt>SGST</dt><dd className="num">{inr(n.sgst_total)}</dd></>
            : <><dt>IGST</dt><dd className="num">{inr(n.igst_total)}</dd></>}
          <dt>Credit note total</dt><dd className="num"><b>{inr(n.total)}</b></dd>
        </dl>
        <footer className="signatory">
          <p>For {n.seller.name}</p>
          <p className="sign-line">Authorised signatory</p>
        </footer>
      </article>
    </Page>
  );
}
