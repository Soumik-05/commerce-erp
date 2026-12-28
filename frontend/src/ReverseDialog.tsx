import { useState } from "react";
import { api } from "./api";
import { DateInput } from "./DateInput";
import { ApiError } from "./errors";
import type { ReverseBody } from "./types";
import { useAction, useLoad } from "./ui";


/** The server's own words for a refusal, shown under the plain sentence so support can match it. */
const serverSaid = (e: unknown): string | null => {
  if (!(e instanceof ApiError)) return null;
  const raw = e.raw as { error?: unknown; detail?: unknown } | null | undefined;
  const text = typeof raw?.error === "string" ? raw.error : typeof raw?.detail === "string" ? raw.detail : null;
  return text && text !== e.message ? text : null;
};

/** One dialog for every reversal in the screens (roadmap 1.11): what it does in a sentence, a required reason (3 to 500
 *  characters, as the API takes), an optional date (not for a cancel, which posts nothing), Confirm and Never mind.
 *  The idempotency key is made once per document, reason and date (useAction's keyName) and kept until the server
 *  answers yes, so a retry after a lost answer or a double click sends the same key and the server replays the
 *  first reversal instead of making a second. Every refusal shows in plain language (errors.ts). */
export function ReverseDialog({ title, what, keyName, confirm, withDate = true, send, describe, done, close }: {
  title: string; what: string; keyName: string; confirm: string; withDate?: boolean;
  send: (body: ReverseBody, key: string) => Promise<unknown>; describe?: (e: unknown) => string | null;
  done: () => void; close: () => void;
}) {
  const periods = useLoad(() => (withDate ? api.periods() : Promise.resolve(null)), [withDate]);
  const today = periods.data?.today;
  const [reason, setReason] = useState(""), [date, setDate] = useState<string | null>("");
  const [said, setSaid] = useState<string | null>(null);
  const act = useAction();
  const why = reason.trim();
  const ready = why.length >= 3 && date !== null && !act.busy;
  const go = async () => {
    setSaid(null);
    const body: ReverseBody = { reason: why, ...(withDate && date ? { posting_date: date } : {}) };
    const ok = await act.run(async (k) => { await send(body, k); return true; }, `${keyName}|${why}|${body.posting_date ?? ""}`,
                             (e) => { setSaid(serverSaid(e)); return describe?.(e) ?? null; });
    if (ok) done();
  };
  return (
    <form className="inline" aria-label={title} onSubmit={(e) => { e.preventDefault(); if (ready) void go(); }}>
      <h3>{title}</h3>
      <p>{what}</p>
      <label>Reason (kept in the audit trail)
        <textarea value={reason} onChange={(e) => setReason(e.target.value)} minLength={3} maxLength={500} required />
      </label>
      {withDate && <>
        <DateInput label="Date (optional)" value={date} onChange={setDate} max={today} today={today} />
        <p className="muted">Leave the date empty: today in the company's time.</p>
      </>}
      {act.error && <div role="alert" className="error">{act.error}{said && <p className="muted">Server said: {said}</p>}</div>}
      <button className="danger" disabled={!ready}>{confirm}</button>
      <button type="button" onClick={close}>Never mind</button>
    </form>
  );
}

/** What each reversal does, in one sentence, for its dialog. */
export const WHAT = {
  goodsReceipt: "The goods go back out of stock at the value they came in with, and the order waits for them again.",
  bill: "What the bill moved from goods to bill into payables goes back, and its goods wait for a bill again.",
  supplierPayment: "Its bills owe again, its advance is gone and the money is back in the bank: for a bounced cheque or a payment keyed by mistake.",
  supplierAllocation: "This amount comes off the bill again and goes back to the payment's advance.",
  receipt: "Its invoices are open again, its advance is gone and the money leaves the bank: for a bounced cheque or a receipt keyed by mistake.",
  receiptAllocation: "This amount comes off the invoice again and goes back to the receipt's advance.",
  shipment: "The goods come back into stock at the value they left with, reserved for the order again.",
  completion: "The finished goods go back out and the materials come back, at the values they moved with; the order is released again.",
  salesReturn: "The goods leave the warehouse again at the value they came back with.",
  vendorReturn: "The goods come back into the warehouse at the value they left with, and are waiting for their bill again.",
  cancelOrder: "Nothing is posted: the stock reserved for it is released. A partly shipped order cancels only what is left to ship.",
};

export interface Reversal {
  title: string; what: string; keyName: string; confirm: string; withDate?: boolean;
  send: (body: ReverseBody, key: string) => Promise<unknown>;
  /** A sentence for a refusal that needs the page's names (stockShortage), else errors.ts says it. */
  describe?: (e: unknown) => string | null;
  /** Run after the server's yes, before the page reloads (e.g. to say what was done). */
  after?: () => void;
}

/** One reversal dialog per page: open(reversal) shows it where the page puts {dialog}; after the server's yes it
 *  closes and done() reloads what the page shows (the button then goes, its can_reverse false). */
export function useReversal(done: () => void) {
  const [open, setOpen] = useState<Reversal | null>(null);
  const dialog = open && <ReverseDialog key={open.keyName} {...open} close={() => setOpen(null)}
                                        done={() => { setOpen(null); open.after?.(); done(); }} />;
  return { open: setOpen, dialog, showing: open !== null };
}
