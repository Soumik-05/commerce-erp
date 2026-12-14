import { useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { addMonths, compareYmd, day, dayLabel, fromIso, monthLabel, toIso, type Ymd } from "../dates";
import { ApiError } from "../errors";
import { drcr, inr } from "../format";
import type { CloseCheck, CloseCheckName, CloseCheckRow } from "../types";
import { ErrorBox, Page, useAction, useLoad } from "../ui";

const SHOWN = 24;                                     // months offered in each list
const monthOf = (x: Ymd) => toIso({ ...x, d: 1 }).slice(0, 7);
/** The months from..to as YYYY-MM, newest first, at most SHOWN of them. */
function months(from: Ymd, to: Ymd): string[] {
  const out: string[] = [];
  for (let x = { ...to, d: 1 }; compareYmd(x, { ...from, d: 1 }) >= 0 && out.length < SHOWN; x = addMonths(x, -1)) out.push(monthOf(x));
  return out;
}

const CHECK_LABEL: Record<CloseCheckName, string> = {
  trial_balance_balances: "Debits equal credits",
  gl_inventory_equals_stock_valuation: "The inventory account (1200) equals the stock valuation",
  stock_ledger_reconciles_to_balances: "Stock movements add up to the stock on hand",
};
function checkDetail(c: CloseCheckRow): string {
  const d = c.detail as Record<string, string | number | undefined>;
  if (c.check === "trial_balance_balances") return `Debits ${inr(`${d.total_debit}`)}, credits ${inr(`${d.total_credit}`)}`;
  if (c.check === "gl_inventory_equals_stock_valuation") return `Account ${drcr(`${d.gl_inventory}`)}, stock ${inr(`${d.stock_valuation}`)}`;
  return c.ok ? "Every item at every warehouse adds up" : `${d.count} item and warehouse balance(s) do not add up`;
}
function Checks({ result }: { result: CloseCheck }) {
  return (
    <ul className="checks" aria-label={`Checks as of ${day(result.as_of)}`}>
      {result.checks.map((c) => (
        <li key={c.check}>
          <span className={`badge ${c.ok ? "tone-done" : "tone-refused"}`}>{c.ok ? "Passed" : "Failed"}</span>{" "}
          <b>{CHECK_LABEL[c.check] ?? c.check}</b> <span className="muted">{checkDetail(c)}</span>
        </li>
      ))}
    </ul>
  );
}
/** The checks a refused close sends back. */
const refusedChecks = (e: unknown): CloseCheck | null => {
  const raw = e instanceof ApiError ? (e.raw as { error?: string; detail?: Partial<CloseCheck> } | null) : null;
  const d = raw?.error === "Pre-close checks failed" ? raw.detail : undefined;
  return d?.checks && d.through && d.as_of ? { through: d.through, as_of: d.as_of, ok: false, checks: d.checks } : null;
};

/** The company's business date, how far its books are closed, and (admins) closing and reopening months. */
export default function Periods() {
  const { can } = useAuth();
  const p = useLoad(api.periods, []);
  const [done, setDone] = useState<string | null>(null);
  const today = fromIso(p.data?.today), closed = fromIso(p.data?.closed_through);
  return (
    <Page title="Periods">
      <ErrorBox error={p.error} />
      {p.loading && !p.data && <p>Loading…</p>}
      {p.data && today && (
        <>
          <p>Today for the books is <b>{dayLabel(today)}</b> ({p.data.timezone}).</p>
          <p>{closed ? <>The books are closed through <b>{day(p.data.closed_through)}</b>: nothing dated on or before it can be posted.</>
            : "No month is closed yet."}</p>
          {done && <p className="success" role="status">{done}</p>}
          {can("period.close") ? (
            <>
              <CloseMonth key={`c-${p.data.closed_through}`} today={today} closed={closed}
                          onDone={(m) => { setDone(m); p.reload(); }} />
              {closed && <Reopen key={`r-${p.data.closed_through}`} closed={closed} onDone={(m) => { setDone(m); p.reload(); }} />}
            </>
          ) : <p className="muted">Only an administrator can close or reopen months.</p>}
        </>
      )}
    </Page>
  );
}

function CloseMonth({ today, closed, onDone }: { today: Ymd; closed: Ymd | null; onDone: (message: string) => void }) {
  const lastEnded = addMonths({ ...today, d: 1 }, -1);
  const options = months(closed ? addMonths({ ...closed, d: 1 }, 1) : addMonths(lastEnded, -(SHOWN - 1)), lastEnded);
  const [month, setMonth] = useState(options[0] ?? "");
  const [result, setResult] = useState<CloseCheck | null>(null);
  const check = useAction(), close = useAction();
  if (options.length === 0) return <section aria-labelledby="close-h"><h2 id="close-h">Close a month</h2>
    <p className="muted">Every month that has ended is closed.</p></section>;
  const checked = result && result.through === month ? result : null;
  return (
    <section aria-labelledby="close-h">
      <h2 id="close-h">Close a month</h2>
      <label>Month
        <select value={month} onChange={(e) => { setMonth(e.target.value); setResult(null); close.setError(null); }}>
          {options.map((m) => <option key={m} value={m}>{monthLabel(m)}</option>)}
        </select>
      </label>
      <p className="muted">Closing a month also closes every earlier month still open. First the checks run as of its last day.</p>
      <button disabled={check.busy} onClick={async () => {
        close.setError(null);
        const r = await check.run(() => api.closeCheck(month), `check-${month}`);
        if (r) setResult(r);
      }}>Run the checks</button>
      <ErrorBox error={check.error} />
      {checked && <Checks result={checked} />}
      {checked && !checked.ok && <p className="muted">Fix what failed, then run the checks again.</p>}
      <ErrorBox error={close.error} />
      <button className="primary" disabled={!checked?.ok || close.busy} onClick={async () => {
        const r = await close.run((k) => api.closePeriod(month, k), `close-${month}`, (e) => {
          const failed = refusedChecks(e);
          if (failed) setResult(failed);
          return null;                                   // the usual message, from errors.ts
        });
        if (r) onDone(`The books are closed through ${day(r.closed_through)}.`);
      }}>Close the books through {monthLabel(month)}</button>
    </section>
  );
}

function Reopen({ closed, onDone }: { closed: Ymd; onDone: (message: string) => void }) {
  const options = months(addMonths({ ...closed, d: 1 }, -(SHOWN - 1)), closed);
  const [month, setMonth] = useState(options[0]);
  const [reason, setReason] = useState("");
  const act = useAction();
  const ok = reason.trim().length >= 3;
  return (
    <section aria-labelledby="reopen-h">
      <h2 id="reopen-h">Reopen</h2>
      <label>Reopen from
        <select value={month} onChange={(e) => setMonth(e.target.value)}>
          {options.map((m) => <option key={m} value={m}>{monthLabel(m)}</option>)}
        </select>
      </label>
      <label>Reason (kept in the audit log)
        <textarea value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} aria-invalid={reason !== "" && !ok} />
      </label>
      <p className="muted">Reopens {monthLabel(month)} and every later month, so postings can be dated in them again.</p>
      <ErrorBox error={act.error} />
      <button disabled={!ok || act.busy} onClick={async () => {
        const r = await act.run((k) => api.reopenPeriod(month, reason.trim(), k), `reopen-${month}-${reason.trim()}`);
        if (r) onDone(`${monthLabel(month)} and later months are open again. ${r.closed_through
          ? `The books are closed through ${day(r.closed_through)}.` : "No month is closed now."}`);
      }}>Reopen from {monthLabel(month)}</button>
    </section>
  );
}
