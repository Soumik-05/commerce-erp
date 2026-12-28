import { useEffect, useState } from "react";
import { api } from "../api";
import { DateInput } from "../DateInput";
import { inr } from "../format";
import { rate } from "../gst";
import type { GstAmounts } from "../types";
import { ErrorBox, Money, Page, useLoad } from "../ui";

const SUPPLY = { intra: "Within the state", inter: "Between states" };

/** GST summary (roadmap 1.4): output tax of the invoices and input tax of the supplier bills posted in a date range,
 *  per rate and type, less what credit notes (1.7) and debit notes (1.9) took back, the net per type, and whether each
 *  total matches its account. From the first of the company's
 *  current month to its today, unless other dates are chosen. */
export default function GstSummary() {
  const periods = useLoad(api.periods, []);
  const today = periods.data?.today;
  const [from, setFrom] = useState(""), [to, setTo] = useState("");
  useEffect(() => { if (today) { setFrom((f) => f || `${today.slice(0, 8)}01`); setTo((t) => t || today); } }, [today]);
  const report = useLoad(() => (from && to ? api.gstSummary(from, to) : Promise.resolve(null)), [from, to]);
  const r = report.data;
  return (
    <Page title="GST summary">
      <div className="filters">
        <DateInput label="From" value={from} onChange={(v) => { if (v) setFrom(v); }} today={today} />
        <DateInput label="To" value={to} onChange={(v) => { if (v) setTo(v); }} today={today} />
      </div>
      <ErrorBox error={report.error} />
      {report.loading && <p>Loading…</p>}
      {r && <>
        <h2>Output tax (sales)</h2>
        {r.output.rows.length === 0 ? <p className="muted">No invoices in these dates.</p> : (
          <div className="table-wrap"><table aria-label="Output tax">
            <thead><tr><th className="num">Rate</th><th>Supply</th><th>Customers</th><Heads /></tr></thead>
            <tbody>{r.output.rows.map((x, i) => (
              <tr key={i}><td className="num">{rate(x.rate)}</td><td>{SUPPLY[x.supply]}</td><td>{x.kind === "B2B" ? "Businesses (B2B)" : "Consumers (B2C)"}</td><Cells a={x} /></tr>
            ))}</tbody>
            <tfoot><tr><th colSpan={3}>Total</th><Cells a={r.output.totals} head /></tr></tfoot>
          </table></div>
        )}
        {r.output.flat.tax !== "0.00" &&
          <p className="muted">Orders from before GST per item: {inr(r.output.flat.taxable)} at the former flat rate, GST {inr(r.output.flat.tax)} (not split).</p>}
        {r.credit_notes.rows.length > 0 && <>
          <h3>Less credit notes to customers</h3>
          <div className="table-wrap"><table aria-label="Credit notes">
            <thead><tr><th className="num">Rate</th><th>Supply</th><th>Customers</th><Heads /></tr></thead>
            <tbody>{r.credit_notes.rows.map((x, i) => (
              <tr key={i}><td className="num">{rate(x.rate)}</td><td>{SUPPLY[x.supply]}</td><td>{x.kind === "B2B" ? "Businesses (B2B)" : "Consumers (B2C)"}</td><Cells a={x} /></tr>
            ))}</tbody>
            <tfoot><tr><th colSpan={3}>Total</th><Cells a={r.credit_notes.totals} head /></tr>
              <tr><th colSpan={3}>Output tax less credit notes</th><Cells a={r.output_net} head /></tr></tfoot>
          </table></div>
        </>}
        <h2>Input tax (supplier bills)</h2>
        {r.input.rows.length === 0 ? <p className="muted">No supplier bills with GST in these dates.</p> : (
          <div className="table-wrap"><table aria-label="Input tax">
            <thead><tr><th className="num">Rate</th><th>Supply</th><Heads /></tr></thead>
            <tbody>{r.input.rows.map((x, i) => (
              <tr key={i}><td className="num">{rate(x.rate)}</td><td>{SUPPLY[x.supply]}</td><Cells a={x} /></tr>
            ))}</tbody>
            <tfoot><tr><th colSpan={2}>Total</th><Cells a={r.input.totals} head /></tr></tfoot>
          </table></div>
        )}
        {r.debit_notes.rows.length > 0 && <>
          <h3>Less debit notes to suppliers</h3>
          <div className="table-wrap"><table aria-label="Debit notes">
            <thead><tr><th className="num">Rate</th><th>Supply</th><Heads /></tr></thead>
            <tbody>{r.debit_notes.rows.map((x, i) => (
              <tr key={i}><td className="num">{rate(x.rate)}</td><td>{SUPPLY[x.supply]}</td><Cells a={x} /></tr>
            ))}</tbody>
            <tfoot><tr><th colSpan={2}>Total</th><Cells a={r.debit_notes.totals} head /></tr>
              <tr><th colSpan={2}>Input tax less debit notes</th><Cells a={r.input_net} head /></tr></tfoot>
          </table></div>
          <p className="muted">Value-only debit notes (after the bill's last day for a GST credit note) reverse no input tax and are not listed here.</p>
        </>}
        <h2>Net (output less input)</h2>
        <div className="table-wrap"><table aria-label="Net GST">
          <thead><tr><th className="num">CGST</th><th className="num">SGST/UTGST</th><th className="num">IGST</th></tr></thead>
          <tbody><tr><td className="num"><Money value={r.net.cgst} /></td><td className="num"><Money value={r.net.sgst} /></td>
            <td className="num"><Money value={r.net.igst} /></td></tr></tbody>
        </table></div>
        <p className="muted">A negative net is more input tax than output tax. How input tax is set off across types is not worked out here.</p>
        {r.matches
          ? <p className="success" role="status">Every total matches its GST account.</p>
          : <p className="error" role="alert">A total differs from its GST account. Tell your administrator.</p>}
      </>}
    </Page>
  );
}

const Heads = () => <><th className="num">Taxable value</th><th className="num">CGST</th><th className="num">SGST/UTGST</th><th className="num">IGST</th></>;
function Cells({ a, head }: { a: GstAmounts; head?: boolean }) {
  const C = head ? "th" : "td";
  return <>{(["taxable", "cgst", "sgst", "igst"] as const).map((k) => <C key={k} className="num">{inr(a[k])}</C>)}</>;
}
