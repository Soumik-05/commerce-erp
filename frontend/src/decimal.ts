/** Quantities have at most 4 decimals and money 2, matching the database. Strings only: money never goes through floats. */
const scaled = (v: string, dp: number): bigint | null => {
  const m = /^(\d+)(?:\.(\d{1,}))?$/.exec(v.trim());
  if (!m || (m[2]?.length ?? 0) > dp) return null;
  return BigInt(m[1] + (m[2] ?? "").padEnd(dp, "0"));
};
export const isQty = (v: string) => scaled(v, 4) !== null;
export const isMoney = (v: string) => scaled(v, 2) !== null;
export const isPositive = (v: string, dp: number) => { const s = scaled(v, dp); return s !== null && s > 0n; };

/** qty (4dp) x price (2dp) summed, shown as money with 2 dp (display only; the server is the authority). */
export function orderTotal(lines: { qty: string; price: string }[]): string | null {
  let sum = 0n;
  for (const l of lines) {
    const q = scaled(l.qty, 4), p = scaled(l.price, 2);
    if (q === null || p === null) return null;
    sum += q * p; // scale 6
  }
  const cents = (sum + 5000n) / 10000n;
  const s = cents.toString().padStart(3, "0");
  return `${s.slice(0, -2)}.${s.slice(-2)}`;
}

/** remaining = ordered - received, exact, as a plain decimal string. */
export function remaining(ordered: string, received: string): string {
  const o = scaled(ordered, 4) ?? 0n, r = scaled(received, 4) ?? 0n;
  const d = o - r < 0n ? 0n : o - r;
  const s = d.toString().padStart(5, "0");
  return `${s.slice(0, -4)}.${s.slice(-4)}`.replace(/\.?0+$/, "") || "0";
}
