import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import { newIdempotencyKey } from "./api";
import { ApiError } from "./errors";
import { inr, isNegative } from "./format";
import { isEntryPage, placeOf } from "./nav";
import type { MOStatus, POCycle, POStatus, SOStatus } from "./types";

export const STATUS_LABEL: Record<POStatus, string> = {
  draft: "Waiting for approval", approved: "Approved, goods awaited", partially_received: "Partly received",
  received: "Fully received", rejected: "Rejected", cancelled: "Cancelled",
};
/** What a status colour means: waiting (grey), in progress (blue), someone has a step to take (amber), done (green),
 *  refused or cancelled (red). */
export type Tone = "waiting" | "progress" | "due" | "done" | "refused";
export const StatusBadge = ({ label, tone }: { label: string; tone: Tone }) => <span className={`badge tone-${tone}`}>{label}</span>;
const PO_TONE: Record<POStatus, Tone> = {
  draft: "waiting", approved: "due", partially_received: "progress", received: "done", rejected: "refused", cancelled: "refused",
};
/** A PO's receiving status (the stores' view); the rest of the app shows its cycle. */
export const Badge = ({ status }: { status: POStatus }) =>
  <StatusBadge label={STATUS_LABEL[status] ?? status} tone={PO_TONE[status] ?? "waiting"} />;
/** A PO's cycle (from the API) in words, and its colour: waiting, in progress, a step due, done, refused. */
export const CYCLE_LABEL: Record<POCycle, string> = {
  ordered: "Waiting for approval", approved: "Approved, goods awaited", partly_received: "Partly received",
  received: "Received, to bill", partly_billed: "Partly billed", billed: "Billed, to pay", partly_paid: "Partly paid",
  paid: "Paid", rejected: "Rejected", cancelled: "Cancelled",
};
const CYCLE_TONE: Record<POCycle, Tone> = {
  ordered: "waiting", approved: "progress", partly_received: "progress", received: "due", partly_billed: "progress",
  billed: "due", partly_paid: "progress", paid: "done", rejected: "refused", cancelled: "refused",
};
export const CycleBadge = ({ cycle }: { cycle: POCycle }) =>
  <StatusBadge label={CYCLE_LABEL[cycle] ?? cycle} tone={CYCLE_TONE[cycle] ?? "waiting"} />;
/** The roles, in the order a person picks one, and their plain names. */
export const ROLES = ["admin", "approver", "purchaser", "warehouse", "sales", "accountant"];
export const ROLE_LABEL: Record<string, string> = {
  admin: "Administrator", purchaser: "Purchase", approver: "Approvals", warehouse: "Stores", sales: "Sales", accountant: "Accounts",
};
/** Roles that always sign in with two-factor (identity.service.MFA_REQUIRED_ROLES). */
export const MFA_REQUIRED_ROLES = ["admin", "approver"];
/** A setup key in groups of 4, as authenticator apps show it. */
export const grouped = (secret: string) => secret.match(/.{1,4}/g)?.join(" ") ?? secret;
export const SO_STATUS_LABEL: Record<SOStatus, string> = {
  draft: "Draft, to confirm", confirmed: "Confirmed, to ship", partially_shipped: "Partly shipped, to ship the rest",
  shipped: "Shipped, to invoice",
  invoiced: "Invoiced, awaiting payment", paid: "Paid", cancelled: "Cancelled",
};
export const MO_STATUS_LABEL: Record<MOStatus, string> = {
  draft: "Draft, to release", released: "Released, to complete", completed: "Completed",
};
const MO_TONE: Record<MOStatus, Tone> = { draft: "waiting", released: "progress", completed: "done" };
const SO_TONE: Record<SOStatus, Tone> = {
  draft: "waiting", confirmed: "progress", partially_shipped: "progress", shipped: "due", invoiced: "progress", paid: "done",
  cancelled: "refused",
};
export const MOBadge = ({ status }: { status: MOStatus }) =>
  <StatusBadge label={MO_STATUS_LABEL[status] ?? status} tone={MO_TONE[status] ?? "waiting"} />;
export const SOBadge = ({ status }: { status: SOStatus }) =>
  <StatusBadge label={SO_STATUS_LABEL[status] ?? status} tone={SO_TONE[status] ?? "waiting"} />;
export interface Crumb { label: string; to: string }
/** A screen: breadcrumbs from the menu (its group, its entry, any steps between: trail) unless it is a menu entry's own
 *  page, then its heading. */
export function Page({ title, trail = [], children }: { title: string; trail?: Crumb[]; children: ReactNode }) {
  const { pathname, search } = useLocation();
  const place = placeOf(pathname, search);
  const crumbs = place && !isEntryPage(place.item, pathname)
    ? [...(place.group === "Home" ? [] : [{ label: place.group }]), { label: place.item.label, to: place.item.to }, ...trail]
    : null;
  return (
    <section>
      {crumbs && (
        <nav aria-label="Breadcrumb" className="crumbs">
          <ol>
            {crumbs.map((c, i) => <li key={i}>{"to" in c ? <Link to={c.to}>{c.label}</Link> : c.label}</li>)}
            <li aria-current="page">{title}</li>
          </ol>
        </nav>
      )}
      <h1>{title}</h1>
      {children}
    </section>
  );
}
/** An amount in rupees (format.inr); below zero in red brackets. */
export const Money = ({ value }: { value: string }) => <span className={isNegative(value) ? "neg" : undefined}>{inr(value)}</span>;
export const ErrorBox = ({ error }: { error: string | null }) => error ? <div role="alert" className="error">{error}</div> : null;
export const msg = (e: unknown) => e instanceof ApiError ? e.message : "Something went wrong. Please try again.";

/** Loads data once (and on demand via reload) with loading + friendly error state. */
export function useLoad<T>(fn: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const reload = useCallback(() => { setLoading(true); fn().then((d) => { setData(d); setError(null); }).catch((e) => setError(msg(e))).finally(() => setLoading(false)); }, deps);
  useEffect(reload, [reload]);
  return { data, error, loading, reload };
}

/** Runs one user action. The same idempotency key is reused if the user retries after a failure,
 *  and a new one is made only after success, so a retry can never double-post. describe: a screen's own sentence for
 *  an error it knows more about (which item is short), or null for the usual one. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return { busy, error, setError, run: async <T,>(fn: (key: string) => Promise<T>, keyName: string,
                                                 describe?: (e: unknown) => string | null): Promise<T | undefined> => {
    setBusy(true); setError(null);
    try {
      const k = keys.get(keyName) ?? makeKey(keyName);
      const r = await fn(k);
      keys.delete(keyName);
      return r;
    } catch (e) { setError(describe?.(e) ?? msg(e)); return undefined; } finally { setBusy(false); }
  } };
}
const keys = new Map<string, string>();
const makeKey = (name: string) => { const k = newIdempotencyKey(); keys.set(name, k); return k; };
