import { Fragment, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { DateInput } from "../DateInput";
import { day } from "../dates";
import { compare, isPositive, isZero, plain, remaining } from "../decimal";
import { stockShortage } from "../errors";
import { inr, qty as shown } from "../format";
import { rate } from "../gst";
import { toId } from "../ids";
import type { DebitNote, GstState, NoteParty, VendorReturn } from "../types";
import { ErrorBox, Page, StatusBadge, useAction, useLoad } from "../ui";
import { AccountCheck } from "./Ledgers";

export const VendorReturnBadge = ({ status }: { status: VendorReturn["status"] }) =>
  status === "posted" ? <StatusBadge label="Posted" tone="done" /> : <StatusBadge label="Reversed" tone="refused" />;

/** Goods sent back to the supplier against the PO's goods receipts (roadmap 1.9): per receipt line, up to what it
 *  brought in less earlier returns (from the API), out of the receipts' warehouse or another of the company's (a returns
 *  quarantine). Each line starts empty: the person enters what goes back. What is billed already gets a debit note. */
export function VendorReturnForm() {
  const id = toId(useParams().id);
  const { can } = useAuth();
  const po = useLoad(() => api.getPO(id), [id]), receipts = useLoad(() => api.poReceipts(id), [id]);
  const items = useLoad(api.items, []), wh = useLoad(api.warehouses, []), periods = useLoad(api.periods, []);
  const [qty, setQty] = useState<Record<number, string>>({});
  const [warehouse, setWarehouse] = useState<number | null>(null);
  const [reason, setReason] = useState(""), [date, setDate] = useState<string | null>("");
  const [done, setDone] = useState<VendorReturn | null>(null);
  const act = useAction();
  const p = po.data, all = receipts.data;
  if (!p || !all) return <Page title="Return goods to the supplier"><ErrorBox error={po.error ?? receipts.error} />
    {(po.loading || receipts.loading) && <p>Loading…</p>}</Page>;
  const trail = [{ label: p.number, to: `/purchase/${p.id}` }];
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  if (done) {
    const n = done.debit_note;
    return (
      <Page title={`Returned to the supplier of ${p.number}`} trail={trail}>
        <p className="success" role="status">{done.number} posted: goods worth {inr(done.value)} left stock.
          {n && <>{" "}Debit note {n.number} takes {inr(n.total)} off what is owed to the supplier.</>}</p>
        {n?.gst_note && <p className="warning">{n.gst_note}.</p>}
        {n && !isZero(n.advance_amount, 2) &&
          <p className="muted">{inr(n.advance_amount)} of it is more than this order still owes: the supplier owes it back.</p>}
        <div className="actions">
          {n && <Link className="primary button" to={`/debit-notes/${n.id}`}>Open {n.number}</Link>}
          <Link className={n ? "button" : "primary button"} to={`/purchase/${p.id}`}>Open {p.number}</Link>
        </div>
      </Page>
    );
  }
  const posted = all.filter((g) => g.status === "posted");
  const open = posted.filter((g) => !g.payable_at_receipt), early = posted.filter((g) => g.payable_at_receipt);
  if (!can("purchase.write") || open.length === 0) return (
    <Page title={`Return goods of ${p.number}`} trail={trail}>
      <p className="muted">{!can("purchase.write") ? "The purchasing team records returns to suppliers."
        : early.length ? "These goods were received before supplier bills were recorded: reverse the receipt instead of returning them."
        : "Nothing has been received on this order, so nothing can go back."}</p>
      <Link to={`/purchase/${p.id}`}>Open {p.number}</Link>
    </Page>
  );
  const lines = open.flatMap((g) => g.lines.map((l) => ({ g, l, left: remaining(l.qty, l.returned_qty ?? "0") })));
  const entries = lines.map((e) => ({ ...e, q: (qty[e.l.id] ?? "").trim() })).filter((e) => e.q !== "" && !isZero(e.q));
  const bad = entries.some((e) => !isPositive(e.q, 4) || compare(e.q, e.left) === 1);
  const from = warehouse ?? entries[0]?.g.warehouse_id ?? open[0].warehouse_id;
  const source = wh.data?.find((w) => w.id === from);
  const ok = entries.length > 0 && !bad && reason.trim().length >= 3 && date !== null;
  const submit = async () => {
    const body = { lines: entries.map((e) => ({ receipt_line_id: e.l.id, qty: e.q })), reason: reason.trim(),
                   warehouse_id: from, ...(date ? { posting_date: date } : {}) };
    const r = await act.run((k) => api.createVendorReturn(p.id, body, k), `vendor-return-${p.id}-${JSON.stringify(body)}`,
                            (e) => stockShortage(e, itemName));
    if (r) setDone(r);
  };
  return (
    <Page title={`Return goods of ${p.number}`} trail={trail}>
      {open.map((g) => (
        <section key={g.id}>
          <h2>{g.number} <span className="muted">received {day(g.posting_date)} at {wh.data?.find((w) => w.id === g.warehouse_id)?.code ?? `#${g.warehouse_id}`}</span></h2>
          {g.lines.map((l) => {
            const left = remaining(l.qty, l.returned_qty ?? "0"), v = (qty[l.id] ?? "").trim();
            const invalid = v !== "" && ((!isPositive(v, 4) && !isZero(v)) || compare(v, left) === 1);
            return (
              <div className="receive-line" key={l.id}>
                <b>{itemName(l.item_id)}</b>
                <span className="muted">Received {shown(l.qty)} · Already sent back {shown(l.returned_qty ?? "0")} · Can go back {shown(left)}</span>
                {isPositive(left, 4) ? <>
                  <label>Send back
                    <input inputMode="decimal" value={qty[l.id] ?? ""} aria-invalid={invalid} placeholder="0"
                           onChange={(e) => setQty({ ...qty, [l.id]: e.target.value })} />
                  </label>
                  {invalid && <span className="field-error">Enter a number up to {plain(left)}.</span>}
                </> : <span>All of it went back.</span>}
              </div>
            );
          })}
        </section>
      ))}
      {early.length > 0 && <p className="muted">{early.map((g) => g.number).join(", ")} {early.length === 1 ? "was" : "were"} received
        before supplier bills were recorded: reverse {early.length === 1 ? "it" : "them"} instead.</p>}
      <div className="form">
        <label>From warehouse
          <select value={from} onChange={(e) => setWarehouse(toId(e.target.value))}>
            {wh.data?.map((w) => <option key={w.id} value={w.id}>{w.code} — {w.name}{w.sellable ? "" : " (not for sale)"}</option>)}
          </select>
        </label>
        {source && <p className="muted">The goods leave {source.code} at its average cost.</p>}
        <label>Reason (kept on the return and its debit note)
          <textarea value={reason} onChange={(e) => setReason(e.target.value)} minLength={3} maxLength={200} required />
        </label>
        <DateInput label="Date sent back (optional)" value={date} onChange={setDate} max={periods.data?.today}
                   today={periods.data?.today} />
      </div>
      <ErrorBox error={act.error} />
      <button className="primary big" disabled={!ok || act.busy} onClick={submit}>{act.busy ? "Saving…" : "Record the return"}</button>
      <p className="muted">What is not billed yet comes off goods received, not billed. What is billed gets a debit note at the
        bill's price with its GST, taken off what is owed to the supplier.</p>
    </Page>
  );
}

/** The PO's returns to the supplier (roadmap 1.9), each with its debit note; one without a debit note may be reversed
 *  by whoever may reverse postings (never their own unless admin: the server decides, the button only follows it). */
export function POReturns({ poId, returns, warehouses, itemName, onChange }: {
  poId: number; returns: VendorReturn[]; warehouses: { id: number; code: string }[]; itemName: (id: number) => string;
  onChange: () => void;
}) {
  const { me, can } = useAuth();
  const act = useAction();
  const [reversing, setReversing] = useState<number | null>(null), [why, setWhy] = useState("");
  if (!returns.length) return null;
  const mayReverse = (r: VendorReturn) => r.status === "posted" && !r.debit_note && can("posting.reverse")
    && (r.created_by !== me?.id || can("*"));
  const reverse = async (r: VendorReturn) => {
    if (await act.run((k) => api.reverseVendorReturn(poId, r.id, why.trim(), k), `vendor-return-reverse-${r.id}`,
                      (e) => stockShortage(e, itemName))) {
      setReversing(null); setWhy(""); onChange();
    }
  };
  return (<>
    <h2>Returns to the supplier</h2>
    <ErrorBox error={act.error} />
    <div className="table-wrap"><table aria-label="Returns to the supplier">
      <thead><tr><th>Return</th><th>Date</th><th>From</th><th>Items</th><th className="num">Value</th><th>Status</th><th>Debit note</th></tr></thead>
      <tbody>{returns.map((r) => (
        <tr key={r.id}><td className="nowrap">{r.number}</td><td className="nowrap">{day(r.posting_date)}</td>
          <td>{warehouses.find((w) => w.id === r.warehouse_id)?.code ?? `#${r.warehouse_id}`}</td>
          <td>{r.lines.map((l) => `${itemName(l.item_id)} ${shown(l.qty)}`).join(", ")}</td>
          <td className="num">{inr(r.value)}</td><td><VendorReturnBadge status={r.status} /></td>
          <td className="nowrap">{r.debit_note ? <Link to={`/debit-notes/${r.debit_note.id}`}>{r.debit_note.number}</Link>
            : mayReverse(r) && reversing !== r.id ? <button className="small" disabled={act.busy} aria-label={`Reverse ${r.number}`}
                                                           onClick={() => setReversing(r.id)}>Reverse…</button>
            : r.status === "posted" && <span className="muted">Not billed</span>}</td></tr>
      ))}</tbody>
    </table></div>
    {reversing !== null && (
      <form className="inline" aria-label="Reverse the return" onSubmit={(e) => {
        e.preventDefault(); const r = returns.find((x) => x.id === reversing); if (r) void reverse(r);
      }}>
        <p>The goods come back into the warehouse at the value they left with, and are waiting for their bill again.</p>
        <label>Reason (kept in the audit trail)
          <textarea value={why} onChange={(e) => setWhy(e.target.value)} minLength={3} maxLength={500} required />
        </label>
        <button className="danger" disabled={act.busy || why.trim().length < 3}>Reverse the return</button>
        <button type="button" onClick={() => setReversing(null)}>Never mind</button>
      </form>
    )}
  </>);
}

const billsOf = (n: DebitNote) => [...new Map(n.lines.map((l) => [l.bill_id, l])).values()]
  .map((l) => `${l.bill_number ?? `#${l.bill_id}`}${l.vendor_ref ? ` (${l.vendor_ref})` : ""}${l.bill_date ? ` of ${day(l.bill_date)}` : ""}`);

/** The company's debit notes to suppliers, newest first (roadmap 1.9). */
export function DebitNoteList() {
  const list = useLoad(() => api.listDebitNotes(), []);
  return (
    <Page title="Debit notes">
      <ErrorBox error={list.error} />
      {list.loading && <p>Loading…</p>}
      {list.data?.length === 0 && <p className="empty">No debit notes yet. A return of billed goods to a supplier raises one.</p>}
      {!!list.data?.length && (
        <div className="table-wrap"><table aria-label="Debit notes">
          <thead><tr><th>Debit note</th><th>Date</th><th>Order</th><th>Supplier</th><th>Against bills</th><th className="num">Total</th><th>Supplier's credit note</th></tr></thead>
          <tbody>{list.data.map((n) => (
            <tr key={n.id}><td className="nowrap"><Link to={`/debit-notes/${n.id}`}>{n.number}</Link></td>
              <td className="nowrap">{day(n.note_date)}</td>
              <td className="nowrap"><Link to={`/purchase/${n.po_id}`}>{n.po_number ?? `#${n.po_id}`}</Link></td>
              <td>{n.supplier?.name}</td><td>{billsOf(n).join(", ")}</td><td className="num">{inr(n.total)}</td>
              <td>{n.supplier_credit_ref ?? <span className="muted">Awaited</span>}</td></tr>
          ))}</tbody>
        </table></div>
      )}
      {list.data?.length === 200 && <p className="muted">The latest 200 are shown.</p>}
    </Page>
  );
}

function Party({ title, party, states }: { title: string; party: NoteParty; states: GstState[] | null }) {
  const state = party.state_code && (states?.find((s) => s.code === party.state_code)?.name ?? null);
  return (
    <div className="party">
      <h2>{title}</h2>
      <p><b>{party.name}</b></p>
      {party.address ? <p className="address">{party.address}</p> : <p className="warning">Address missing</p>}
      <p>GSTIN: {party.gstin ?? "Unregistered"}</p>
      {party.state_code && <p>State: {state ? `${state} (${party.state_code})` : party.state_code}</p>}
    </div>
  );
}

/** A printable debit note to the supplier (roadmap 1.9): number and date, the bills it is against, who issues it and
 *  to whom, the return's reason, the lines at the bill's price with the input GST reversed (none on value-only lines,
 *  and the note says why), what it takes off what is owed and what the supplier owes back; and the supplier's own credit
 *  note number, recorded once by accounts when it arrives. */
export function DebitNotePrint() {
  const id = toId(useParams().id);
  const { can } = useAuth();
  const note = useLoad(() => api.getDebitNote(id), [id]);
  const ret = useLoad(() => (note.data ? api.getVendorReturn(note.data.return_id) : Promise.resolve(null)), [note.data?.return_id]);
  const states = useLoad(api.gstStates, []), items = useLoad(api.items, []);
  const [ref, setRef] = useState("");
  const act = useAction();
  const n = note.data;
  if (!n) return <Page title="Debit note"><ErrorBox error={note.error} />{note.loading && <p>Loading…</p>}</Page>;
  const itemName = (i: number) => items.data?.find((x) => x.id === i)?.name ?? `Item #${i}`;
  const intra = n.lines.some((l) => l.supply === "intra"), inter = n.lines.some((l) => l.supply === "inter");
  const heads = [...(intra || !inter ? ["CGST", "SGST"] : []), ...(inter ? ["IGST"] : [])];
  const part = (h: string, l: { cgst: string; sgst: string; igst: string }) => (h === "CGST" ? l.cgst : h === "SGST" ? l.sgst : l.igst);
  const totals = { cgst: n.cgst_total, sgst: n.sgst_total, igst: n.igst_total };
  const record = async () => {
    if (await act.run((k) => api.recordSupplierCredit(n.id, ref.trim(), k), `supplier-credit-${n.id}`)) { setRef(""); note.reload(); }
  };
  return (
    <Page title={n.number}>
      <div className="actions no-print">
        <button className="primary" onClick={() => window.print()}>Print</button>
        <Link className="button" to={`/purchase/${n.po_id}`}>Open {n.po_number ?? "the order"}</Link>
      </div>
      {n.gst_note && <p className="warning" role="note">{n.gst_note}.</p>}
      <article className="invoice" aria-label="Debit note">
        <header className="invoice-head">
          <h2 className="invoice-title">Debit note</h2>
          <dl className="invoice-facts">
            <dt>Debit note number</dt><dd>{n.number}</dd>
            <dt>Date</dt><dd>{day(n.note_date)}</dd>
            <dt>Against bills</dt><dd>{billsOf(n).join(", ")}</dd>
            <dt>Return</dt><dd>{n.return_number}{n.po_number ? ` (${n.po_number})` : ""}</dd>
            {ret.data && <><dt>Reason</dt><dd>{ret.data.reason}</dd></>}
            {n.supplier_credit_ref && <><dt>Supplier's credit note</dt><dd>{n.supplier_credit_ref}</dd></>}
          </dl>
        </header>
        <div className="parties">
          {n.company && <Party title="Issued by" party={n.company} states={states.data} />}
          {n.supplier && <Party title="Supplier" party={n.supplier} states={states.data} />}
        </div>
        <div className="table-wrap"><table aria-label="Debit note lines">
          <thead><tr><th>#</th><th>Item</th><th>Bill</th><th className="num">Qty</th><th className="num">Rate</th>
            <th className="num">Taxable value</th><th className="num">GST rate</th>
            {heads.map((h) => <th key={h} className="num">{h}</th>)}</tr></thead>
          <tbody>{n.lines.map((l, i) => (
            <tr key={l.id}><td>{i + 1}</td><td>{itemName(l.item_id)}</td><td className="nowrap">{l.bill_number ?? `#${l.bill_id}`}</td>
              <td className="num">{shown(l.qty)}</td><td className="num">{inr(l.unit_price)}</td><td className="num">{inr(l.value)}</td>
              <td className="num">{l.gst_rate === null ? "—" : l.gst_reversed ? rate(l.gst_rate) : `${rate(l.gst_rate)}, not reversed`}</td>
              {heads.map((h) => <td key={h} className="num">{inr(part(h, l))}</td>)}</tr>
          ))}</tbody>
          <tfoot><tr><th colSpan={5}>Total</th><th className="num">{inr(n.net_total)}</th><th />
            {heads.map((h) => <th key={h} className="num">{inr(part(h, totals))}</th>)}</tr></tfoot>
        </table></div>
        <dl className="invoice-totals" aria-label="Totals">
          <dt>Taxable value</dt><dd className="num">{inr(n.net_total)}</dd>
          {heads.map((h) => <Fragment key={h}><dt>{h}</dt><dd className="num">{inr(part(h, totals))}</dd></Fragment>)}
          <dt>Debit note total</dt><dd className="num"><b>{inr(n.total)}</b></dd>
          <dt>Taken off what we owe</dt><dd className="num">{inr(n.ap_amount)}</dd>
          {!isZero(n.advance_amount, 2) && <><dt>Owed back by the supplier</dt><dd className="num">{inr(n.advance_amount)}</dd></>}
        </dl>
        <footer className="signatory">
          {n.company && <p>For {n.company.name}</p>}
          <p className="sign-line">Authorised signatory</p>
        </footer>
      </article>
      {!n.supplier_credit_ref && (can("finance.write") ? (
        <form className="inline no-print" aria-label="The supplier's credit note" onSubmit={(e) => { e.preventDefault(); void record(); }}>
          <label>The supplier's credit note number (once it arrives)
            <input value={ref} onChange={(e) => setRef(e.target.value)} maxLength={50} />
          </label>
          <button className="primary" disabled={act.busy || !ref.trim()}>Record it</button>
          <ErrorBox error={act.error} />
        </form>
      ) : <p className="muted no-print">The supplier's own credit note is awaited. Accounts records its number.</p>)}
    </Page>
  );
}

/** What suppliers owe back (roadmap 1.9): debit notes that took off more than their order still owed. Their total
 *  equals the Supplier Advances account (1500). */
export function SupplierAdvancesReport() {
  const r = useLoad(api.supplierAdvances, []);
  return (
    <Page title="Supplier advances">
      <ErrorBox error={r.error} />
      {r.loading && <p>Loading…</p>}
      {r.data && <>
        {r.data.lines.length === 0 && <p className="muted">No supplier owes anything back.</p>}
        <div className="table-wrap"><table aria-label="Supplier advances">
          <thead><tr><th>Supplier</th><th>Order</th><th>Debit note</th><th>Date</th><th className="num">Owed back</th></tr></thead>
          <tbody>{r.data.lines.map((l) => (
            <tr key={l.debit_note_id}><td>{l.vendor}</td><td><Link to={`/purchase/${l.po_id}`}>{l.po_number}</Link></td>
              <td><Link to={`/debit-notes/${l.debit_note_id}`}>{l.number}</Link></td><td>{day(l.date)}</td>
              <td className="num">{inr(l.amount)}</td></tr>
          ))}</tbody>
        </table></div>
        <AccountCheck ledger={r.data} account="supplier advances account (1500)" />
      </>}
    </Page>
  );
}
