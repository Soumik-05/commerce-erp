/** Quantities have at most 4 decimals and money 2, matching the database. Strings only: money never goes through floats. */
const scaled = (v: string, dp: number): bigint | null => {
  const m = /^(\d+)(?:\.(\d{1,}))?$/.exec(v.trim());
  if (!m || (m[2]?.length ?? 0) > dp) return null;
  return BigInt(m[1] + (m[2] ?? "").padEnd(dp, "0"));
};
export const isQty = (v: string) => scaled(v, 4) !== null;
export const isMoney = (v: string) => scaled(v, 2) !== null;
export const isPositive = (v: string, dp: number) => { const s = scaled(v, dp); return s !== null && s > 0n; };
/** True only for a valid zero ("0", "0.0000"); text that is not a number is not zero. */
export const isZero = (v: string, dp = 4) => scaled(v, dp) === 0n;
/** -1, 0 or 1 as a is below, equal to or above b, exactly; null if either is not a number with at most dp decimals. */
export function compare(a: string, b: string, dp = 4): -1 | 0 | 1 | null {
  const x = scaled(a, dp), y = scaled(b, dp);
  if (x === null || y === null) return null;
  return x < y ? -1 : x > y ? 1 : 0;
}
/** a - b in money (2 dp), exactly, as "-2.25" or "99.90"; null if either is not money. */
export function minus(a: string, b: string): string | null {
  const x = scaled(a, 2), y = scaled(b, 2);
  if (x === null || y === null) return null;
  const d = x - y, s = (d < 0n ? -d : d).toString().padStart(3, "0");
  return `${d < 0n ? "-" : ""}${s.slice(0, -2)}.${s.slice(-2)}`;
}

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

/** A quantity or amount as people write it: "2.0000" is "2", "0.5000" is "0.5" (display only). */
export const plain = (v: string) => (v.includes(".") ? v.replace(/\.?0+$/, "") : v);

/** remaining = ordered - received, exact, as a plain decimal string. */
export function remaining(ordered: string, received: string): string {
  const o = scaled(ordered, 4) ?? 0n, r = scaled(received, 4) ?? 0n;
  const d = o - r < 0n ? 0n : o - r;
  const s = d.toString().padStart(5, "0");
  return `${s.slice(0, -4)}.${s.slice(-4)}`.replace(/\.?0+$/, "") || "0";
}
