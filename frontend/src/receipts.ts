import { compare, isZero, minus } from "./decimal";

/** A receipt's amount spread over open invoices in the order given (oldest first, as the server lists them), each up to
 *  what it leaves open: { invoice id: amount } ("" for those it does not reach). Exact, in money strings; the server
 *  applies the same rule when a receipt lists no invoices (roadmap 1.6). */
export function oldestFirst(amount: string, invoices: { id: number; balance: string }[]): Record<number, string> {
  const out: Record<number, string> = {};
  let left = compare(amount, "0", 2) === 1 ? amount : "0";
  for (const i of invoices) {
    if (isZero(left, 2)) { out[i.id] = ""; continue; }
    const take = compare(i.balance, left, 2) === -1 ? i.balance : left;
    out[i.id] = isZero(take, 2) ? "" : (minus(take, "0") ?? "");
    left = minus(left, take) ?? "0";
  }
  return out;
}
