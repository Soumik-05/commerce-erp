import { useState, type FormEvent } from "react";
import { api } from "../api";
import { compare, isMoney } from "../decimal";
import { inr } from "../format";
import type { CompanySettings } from "../types";
import { ErrorBox, Page, useAction, useLoad } from "../ui";

type Field = keyof CompanySettings;
const FIELDS: { key: Field; label: string; hint: (v: string) => string }[] = [
  { key: "po_approval_threshold", label: "Purchase order approval limit (₹)",
    hint: (v) => `An approver may approve a supplier's orders up to ${inr(v)} in any 24 hours; above that an administrator must.` },
  { key: "bill_price_tolerance_pct", label: "Supplier bill price limit (%)",
    hint: (v) => `A bill line priced more than ${v}% away from the order price, up or down, holds the bill for approval.` },
  { key: "bill_price_tolerance_amount", label: "Supplier bill price limit per line (₹)",
    hint: (v) => `A bill line whose price difference times quantity is more than ${inr(v)} holds the bill for approval.` },
];
/** Money (or a percentage of at most 100) with at most 2 decimals and 12 digits before the point. */
const valid = (k: Field, v: string) => isMoney(v) && v.trim().split(".")[0].length <= 12
  && (k !== "bill_price_tolerance_pct" || compare(v, "100", 2) !== 1);

export default function Settings() {
  const s = useLoad(api.companySettings, []);
  return (
    <Page title="Company settings">
      <ErrorBox error={s.error} />
      {s.loading && !s.data && <p>Loading…</p>}
      {s.data && <SettingsForm key={JSON.stringify(s.data)} saved={s.data} onSaved={s.reload} />}
    </Page>
  );
}

function SettingsForm({ saved, onSaved }: { saved: CompanySettings; onSaved: () => void }) {
  const [f, setF] = useState<CompanySettings>(saved);
  const [done, setDone] = useState(false);
  const act = useAction();
  const changes = Object.fromEntries(FIELDS.filter(({ key }) => compare(f[key].trim(), saved[key], 2) !== 0)
    .map(({ key }) => [key, f[key].trim()])) as Partial<CompanySettings>;
  const ok = FIELDS.every(({ key }) => valid(key, f[key]));
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (await act.run((k) => api.changeCompanySettings(changes, k), `settings-${JSON.stringify(changes)}`)) { setDone(true); onSaved(); }
  };
  return (
    <form onSubmit={submit} aria-label="Company settings">
      {done && <p className="success" role="status">Saved. Each change is kept in the audit log.</p>}
      {FIELDS.map(({ key, label, hint }) => (
        <div className="field" key={key}>
          <label htmlFor={key}>{label}</label>
          <input id={key} inputMode="decimal" value={f[key]} aria-invalid={!valid(key, f[key])} aria-describedby={`${key}-hint`}
                 onChange={(e) => { setF({ ...f, [key]: e.target.value }); setDone(false); }} />
          <span className="hint" id={`${key}-hint`}>{valid(key, f[key]) ? hint(f[key].trim()) : key === "bill_price_tolerance_pct"
            ? "Enter a percentage from 0 to 100, with at most 2 decimals." : "Enter an amount in rupees, with at most 2 decimals."}</span>
        </div>
      ))}
      <ErrorBox error={act.error} />
      <button className="primary" disabled={!ok || Object.keys(changes).length === 0 || act.busy}>Save changes</button>
    </form>
  );
}
